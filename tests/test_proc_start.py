"""How Grove starts the interpreter for its own processes.

Under a venv ``sys.executable`` is a launcher, and on Windows that launcher starts the real
interpreter with a console session of its own whenever the launcher has none. Grove's job wrapper and
its dashboard daemon are started without a console, so that session was a terminal window per job
and one for as long as the daemon ran, besides making each start slow. Grove therefore starts the
real interpreter itself and passes the launcher's message (``__PYVENV_LAUNCHER__``) in the
environment. These tests pin the decision, what a job may name as its interpreter, and the effect
on a real job.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from grove.runtime import _proc
from grove.runtime.jobs import ProcessSupervisor
from grove.spec import WatchEventKind


class Venv:
    """A venv on disk as far as these tests are concerned: the launcher's directory."""

    def __init__(self, root: Path) -> None:
        scripts = root / "venv" / "Scripts"
        scripts.mkdir(parents=True)
        for name in ("python.exe", "pythonw.exe", "pip.exe"):
            exe = scripts / name
            exe.write_bytes(b"")
            exe.chmod(0o755)
        self.scripts = str(scripts)
        self.launcher = str(scripts / "python.exe")
        self.base = str(root / "Python312" / "python.exe")
        self.venv_root = str(root / "venv")


@pytest.fixture()
def venv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Venv]:
    """Pretend this process runs under a venv whose hand-over works, and forget what was found."""
    import shutil

    fake = Venv(tmp_path)
    monkeypatch.setattr(sys, "platform", "win32")
    if getattr(shutil, "_winapi", None) is None:
        monkeypatch.setattr(shutil, "_win_path_needs_curdir", lambda cmd, mode: False)
        monkeypatch.setenv("PATHEXT", os.pathsep.join([".exe", ".EXE", ".com", ".COM", ".bat", ".BAT", ".cmd", ".CMD"]))
    monkeypatch.setattr(sys, "executable", fake.launcher)
    monkeypatch.setattr(sys, "_base_executable", fake.base, raising=False)
    _proc.interpreter_launch.cache_clear()
    monkeypatch.delenv(_proc._HANDOVER_CHECKED, raising=False)
    monkeypatch.setattr(_proc, "_handover_reproduces_prefix", lambda base, env: True)
    yield fake
    # What was found under the pretence must not outlive the test
    _proc.interpreter_launch.cache_clear()


def _must_not_probe(base, env):  # pragma: no cover - the test that uses it fails on the call
    raise AssertionError(f"probed the real interpreter although it cannot help: {base}")


class TestInterpreterLaunch:
    def test_under_a_venv_the_real_interpreter_is_started_with_the_launchers_message(self, venv: Venv) -> None:
        launch = _proc.interpreter_launch()
        assert launch.executable == venv.base
        assert launch.launcher == venv.launcher
        assert launch.handover is True
        assert launch.env == {"__PYVENV_LAUNCHER__": venv.launcher, _proc._HANDOVER_CHECKED: "1"}

    def test_the_hand_over_is_checked_once_by_starting_the_real_interpreter(self, venv: Venv, monkeypatch) -> None:
        asked: list[tuple[str, dict]] = []

        def probe(base: str, env: dict) -> bool:
            asked.append((base, dict(env)))
            return True

        monkeypatch.setattr(_proc, "_handover_reproduces_prefix", probe)
        assert _proc.interpreter_launch().executable == venv.base
        assert _proc.interpreter_launch().executable == venv.base
        assert asked == [(venv.base, {"__PYVENV_LAUNCHER__": venv.launcher, _proc._HANDOVER_CHECKED: "1"})]

    def test_when_the_real_interpreter_does_not_take_the_venv_the_launcher_stays(self, venv: Venv, monkeypatch) -> None:
        monkeypatch.setattr(_proc, "_handover_reproduces_prefix", lambda base, env: False)
        launch = _proc.interpreter_launch()
        assert launch == (venv.launcher, {}, venv.launcher, False)

    def test_a_process_started_through_the_hand_over_does_not_check_again(self, venv: Venv, monkeypatch) -> None:
        monkeypatch.setenv(_proc._HANDOVER_CHECKED, "1")
        monkeypatch.setattr(_proc, "_handover_reproduces_prefix", _must_not_probe)
        assert _proc.interpreter_launch() == (
            venv.base,
            {"__PYVENV_LAUNCHER__": venv.launcher, _proc._HANDOVER_CHECKED: "1"},
            venv.launcher,
            True,
        )

    def test_without_a_venv_nothing_changes(self, venv: Venv, monkeypatch) -> None:
        monkeypatch.setattr(sys, "_base_executable", venv.launcher, raising=False)
        monkeypatch.setattr(_proc, "_handover_reproduces_prefix", _must_not_probe)
        assert _proc.interpreter_launch() == (venv.launcher, {}, venv.launcher, False)

    def test_with_no_base_interpreter_nothing_changes(self, venv: Venv, monkeypatch) -> None:
        monkeypatch.setattr(sys, "_base_executable", None, raising=False)
        monkeypatch.setattr(_proc, "_handover_reproduces_prefix", _must_not_probe)
        assert _proc.interpreter_launch() == (venv.launcher, {}, venv.launcher, False)

    def test_outside_windows_nothing_changes(self, venv: Venv, monkeypatch) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(_proc, "_handover_reproduces_prefix", _must_not_probe)
        assert _proc.interpreter_launch() == (venv.launcher, {}, venv.launcher, False)


