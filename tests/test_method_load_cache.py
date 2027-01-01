"""A method whose directory did not change is not parsed and executed again at every load.

The engine loads its method at every step and the waiter about once a second; ``runtime/_loader_cache`` keeps
what a method directory produced under a signature of its files. These tests pin what that must and must not
change: an unchanged method is executed once and still gives a new instance per load; an edited, extended or
trimmed directory is loaded again; callers never share the manifest they were handed; directories do not
interfere, also when loaded at the same time.
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from types import MappingProxyType

import pytest
from test_core_engine import _write_test_method

from grove.runtime import _loader_cache
from grove.runtime.loader import load_method, parse_method_manifest


@pytest.fixture(autouse=True)
def _empty_cache() -> Iterator[None]:
    """Every test starts with no method remembered, and leaves none behind."""
    _loader_cache.clear()
    yield
    _loader_cache.clear()


def _flow(tag: str, executions_log: Path | None = None) -> str:
    """The entry module of a method whose class carries ``tag``.

    The module notes each of its executions in a file outside the method directory, where the note does not
    count as a change of the method.
    """
    note = (
        f"with open({str(executions_log)!r}, 'a', encoding='utf-8') as log:\n    log.write('executed\\n')\n"
        if executions_log
        else ""
    )
    return (
        "from grove.api import Finish, Method\n"
        "from . import helper_util\n"
        f"{note}"
        "class SampleFlow(Method):\n"
        f"    TAG = {tag!r}\n"
        "\n"
        "    def on_event(self, ctx, event):\n"
        "        return [Finish('done', summary=self.TAG + helper_util.TAG)]\n"
    )


def _method(tmp_path: Path, name: str, *, tag: str = "v1") -> tuple[Path, Path, Path]:
    """A method ``<tmp_path>/proj/methods/<name>``: its directory, its entry file and its execution log."""
    log = tmp_path / f"{name}-executions.txt"
    mdir = _write_test_method(
        tmp_path / "proj" / "methods",
        name,
        helper_code="TAG = '+helper'\n",
        flow_code=_flow(tag, log),
        inputs_yaml="target:\n  type: string\n  ask: Target objective\n",
    )
    return mdir, mdir / "flow.py", log


def _executions(log: Path) -> int:
    return len(log.read_text(encoding="utf-8").splitlines()) if log.is_file() else 0


def _keep_time_of(path: Path, stat: os.stat_result) -> None:
    """Give ``path`` back the modification time it had in ``stat``."""
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))


class TestUnchangedMethod:
    def test_it_is_executed_once_and_every_load_makes_a_new_instance(self, tmp_path: Path) -> None:
        proj = tmp_path / "proj"
        _, _, log = _method(tmp_path, "cached_one")

        first = load_method(proj, "cached_one")
        second = load_method(proj, "cached_one")

        assert _executions(log) == 1
        assert first.method_cls is second.method_cls
        assert first.instance is not second.instance
        assert type(first.instance) is first.method_cls
        assert (first.name, first.description, first.agent_files) == (
            second.name,
            second.description,
            second.agent_files,
        )

    def test_the_kept_manifest_equals_a_fresh_parse(self, tmp_path: Path) -> None:
        from grove.runtime._loader_manifest import parse_method_manifest as uncached

        proj = tmp_path / "proj"
        mdir, _, _ = _method(tmp_path, "cached_one")

        assert parse_method_manifest(mdir) == uncached(mdir)
        assert load_method(proj, "cached_one").inputs_schema == uncached(mdir)["inputs_schema"]

    def test_the_manifest_is_not_parsed_again(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from grove.runtime import _loader_manifest

        mdir, _, _ = _method(tmp_path, "cached_one")
        parse_method_manifest(mdir)
        calls: list[Path] = []
        real = _loader_manifest.parse_method_manifest

        def counting(method_dir: Path) -> dict[str, object]:
            calls.append(method_dir)
            return real(method_dir)

        monkeypatch.setattr(_loader_manifest, "parse_method_manifest", counting)
        parse_method_manifest(mdir)
        parse_method_manifest(mdir)
        load_method(tmp_path / "proj", "cached_one")

        assert calls == []


class TestChangedMethod:
    def test_an_edited_entry_file_is_executed_again_and_its_class_replaced(self, tmp_path: Path) -> None:
        proj = tmp_path / "proj"
        _, flow, log = _method(tmp_path, "cached_one", tag="v1")
        before = load_method(proj, "cached_one")

        # Same length as before: the later modification time alone is what is noticed
        flow.write_text(_flow("v2", log), encoding="utf-8")
        stamp = flow.stat()
        os.utime(flow, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000))
        after = load_method(proj, "cached_one")

        assert _executions(log) == 2
        assert after.method_cls is not before.method_cls
        assert (before.method_cls.TAG, after.method_cls.TAG) == ("v1", "v2")

    def test_a_file_of_another_length_is_noticed_by_its_size_alone(self, tmp_path: Path) -> None:
        proj = tmp_path / "proj"
        _, flow, log = _method(tmp_path, "cached_one", tag="first")
        load_method(proj, "cached_one")
        before = flow.stat()

        flow.write_text(_flow("a much longer tag", log), encoding="utf-8")
        _keep_time_of(flow, before)

        assert load_method(proj, "cached_one").method_cls.TAG == "a much longer tag"
        assert _executions(log) == 2

    def test_an_added_role_file_is_in_the_next_manifest_and_a_removed_one_is_gone(self, tmp_path: Path) -> None:
        _, _, _ = _method(tmp_path, "cached_one")
        mdir = tmp_path / "proj" / "methods" / "cached_one"
        assert len(parse_method_manifest(mdir)["agent_files"]) == 1

        added = mdir / "agents" / "reviewer.md"
        added.write_text("---\nname: reviewer\n---\n", encoding="utf-8")
        assert [p.name for p in parse_method_manifest(mdir)["agent_files"]] == ["reviewer.md", "worker.md"]

        added.unlink()
        assert [p.name for p in parse_method_manifest(mdir)["agent_files"]] == ["worker.md"]

    def test_the_entry_dropped_takes_its_modules_along(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(_loader_cache, "CACHE_LIMIT", 1)
        proj = tmp_path / "proj"
        one, _, _ = _method(tmp_path, "cached_one")
        _method(tmp_path, "cached_two")
        # The manifest read first and the class loaded afterwards: the entry must still know the class's modules
        parse_method_manifest(one)
        load_method(proj, "cached_one")
        pkg = "_grove_dyn_pkg_cached_one_"
        assert [name for name in sys.modules if name.startswith(pkg)]

        load_method(proj, "cached_two")

        assert [name for name in sys.modules if name.startswith(pkg)] == []
        assert len(_loader_cache._ENTRIES) == 1

    def test_clearing_forgets_the_modules_of_what_is_remembered(self, tmp_path: Path) -> None:
        proj = tmp_path / "proj"
        _method(tmp_path, "cached_one")
        load_method(proj, "cached_one")
        parse_method_manifest(tmp_path / "proj" / "methods" / "cached_one")
        assert [name for name in sys.modules if "_grove_dyn_pkg_" in name]

        _loader_cache.clear()

        assert [name for name in sys.modules if "_grove_dyn_pkg_" in name] == []
        assert load_method(proj, "cached_one").method_cls.TAG == "v1"


class TestCopiesAndBoundaries:
    def test_each_caller_holds_its_own_manifest_and_its_schemas_stay_read_only(self, tmp_path: Path) -> None:
        _, _, _ = _method(tmp_path, "cached_one")
        mdir = tmp_path / "proj" / "methods" / "cached_one"

        mine = parse_method_manifest(mdir)
        mine["description"] = "changed by the caller"
        mine["agent_files"] = ()
        theirs = parse_method_manifest(mdir)

        assert theirs["description"].startswith("Synthetic test method")
        assert len(theirs["agent_files"]) == 1
        assert isinstance(theirs["inputs_schema"], MappingProxyType)
        with pytest.raises(TypeError):
            theirs["inputs_schema"]["target"] = {}  # type: ignore[index]

    def test_two_methods_keep_their_own_class_and_one_directory_is_one_entry(self, tmp_path: Path) -> None:
        proj = tmp_path / "proj"
        one, _, _ = _method(tmp_path, "cached_one")
        _method(tmp_path, "cached_two")

        first = load_method(proj, "cached_one")
        second = load_method(proj, "cached_two")
        by_path = load_method(tmp_path / "another" / "project", str(one))

        assert first.method_cls is not second.method_cls
        assert (first.method_cls.TAG, second.method_cls.TAG) == ("v1", "v1")
        assert by_path.method_cls is first.method_cls
        assert len(_loader_cache._ENTRIES) == 2

    def test_a_method_that_cannot_be_loaded_is_tried_again_at_the_next_load(self, tmp_path: Path) -> None:
        proj = tmp_path / "proj"
        _, flow, _ = _method(tmp_path, "cached_one")
        flow.write_text("raise RuntimeError('not ready')\n", encoding="utf-8")
        with pytest.raises(RuntimeError, match="not ready"):
            load_method(proj, "cached_one")

        flow.write_text(_flow("ready"), encoding="utf-8")

        assert load_method(proj, "cached_one").method_cls.TAG == "ready"


class TestConcurrentLoads:
    def test_threads_loading_one_method_at_the_same_time_get_one_class(self, tmp_path: Path) -> None:
        proj = tmp_path / "proj"
        _, _, log = _method(tmp_path, "cached_one")
        start = threading.Barrier(8)
        loaded: list[object] = []
        errors: list[Exception] = []

        def load() -> None:
            try:
                start.wait(timeout=10)
                loaded.append(load_method(proj, "cached_one").method_cls)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=load) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        assert errors == []
        assert len(loaded) == 8
        assert len({id(cls) for cls in loaded}) == 1
        assert _executions(log) == 1


class TestSignature:
    def test_lists_files_with_size_and_time_and_skips_bytecode_and_dot_entries(self, tmp_path: Path) -> None:
        mdir, _, _ = _method(tmp_path, "cached_one")
        (mdir / "__pycache__").mkdir()
        (mdir / "__pycache__" / "flow.cpython-312.pyc").write_text("x", encoding="utf-8")
        (mdir / ".gitignore").write_text("*.pyc\n", encoding="utf-8")
        (mdir / "prompts").mkdir()
        (mdir / "prompts" / "scout.md").write_text("scout\n", encoding="utf-8")

        signature = _loader_cache.directory_signature(mdir)

        assert [row[0] for row in signature] == [
            "agents/worker.md",
            "flow.py",
            "helper_util.py",
            "method.yml",
            "prompts/scout.md",
        ]
        stat = (mdir / "flow.py").stat()
        assert signature[1] == ("flow.py", stat.st_size, stat.st_mtime_ns)

    def test_a_missing_directory_is_not_signed(self, tmp_path: Path) -> None:
        assert _loader_cache.directory_signature(tmp_path / "nowhere") is None
