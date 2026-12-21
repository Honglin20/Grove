"""TDD test suite for grove.runtime.workspace (WorkspaceManager & Git DAG isolation).

All tests construct isolated temporary Git repositories inside pytest's ``tmp_path``
and set ``GROVE_HOME`` hermetically — never touching the outer Grove repository.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from grove.api import CommitInfo
from grove.runtime._contracts import CommitSnapshot, WorkdirSpec, WorkspaceManagerProtocol
from grove.runtime.workspace import (
    WorkspaceError,
    WorkspaceManager,
    build_worktree_pythonpath,
)


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "GIT_DIR",
            "GIT_WORK_TREE",
            "GIT_INDEX_FILE",
            "GIT_COMMON_DIR",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        }
    }
    env.setdefault("GIT_AUTHOR_NAME", "Test User")
    env.setdefault("GIT_AUTHOR_EMAIL", "test@example.com")
    env.setdefault("GIT_COMMITTER_NAME", "Test User")
    env.setdefault("GIT_COMMITTER_EMAIL", "test@example.com")
    env["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=check,
        capture_output=True,
        text=True,
        env=env,
    )


def _init_sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "host_project"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Host Developer")
    _git(repo, "config", "user.email", "dev@example.com")

    (repo / ".gitignore").write_text("*.ignored\n__pycache__/\n", encoding="utf-8")
    (repo / "src" / "demo_pkg").mkdir(parents=True)
    (repo / "src" / "demo_pkg" / "__init__.py").write_text(
        'VALUE = "v1_committed"\n',
        encoding="utf-8",
    )
    (repo / "src" / "demo_pkg" / "solver.py").write_text(
        "def compute(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )
    (repo / "obsolete.txt").write_text("remove me in task\n", encoding="utf-8")

    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial commit")

    # Create a secondary user branch to assert refs/heads/* invariance
    _git(repo, "branch", "user-feature")
    return repo


@pytest.fixture(autouse=True)
def _hermetic_grove_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))


class TestWorkspaceProtocolAndExclude:
    def test_implements_workspace_manager_protocol(self) -> None:
        wm = WorkspaceManager()
        assert isinstance(wm, WorkspaceManagerProtocol)

    def test_ensure_git_exclude_idempotent_and_never_touches_gitignore(self, tmp_path: Path) -> None:
        repo = _init_sample_repo(tmp_path)
        gitignore_path = repo / ".gitignore"
        gitignore_before = gitignore_path.read_bytes()

        exclude_path = repo / ".git" / "info" / "exclude"
        exclude_path.parent.mkdir(parents=True, exist_ok=True)
        exclude_path.write_text("# local git exclude header\n*.local\n", encoding="utf-8")

        wm = WorkspaceManager()
        ensured_1 = wm.ensure_git_exclude(
            repo,
            ["/.grove/", "  /grove.yml  ", "/.grove_pyshim/", "/.grove/"],
        )
        assert ensured_1 == ("/.grove/", "/grove.yml", "/.grove_pyshim/")
        assert gitignore_path.read_bytes() == gitignore_before

        content_1 = exclude_path.read_text(encoding="utf-8")
        assert "# local git exclude header" in content_1
        assert "*.local" in content_1
        lines_1 = [line.strip() for line in content_1.splitlines() if line.strip()]
        assert lines_1.count("/.grove/") == 1
        assert lines_1.count("/grove.yml") == 1
        assert lines_1.count("/.grove_pyshim/") == 1

        # Second call is completely idempotent
        bytes_after_1 = exclude_path.read_bytes()
        ensured_2 = wm.ensure_git_exclude(repo, ["/.grove/", "/grove.yml", "/.grove_pyshim/"])
        assert ensured_2 == ("/.grove/", "/grove.yml", "/.grove_pyshim/")
        assert exclude_path.read_bytes() == bytes_after_1
        assert gitignore_path.read_bytes() == gitignore_before

        # Verify excluded files do not appear in git status
        (repo / ".grove" / "runs").mkdir(parents=True)
        (repo / ".grove" / "runs" / "dummy.db").write_text("sqlite", encoding="utf-8")
        (repo / "grove.yml").write_text("method: demo\n", encoding="utf-8")
        assert _git(repo, "status", "--porcelain").stdout == ""

    def test_ensure_git_exclude_without_gitignore_file(self, tmp_path: Path) -> None:
        repo = tmp_path / "bare_init"
        repo.mkdir()
        _git(repo, "init")
        wm = WorkspaceManager()
        wm.ensure_git_exclude(repo, ["/.grove/"])
        assert not (repo / ".gitignore").exists()
        assert "/.grove/" in (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")


class TestDirtyRootSnapshotZeroPollution:
    def test_capture_root_snapshot_preserves_dirty_staged_untracked_with_zero_host_pollution(
        self, tmp_path: Path
    ) -> None:
        repo = _init_sample_repo(tmp_path)
        wm = WorkspaceManager()
        wm.ensure_git_exclude(repo, ["/.grove/", "/grove.yml", "/.grove_pyshim/"])

        # 1. Stage a modification AND then make a further unstaged edit to the same file
        solver = repo / "src" / "demo_pkg" / "solver.py"
        solver.write_text("def compute(x: int) -> int:\n    return x + 10\n", encoding="utf-8")
        _git(repo, "add", "src/demo_pkg/solver.py")
        solver.write_text("def compute(x: int) -> int:\n    return x + 99\n", encoding="utf-8")

        # 2. Stage a brand-new file
        staged_only = repo / "src" / "demo_pkg" / "staged_mod.py"
        staged_only.write_text("STAGED = True\n", encoding="utf-8")
        _git(repo, "add", "src/demo_pkg/staged_mod.py")

        # 3. Create an untracked file (not ignored)
        untracked = repo / "local_experiment.py"
        untracked.write_text("UNTRACKED_FLAG = 42\n", encoding="utf-8")

        # 4. Create an ignored file and .grove runtime file (neither should enter snapshot)
        (repo / "scratch.ignored").write_text("ignore me", encoding="utf-8")
        (repo / ".grove" / "runs" / "r-dirty").mkdir(parents=True)
        (repo / ".grove" / "runs" / "r-dirty" / "grove.db").write_bytes(b"db-bytes")

        # Capture byte-for-byte host repo fingerprints BEFORE snapshot
        head_before = _git(repo, "rev-parse", "HEAD").stdout
        symbolic_head_before = _git(repo, "symbolic-ref", "HEAD").stdout
        heads_before = _git(repo, "show-ref", "--heads").stdout
        index_bytes_before = (repo / ".git" / "index").read_bytes()
        gitignore_bytes_before = (repo / ".gitignore").read_bytes()
        status_before = _git(repo, "status", "--porcelain=v1", "-uall").stdout

        root_sha = wm.capture_root_snapshot(repo, "r-dirty")
        assert len(root_sha) == 40

        # Assert byte-for-byte ZERO host repository pollution
        assert _git(repo, "rev-parse", "HEAD").stdout == head_before
        assert _git(repo, "symbolic-ref", "HEAD").stdout == symbolic_head_before
        assert _git(repo, "show-ref", "--heads").stdout == heads_before
        assert (repo / ".git" / "index").read_bytes() == index_bytes_before
        assert (repo / ".gitignore").read_bytes() == gitignore_bytes_before
        assert _git(repo, "status", "--porcelain=v1", "-uall").stdout == status_before

        # Verify private ref points to root_sha and has original HEAD as parent
        assert _git(repo, "rev-parse", "refs/grove/r-dirty/root").stdout.strip() == root_sha
        assert _git(repo, "rev-parse", f"{root_sha}^1").stdout == head_before

        # Verify snapshot captured working-tree dirty edit, staged file, and untracked file
        assert "return x + 99" in _git(repo, "show", f"{root_sha}:src/demo_pkg/solver.py").stdout
        assert "STAGED = True" in _git(repo, "show", f"{root_sha}:src/demo_pkg/staged_mod.py").stdout
        assert "UNTRACKED_FLAG = 42" in _git(repo, "show", f"{root_sha}:local_experiment.py").stdout

        # Ignored files and .grove must NOT be committed into root snapshot
        tree_files = _git(repo, "ls-tree", "-r", "--name-only", root_sha).stdout.splitlines()
        assert "scratch.ignored" not in tree_files
        assert not any(f.startswith(".grove/") or f == ".grove" for f in tree_files)

    def test_capture_root_snapshot_on_unborn_repo_without_commits(self, tmp_path: Path) -> None:
        repo = tmp_path / "unborn_repo"
        repo.mkdir()
        _git(repo, "init", "-b", "main")
        (repo / "hello.py").write_text("X = 1\n", encoding="utf-8")

        wm = WorkspaceManager()
        wm.ensure_git_exclude(repo, ["/.grove/"])
        root_sha = wm.capture_root_snapshot(repo, "r-unborn")
        assert len(root_sha) == 40
        assert _git(repo, "show", f"{root_sha}:hello.py").stdout == "X = 1\n"
        # Host repo still has unborn HEAD
        assert _git(repo, "rev-parse", "--verify", "HEAD", check=False).returncode != 0


class TestWorktreeMountsDagAndPruning:
    def test_full_lifecycle_mounts_never_committed_pruning_preserves_refs_and_zero_host_pollution(
        self, tmp_path: Path
    ) -> None:
        repo = _init_sample_repo(tmp_path)
        wm = WorkspaceManager()
        wm.ensure_git_exclude(repo, ["/.grove/", "/grove.yml", "/.grove_pyshim/"])

        # Dirty host state + staged file + untracked data/ mount directory
        (repo / "src" / "demo_pkg" / "solver.py").write_text(
            "def compute(x: int) -> int:\n    return x + 5\n",
            encoding="utf-8",
        )
        (repo / "staged_note.txt").write_text("staged host note\n", encoding="utf-8")
        _git(repo, "add", "staged_note.txt")

        data_dir = repo / "data"
        (data_dir / "nested").mkdir(parents=True)
        dataset_bytes = b"\x00\x01\x02BINARY_DATASET_PAYLOAD\xff" * 16
        (data_dir / "shard.bin").write_bytes(dataset_bytes)
        (data_dir / "nested" / "meta.json").write_text('{"rows": 1024}\n', encoding="utf-8")

        # Write grove.yml declaring mounts: ["data", "optional_missing_mount"]
        (repo / "grove.yml").write_text(
            "method: custom\nrun:\n  workspace:\n    mounts: [data, optional_missing_mount]\n",
            encoding="utf-8",
        )

        # Record exact host state BEFORE any Grove snapshot/worktree activity
        head_before = _git(repo, "rev-parse", "HEAD").stdout
        heads_before = _git(repo, "show-ref", "--heads").stdout
        index_before = (repo / ".git" / "index").read_bytes()
        gitignore_before = (repo / ".gitignore").read_bytes()
        status_before = _git(repo, "status", "--porcelain=v1", "-uall").stdout
        assert "?? data/" in status_before

        run_id = "r-dag-01"
        root_sha = wm.capture_root_snapshot(repo, run_id)

        # Untracked mount 'data' declared in grove.yml should not bloat root snapshot
        root_tree = _git(repo, "ls-tree", "-r", "--name-only", root_sha).stdout.splitlines()
        assert not any(p == "data" or p.startswith("data/") for p in root_tree)

        # Prepare task t-0001 from HEAD (which maps to root_sha)
        wt1 = wm.prepare_worktree(
            project_dir=repo,
            run_id=run_id,
            task_id="t-0001",
            spec=WorkdirSpec(from_ref="HEAD"),
            root_commit=root_sha,
            mounts=("data", "optional_missing_mount"),
            python_editable_redirect=True,
        )
        assert wt1 == (repo / ".grove" / "wt" / run_id / "t-0001").resolve()
        assert (wt1 / "src" / "demo_pkg" / "solver.py").read_text(encoding="utf-8").endswith("x + 5\n")
        assert (wt1 / "staged_note.txt").read_text(encoding="utf-8") == "staged host note\n"

        # Mounted data/ is linked into worktree and readable
        assert (wt1 / "data").is_symlink() or os.name == "nt"
        assert (wt1 / "data" / "shard.bin").read_bytes() == dataset_bytes
        assert (wt1 / ".grove_pyshim" / "sitecustomize.py").is_file()

        # Even WHILE worktree exists, host git status / index / HEAD are 100% unpolluted!
        assert _git(repo, "status", "--porcelain=v1", "-uall").stdout == status_before
        assert (repo / ".git" / "index").read_bytes() == index_before

        # Modify files, add a new file (and binary asset), delete obsolete.txt inside wt1
        (wt1 / "src" / "demo_pkg" / "solver.py").write_text(
            "def compute(x: int) -> int:\n    return x * 10\n",
            encoding="utf-8",
        )
        (wt1 / "src" / "demo_pkg" / "helper.py").write_text("SCALE = 10\n", encoding="utf-8")
        (wt1 / "weights.bin").write_bytes(b"\x89BIN\x00\xfe\x10")
        (wt1 / "obsolete.txt").unlink()

        patch1_path = repo / ".grove" / "runs" / run_id / "tasks" / "t-0001" / "patch.diff"
        # Finalize using a FRESH WorkspaceManager instance without passing mounts explicitly
        # to verify cross-process mount metadata persistence!
        wm_fresh = WorkspaceManager()
        snap1 = wm_fresh.finalize_worktree(
            project_dir=repo,
            run_id=run_id,
            task_id="t-0001",
            worktree_path=wt1,
            base_commit=root_sha,
            patch_out_path=patch1_path,
        )
        assert isinstance(snap1, CommitSnapshot)
        ci1 = snap1.to_commit_info()
        assert isinstance(ci1, CommitInfo)
        assert snap1.ref_name == f"refs/grove/{run_id}/t-0001"
        assert snap1.base_commit == root_sha
        assert snap1.head_commit != root_sha
        assert set(snap1.changed_files) == {
            "obsolete.txt",
            "src/demo_pkg/helper.py",
            "src/demo_pkg/solver.py",
            "weights.bin",
        }
        assert "changed" in snap1.diff_stat
        assert patch1_path.is_file() and patch1_path.stat().st_size > 0

        # CRITICAL: neither 'data' mount nor '.grove_pyshim' was committed into Git!
        t1_tree = _git(repo, "ls-tree", "-r", "--name-only", snap1.head_commit).stdout.splitlines()
        assert not any(p == "data" or p.startswith("data/") for p in t1_tree)
        assert not any(".grove_pyshim" in p for p in t1_tree)

        # CRITICAL: host data/ directory is 100% intact AND mount + pyshim were restored on wt1
        # so downstream script tasks running in cwd="task:t-0001" can read ./data!
        assert (repo / "data" / "shard.bin").read_bytes() == dataset_bytes
        assert (wt1 / "data" / "shard.bin").read_bytes() == dataset_bytes
        assert (wt1 / ".grove_pyshim" / "sitecustomize.py").is_file()

        # Prepare sibling task t-0002 from root, and child task t-0003 branching from task:t-0001
        # referencing both t-0001 and t-0002 in parents!
        wt2 = wm.prepare_worktree(
            project_dir=repo,
            run_id=run_id,
            task_id="t-0002",
            spec=WorkdirSpec(from_ref="HEAD"),
            root_commit=root_sha,
            mounts=("data",),
        )
        (wt2 / "alt.py").write_text("ALT = 2\n", encoding="utf-8")
        patch2_path = repo / ".grove" / "runs" / run_id / "tasks" / "t-0002" / "patch.diff"
        snap2 = wm.finalize_worktree(
            project_dir=repo,
            run_id=run_id,
            task_id="t-0002",
            worktree_path=wt2,
            base_commit=root_sha,
            patch_out_path=patch2_path,
            mounts=("data",),
        )

        # Prune t-0001 and t-0002 BEFORE branching t-0003 from task:t-0001!
        pruned = wm.prune_unreferenced(
            project_dir=repo,
            run_id=run_id,
            referenced_task_ids=frozenset(),
        )
        assert pruned == ["t-0001", "t-0002"]
        assert not wt1.exists()
        assert not wt2.exists()
        # Host dataset MUST remain completely untouched after force-pruning worktrees!
        assert (repo / "data" / "shard.bin").read_bytes() == dataset_bytes
        assert (repo / "data" / "nested" / "meta.json").is_file()

        # Permanent Git refs MUST survive worktree pruning for git show, git diff, and child branching!
        assert "return x * 10" in _git(repo, "show", f"refs/grove/{run_id}/t-0001:src/demo_pkg/solver.py").stdout
        diff_after_prune = _git(repo, "diff", root_sha, f"refs/grove/{run_id}/t-0001").stdout
        assert "SCALE = 10" in diff_after_prune

        # Child task t-0003 branches from pruned task:t-0001 and records multi-parent DAG (t-0001, t-0002)
        wt3 = wm.prepare_worktree(
            project_dir=repo,
            run_id=run_id,
            task_id="t-0003",
            spec=WorkdirSpec(from_ref="task:t-0001", parents=("t-0001", "t-0002")),
            root_commit=root_sha,
            mounts=("data",),
        )
        assert "return x * 10" in (wt3 / "src" / "demo_pkg" / "solver.py").read_text(encoding="utf-8")
        (wt3 / "src" / "demo_pkg" / "solver.py").write_text(
            "def compute(x: int) -> int:\n    return x * 100\n",
            encoding="utf-8",
        )
        patch3_path = repo / ".grove" / "runs" / run_id / "tasks" / "t-0003" / "patch.diff"
        snap3 = wm.finalize_worktree(
            project_dir=repo,
            run_id=run_id,
            task_id="t-0003",
            worktree_path=wt3,
            base_commit=snap1.head_commit,
            patch_out_path=patch3_path,
            parent_task_id="t-0001",
            ref_task_ids=("t-0001", "t-0002"),
            mounts=("data",),
        )
        assert snap3.parent_task_id == "t-0001"
        assert snap3.ref_task_ids == ("t-0001", "t-0002")
        # Multi-parent DAG recorded in commit parents
        parents_line = _git(repo, "rev-list", "--parents", "-n", "1", snap3.head_commit).stdout.strip().split()
        assert parents_line[0] == snap3.head_commit
        assert snap1.head_commit in parents_line[1:]
        assert snap2.head_commit in parents_line[1:]

        # Test apply_snapshot (both patch export and branch creation)
        exported_patch = tmp_path / "exported_t3.patch"
        res_patch = wm.apply_snapshot(
            project_dir=repo,
            run_id=run_id,
            task_id="t-0003",
            patch_out=exported_patch,
        )
        assert res_patch == exported_patch.resolve()
        assert "return x * 100" in exported_patch.read_text(encoding="utf-8", errors="replace")

        # Prune all remaining worktrees
        assert wm.prune_unreferenced(project_dir=repo, run_id=run_id, referenced_task_ids=frozenset()) == ["t-0003"]

        # Verify ZERO host repo pollution before creating optional user branch
        assert _git(repo, "rev-parse", "HEAD").stdout == head_before
        assert _git(repo, "show-ref", "--heads").stdout == heads_before
        assert (repo / ".git" / "index").read_bytes() == index_before
        assert (repo / ".gitignore").read_bytes() == gitignore_before
        assert _git(repo, "status", "--porcelain=v1", "-uall").stdout == status_before

        # Creating branch via apply_snapshot adds the requested branch without moving HEAD or dirtying index
        res_branch = wm.apply_snapshot(
            project_dir=repo,
            run_id=run_id,
            task_id="t-0003",
            branch="accepted/t-0003",
        )
        assert res_branch == "accepted/t-0003"
        assert _git(repo, "rev-parse", "refs/heads/accepted/t-0003").stdout.strip() == snap3.head_commit
        assert _git(repo, "rev-parse", "HEAD").stdout == head_before
        assert (repo / ".git" / "index").read_bytes() == index_before
        assert _git(repo, "status", "--porcelain=v1", "-uall").stdout == status_before

    def test_prepare_worktree_explicit_git_ref_and_error_cases(self, tmp_path: Path) -> None:
        repo = _init_sample_repo(tmp_path)
        wm = WorkspaceManager()
        wm.ensure_git_exclude(repo, ["/.grove/"])
        root_sha = wm.capture_root_snapshot(repo, "r-ref")

        wt = wm.prepare_worktree(
            project_dir=repo,
            run_id="r-ref",
            task_id="t-branch",
            spec=WorkdirSpec(from_ref="user-feature"),
            root_commit=root_sha,
        )
        assert (wt / "src" / "demo_pkg" / "solver.py").is_file()

        with pytest.raises(WorkspaceError):
            wm.prepare_worktree(
                project_dir=repo,
                run_id="r-ref",
                task_id="t-bad",
                spec=WorkdirSpec(from_ref="task:t-nonexistent"),
                root_commit=root_sha,
            )

        with pytest.raises((ValueError, WorkspaceError)):
            wm.capture_root_snapshot(repo, "../escape")

        with pytest.raises((ValueError, WorkspaceError)):
            wm.apply_snapshot(project_dir=repo, run_id="r-ref", task_id="t-missing")


class TestPep660EditableSubprocessRedirection:
    def test_pep660_editable_finder_and_pth_redirected_to_worktree_in_subprocess(
        self, tmp_path: Path
    ) -> None:
        repo = _init_sample_repo(tmp_path)
        # Also add a flat-layout package and namespace/attribute-mapped package in host repo
        (repo / "flat_pkg").mkdir()
        (repo / "flat_pkg" / "__init__.py").write_text('ORIGIN = "HOST_FLAT"\n', encoding="utf-8")
        (repo / "attr_pkg").mkdir()
        (repo / "attr_pkg" / "__init__.py").write_text('ORIGIN = "HOST_ATTR"\n', encoding="utf-8")
        (repo / "src" / "demo_pkg" / "__init__.py").write_text('ORIGIN = "HOST_SRC"\n', encoding="utf-8")

        wm = WorkspaceManager()
        wm.ensure_git_exclude(repo, ["/.grove/", "/.grove_pyshim/"])
        root_sha = wm.capture_root_snapshot(repo, "r-pep660")

        wt = wm.prepare_worktree(
            project_dir=repo,
            run_id="r-pep660",
            task_id="t-edit",
            spec=WorkdirSpec(from_ref="HEAD"),
            root_commit=root_sha,
            python_editable_redirect=True,
        )

        # Edit all 3 packages inside the isolated worktree (host repo still says HOST_*)
        (wt / "src" / "demo_pkg" / "__init__.py").write_text('ORIGIN = "WORKTREE_SRC"\n', encoding="utf-8")
        (wt / "flat_pkg" / "__init__.py").write_text('ORIGIN = "WORKTREE_FLAT"\n', encoding="utf-8")
        (wt / "attr_pkg" / "__init__.py").write_text('ORIGIN = "WORKTREE_ATTR"\n', encoding="utf-8")

        # Simulate the artifacts a PEP 660 editable install drops into a site directory:
        # 1) A classic .pth pointing directly to <repo>/src
        # 2) A setuptools-style PEP 660 __editable___flat_finder.py placing _EditableFinder
        #    at the FRONT of sys.meta_path (index 0, ahead of PathFinder/PYTHONPATH!) with module-global MAPPING
        # 3) An instance-based _EditableFinder on sys.meta_path with `_mapping` attribute
        # The directory is activated explicitly via site.addsitedir() in the subprocesses
        # below: a venv interpreter never processes a fake PYTHONUSERBASE (site.ENABLE_USER_SITE
        # is False inside a venv), so relying on user-site startup processing would make the
        # whole scenario interpreter-dependent.
        user_base = tmp_path / "fake_site_root"
        user_site = user_base / "site-packages"
        user_site.mkdir(parents=True)

        (user_site / "__editable___demo_src.pth").write_text(f"{repo / 'src'}\n", encoding="utf-8")
        (user_site / "__editable___flat_finder.py").write_text(
            "from __future__ import annotations\n"
            "import sys\n"
            "from importlib.machinery import PathFinder\n\n"
            f"MAPPING: dict[str, str] = {{'flat_pkg': {str(repo / 'flat_pkg')!r}}}\n"
            "NAMESPACES: dict[str, list[str]] = {}\n\n"
            "class _EditableFinder:\n"
            "    @classmethod\n"
            "    def find_spec(cls, fullname: str, path: object = None, target: object = None) -> object:\n"
            "        if fullname in MAPPING:\n"
            "            pkg_dir = MAPPING[fullname]\n"
            "            return PathFinder.find_spec(fullname, "
            "path=[str(__import__('pathlib').Path(pkg_dir).parent)])\n"
            "        return None\n\n"
            "class _AttrEditableFinder:\n"
            "    def __init__(self) -> None:\n"
            f"        self._mapping = {{'attr_pkg': {str(repo / 'attr_pkg')!r}}}\n"
            "    def find_spec(self, fullname: str, path: object = None, target: object = None) -> object:\n"
            "        if fullname in self._mapping:\n"
            "            pkg_dir = self._mapping[fullname]\n"
            "            return PathFinder.find_spec(fullname, "
            "path=[str(__import__('pathlib').Path(pkg_dir).parent)])\n"
            "        return None\n\n"
            "def install() -> None:\n"
            "    sys.meta_path.insert(0, _EditableFinder)\n"
            "    sys.meta_path.insert(1, _AttrEditableFinder())\n",
            encoding="utf-8",
        )
        (user_site / "__editable___flat.pth").write_text(
            "import __editable___flat_finder; __editable___flat_finder.install()\n",
            encoding="utf-8",
        )

        probe_report = (
            "import json, pathlib\n"
            "print(json.dumps({\n"
            "    'demo_origin': demo_pkg.ORIGIN,\n"
            "    'demo_file': str(pathlib.Path(demo_pkg.__file__).resolve()),\n"
            "    'flat_origin': flat_pkg.ORIGIN,\n"
            "    'flat_file': str(pathlib.Path(flat_pkg.__file__).resolve()),\n"
            "    'attr_origin': attr_pkg.ORIGIN,\n"
            "    'attr_file': str(pathlib.Path(attr_pkg.__file__).resolve()),\n"
            "}))\n"
        )
        # Both probes install the fake site's .pth files explicitly (site.addsitedir is exactly
        # what `site` itself runs over a site directory), then import the three packages.
        probe_control = (
            "import site\n"
            f"site.addsitedir({str(user_site)!r})\n"
            "import demo_pkg, flat_pkg, attr_pkg\n" + probe_report
        )
        probe_shim = (
            "import importlib.util, os, site, sys\n"
            f"site.addsitedir({str(user_site)!r})\n"
            # Real interpreter startup order is: `site` processes a site directory's .pth files
            # (editable finders installed), and only afterwards executes sitecustomize. Here the
            # shim's sitecustomize already ran at startup via PYTHONPATH — but at that time the
            # finders above were not installed yet, so its rewrite had nothing to work on.
            # Re-executing the shim by file path restores that production order.
            f"_spec = importlib.util.spec_from_file_location("
            f"'_grove_shim_replay', {str(wt / '.grove_pyshim' / 'sitecustomize.py')!r})\n"
            "_mod = importlib.util.module_from_spec(_spec)\n"
            "sys.modules['_grove_shim_replay'] = _mod\n"
            "_spec.loader.exec_module(_mod)\n"
            # The startup load must still have happened, from the shim built for THIS worktree
            "assert 'sitecustomize' in sys.modules, 'shim sitecustomize was not imported at startup'\n"
            "assert sys.modules['sitecustomize']._WT_TARGET == os.path.realpath("
            f"{str(wt)!r}), sys.modules['sitecustomize']._WT_TARGET\n"
            "import demo_pkg, flat_pkg, attr_pkg\n" + probe_report
        )

        # 1. Control proof: WITHOUT python_editable_redirect, PEP 660 _EditableFinder at meta_path[0]
        #    hijacks imports back to HOST repo even when worktree is on PYTHONPATH!
        env_no_shim = dict(os.environ)
        env_no_shim["PYTHONPATH"] = build_worktree_pythonpath(wt, python_editable_redirect=False)
        proc_stale = subprocess.run(
            [sys.executable, "-c", probe_control],
            cwd=str(wt),
            env=env_no_shim,
            capture_output=True,
            text=True,
            check=True,
        )
        import json

        stale_data = json.loads(proc_stale.stdout.strip())
        assert stale_data["flat_origin"] == "HOST_FLAT"
        assert stale_data["attr_origin"] == "HOST_ATTR"

        # 2. Active shim proof: WITH python_editable_redirect=True, all three packages
        #    transparently resolve to the isolated worktree!
        env_with_shim = dict(os.environ)
        py_path = build_worktree_pythonpath(
            wt,
            existing_pythonpath="/opt/custom_extra",
            python_editable_redirect=True,
        )
        assert py_path.split(os.pathsep)[0] == str(wt / ".grove_pyshim")
        assert "/opt/custom_extra" in py_path.split(os.pathsep)
        env_with_shim["PYTHONPATH"] = py_path

        proc_redirected = subprocess.run(
            [sys.executable, "-c", probe_shim],
            cwd=str(wt),
            env=env_with_shim,
            capture_output=True,
            text=True,
            check=True,
        )
        redir_data = json.loads(proc_redirected.stdout.strip())
        assert redir_data["demo_origin"] == "WORKTREE_SRC"
        assert redir_data["flat_origin"] == "WORKTREE_FLAT"
        assert redir_data["attr_origin"] == "WORKTREE_ATTR"
        assert Path(redir_data["demo_file"]).is_relative_to(wt.resolve())
        assert Path(redir_data["flat_file"]).is_relative_to(wt.resolve())
        assert Path(redir_data["attr_file"]).is_relative_to(wt.resolve())


class TestWorkspaceRecoveryAndEdgeCases:
    def test_re_prepare_existing_worktree_on_redispatch_preserves_mounted_dataset(
        self, tmp_path: Path
    ) -> None:
        repo = _init_sample_repo(tmp_path)
        (repo / "data").mkdir()
        (repo / "data" / "dataset.txt").write_text("precious_dataset_rows\n", encoding="utf-8")

        wm = WorkspaceManager()
        wm.ensure_git_exclude(repo, ["/.grove/", "/data/"])
        root_sha = wm.capture_root_snapshot(repo, "r-redisp")

        wt_first = wm.prepare_worktree(
            project_dir=repo,
            run_id="r-redisp",
            task_id="t-01",
            spec=WorkdirSpec(from_ref="HEAD"),
            root_commit=root_sha,
            mounts=("data",),
        )
        (wt_first / "half_broken_edit.py").write_text("syntax error", encoding="utf-8")

        # Simulate abnormal subagent exit + re-dispatch preparing the same (run_id, task_id) again
        wt_second = wm.prepare_worktree(
            project_dir=repo,
            run_id="r-redisp",
            task_id="t-01",
            spec=WorkdirSpec(from_ref="HEAD"),
            root_commit=root_sha,
            mounts=("data",),
        )
        assert wt_second == wt_first
        assert not (wt_second / "half_broken_edit.py").exists()
        assert (repo / "data" / "dataset.txt").read_text(encoding="utf-8") == "precious_dataset_rows\n"
        assert (wt_second / "data" / "dataset.txt").read_text(encoding="utf-8") == "precious_dataset_rows\n"

        # Test apply_snapshot returning unified diff string directly when neither branch nor patch_out is set
        (wt_second / "src" / "demo_pkg" / "solver.py").write_text(
            "def compute(x: int) -> int:\n    return x + 777\n",
            encoding="utf-8",
        )
        patch_file = repo / ".grove" / "runs" / "r-redisp" / "tasks" / "t-01" / "patch.diff"
        wm.finalize_worktree(
            project_dir=repo,
            run_id="r-redisp",
            task_id="t-01",
            worktree_path=wt_second,
            base_commit=root_sha,
            patch_out_path=patch_file,
            mounts=("data",),
        )
        diff_text = wm.apply_snapshot(project_dir=repo, run_id="r-redisp", task_id="t-01")
        assert isinstance(diff_text, str)
        assert "return x + 777" in diff_text

    def test_ensure_git_exclude_from_linked_worktree_targets_common_git_dir(
        self, tmp_path: Path
    ) -> None:
        repo = _init_sample_repo(tmp_path)
        wm = WorkspaceManager()
        root_sha = wm.capture_root_snapshot(repo, "r-linked")
        wt = wm.prepare_worktree(
            project_dir=repo,
            run_id="r-linked",
            task_id="t-linked",
            spec=WorkdirSpec(from_ref="HEAD"),
            root_commit=root_sha,
        )
        wm.ensure_git_exclude(wt, ["/custom_wt_ignore/"])
        common_exclude = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
        assert "/custom_wt_ignore/" in common_exclude