class TestInterpreterFor:
    def test_the_launchers_path_names_the_real_interpreter(self, venv: Venv) -> None:
        program, env = _proc.interpreter_for(venv.launcher, {}, os.sep)
        assert program == venv.base
        assert env["__PYVENV_LAUNCHER__"] == venv.launcher

    @pytest.mark.parametrize("name", ["python", "pythonw"])
    def test_a_bare_name_is_found_on_the_jobs_path(self, venv: Venv, name: str) -> None:
        env = {"PATH": os.pathsep.join([venv.scripts, os.path.join(os.sep, "Windows")])}
        assert _proc.interpreter_for(name, env, os.sep)[0] == venv.base

    @pytest.mark.parametrize("program", ["python", "C:\\no-such-dir\\python.exe", "nothing.exe"])
    def test_what_cannot_be_recognised_is_left_to_the_os(self, venv: Venv, program: str) -> None:
        assert _proc.interpreter_for(program, {"PATH": os.path.join(os.sep, "empty")}, os.sep) == (program, {})

    def test_a_relative_path_is_taken_from_the_jobs_directory(self, venv: Venv) -> None:
        program, _ = _proc.interpreter_for(os.path.join("Scripts", "python.exe"), {}, venv.venv_root)
        assert program == venv.base

    @pytest.mark.parametrize(
        "program",
        [
            os.path.join(os.sep, "Python312", "python.exe"),
            os.path.join(os.sep, "venv", "Scripts", "pip.exe"),
            os.path.join(os.sep, "venv", "Scripts", "other", "python.exe"),
            "bash",
        ],
    )
    def test_anything_else_is_left_as_it_is(self, venv: Venv, program: str) -> None:
        assert _proc.interpreter_for(program, {}, os.sep) == (program, {})

    def test_without_a_hand_over_the_launcher_is_left_alone(self, venv: Venv, monkeypatch) -> None:
        monkeypatch.setattr(_proc, "_handover_reproduces_prefix", lambda base, env: False)
        assert _proc.interpreter_for(venv.launcher, {}, os.sep) == (venv.launcher, {})


def _run(tmp_path: Path, argv: list[str], env: dict[str, str] | None = None) -> str:
    jobs = tmp_path / "jobs"
    jobs.mkdir(exist_ok=True)
    sup = ProcessSupervisor()
    job = sup.spawn_job(
        job_id="j",
        run_id="r",
        task_id="t",
        argv=argv,
        cwd=tmp_path,
        env=env or {},
        log_path=jobs / "j.log",
        hb_path=jobs / "j.hb",
        exit_path=jobs / "j.exit.json",
        output_json_path=jobs / "j.out.json",
    )
    outcome = sup.watch_job(job, window_seconds=60.0)
    assert outcome.event == WatchEventKind.EXITED, (outcome.event, outcome.log_tail)
    assert outcome.exit_code == 0, outcome.log_tail
    return outcome.log_tail


@pytest.mark.skipif(os.name != "nt", reason="console sessions exist only on Windows")
class TestAJobOnWindows:
    def test_the_wrapper_has_no_console(self, tmp_path: Path) -> None:
        # ATTACH_PARENT_PROCESS succeeds only when the parent, the wrapper, has a console.
        script = tmp_path / "probe.py"
        script.write_text(
            "import ctypes\n"
            "k = ctypes.windll.kernel32\n"
            "k.FreeConsole()\n"
            "attached = bool(k.AttachConsole(-1))\n"
            "if attached:\n"
            "    k.FreeConsole()\n"
            "print('WRAPPER_CONSOLE=' + ('yes' if attached else 'no'), flush=True)\n",
            encoding="utf-8",
        )
        assert "WRAPPER_CONSOLE=no" in _run(tmp_path, [sys.executable, str(script)])

    @pytest.mark.skipif(
        not _proc.interpreter_launch().handover,
        reason="needs a venv: this process was not started through a venv's launcher",
    )
    @pytest.mark.parametrize("how", ["path", "name"])
    def test_a_script_naming_the_launcher_still_runs_in_the_venv(self, tmp_path: Path, how: str) -> None:
        script = tmp_path / "where.py"
        script.write_text(
            "import json, sys\n"
            "print(json.dumps({'executable': sys.executable, 'prefix': sys.prefix, "
            "'base': sys._base_executable}), flush=True)\n",
            encoding="utf-8",
        )
        launch = _proc.interpreter_launch()
        if how == "path":
            log = _run(tmp_path, [sys.executable, str(script)])
        else:
            env = {"PATH": os.pathsep.join([os.path.dirname(sys.executable), os.environ.get("PATH", "")])}
            log = _run(tmp_path, ["python", str(script)], env)
        seen = json.loads(log.strip().splitlines()[-1])
        assert os.path.normcase(seen["executable"]) == os.path.normcase(launch.launcher)
        assert os.path.normcase(seen["prefix"]) == os.path.normcase(sys.prefix)
        assert os.path.normcase(seen["base"]) == os.path.normcase(launch.executable)
