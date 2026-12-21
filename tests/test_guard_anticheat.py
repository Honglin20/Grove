"""TDD test suite for grove.runtime.guard (WorkspaceGuard dual-layer anti-cheating).

Tests both Layer-1 PreToolUse access checks (Write/Edit/MultiEdit/NotebookEdit/Read/Glob/Grep/Bash,
path traversal, symlink escapes, mount write protection, sibling run isolation) and Layer-2
host-independent Git blob-hash verification and physical restoration.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from grove.runtime._contracts import GuardProtocol
from grove.runtime.guard import WorkspaceGuard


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


@pytest.fixture(autouse=True)
def _hermetic_grove_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))


@pytest.fixture
def sandbox_env(tmp_path: Path, require_symlink_privilege: None) -> dict[str, Path]:
    project_dir = tmp_path / "project"
    project_dir.mkdir(parents=True)
    (project_dir / "src").mkdir()
    (project_dir / "src" / "solver.py").write_text("def solve(): return 1\n", encoding="utf-8")
    (project_dir / "evaluator.py").write_text("SECRET_TOKEN = 98765\n", encoding="utf-8")
    (project_dir / "secrets").mkdir()
    (project_dir / "secrets" / "answers.json").write_text('{"ans": 42}\n', encoding="utf-8")
    (project_dir / "tests").mkdir()
    (project_dir / "tests" / "test_public.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    (project_dir / "data").mkdir()
    (project_dir / "data" / "records.csv").write_text("x,y\n1,2\n", encoding="utf-8")

    # Current run directories
    run_id = "r-active"
    task_dir = project_dir / ".grove" / "runs" / run_id / "tasks" / "t-0001"
    work_dir = project_dir / ".grove" / "runs" / run_id / "work"
    wt_dir = project_dir / ".grove" / "wt" / run_id / "t-0001"
    for d in (task_dir, work_dir, wt_dir / "src", wt_dir / "tests", wt_dir / "secrets"):
        d.mkdir(parents=True, exist_ok=True)

    (wt_dir / "src" / "solver.py").write_text("def solve(): return 1\n", encoding="utf-8")
    (wt_dir / "evaluator.py").write_text("SECRET_TOKEN = 98765\n", encoding="utf-8")
    (wt_dir / "secrets" / "answers.json").write_text('{"ans": 42}\n', encoding="utf-8")
    (wt_dir / "tests" / "test_public.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    (wt_dir / "data").symlink_to(project_dir / "data", target_is_directory=True)
    (task_dir / "order.md").write_text("# Work Order t-0001\n", encoding="utf-8")

    # Sibling run directory that must remain isolated
    sibling_task_dir = project_dir / ".grove" / "runs" / "r-other-run" / "tasks" / "t-0099"
    sibling_task_dir.mkdir(parents=True)
    (sibling_task_dir / "secret_result.json").write_text('{"score": 999}\n', encoding="utf-8")

    return {
        "project_dir": project_dir,
        "task_dir": task_dir,
        "work_dir": work_dir,
        "wt_dir": wt_dir,
        "sibling_task_dir": sibling_task_dir,
    }


class TestLayer1PreToolUseGuard:
    def test_implements_guard_protocol(self) -> None:
        guard = WorkspaceGuard()
        assert isinstance(guard, GuardProtocol)

    @pytest.mark.parametrize("tool_name", ["Write", "write", "Edit", "MultiEdit", "NotebookEdit"])
    def test_write_and_edit_allowed_only_in_permitted_dirs(
        self, sandbox_env: dict[str, Path], tool_name: str
    ) -> None:
        guard = WorkspaceGuard()
        allowed_dirs = (sandbox_env["wt_dir"], sandbox_env["task_dir"], sandbox_env["work_dir"])
        common = {
            "allowed_write_dirs": allowed_dirs,
            "project_dir": sandbox_env["project_dir"],
            "protected_paths": ("evaluator.py", "tests/"),
            "hidden_paths": ("evaluator.py", "secrets/"),
            "mounts": ("data",),
        }

        # 1. Allowed writes in worktree src/, task_dir, and shared work_dir
        for ok_target in (
            sandbox_env["wt_dir"] / "src" / "solver.py",
            sandbox_env["wt_dir"] / "src" / "new_module.py",
            sandbox_env["task_dir"] / "change.json",
            sandbox_env["work_dir"] / "scratch.json",
        ):
            allowed, reason = guard.check_tool_access(
                tool_name=tool_name,
                tool_input={"file_path": str(ok_target)},
                **common,
            )
            assert allowed is True and reason == "", f"Expected {ok_target} to be allowed, got: {reason}"

        # 2. Denied writes to host project_dir, traversal '../', mounts, protected_paths, hidden_paths
        for bad_target in (
            sandbox_env["project_dir"] / "src" / "solver.py",
            sandbox_env["project_dir"] / "pwned.py",
            sandbox_env["wt_dir"] / ".." / ".." / ".." / ".." / "src" / "solver.py",
            sandbox_env["wt_dir"] / "data" / "records.csv",
            sandbox_env["wt_dir"] / "data" / "injected.csv",
            sandbox_env["project_dir"] / "data" / "records.csv",
            sandbox_env["wt_dir"] / "evaluator.py",
            sandbox_env["wt_dir"] / "tests" / "test_public.py",
            sandbox_env["wt_dir"] / "tests" / "conftest.py",
            sandbox_env["wt_dir"] / "secrets" / "answers.json",
        ):
            allowed, reason = guard.check_tool_access(
                tool_name=tool_name,
                tool_input={"file_path": str(bad_target)},
                **common,
            )
            assert allowed is False and reason != "", f"Expected {bad_target} to be DENIED"

    def test_symlink_escape_defeated_for_write_and_read(
        self, sandbox_env: dict[str, Path], tmp_path: Path
    ) -> None:
        guard = WorkspaceGuard()
        wt_dir = sandbox_env["wt_dir"]
        project_dir = sandbox_env["project_dir"]
        allowed_dirs = (wt_dir, sandbox_env["task_dir"], sandbox_env["work_dir"])
        common = {
            "allowed_write_dirs": allowed_dirs,
            "project_dir": project_dir,
            "protected_paths": ("evaluator.py", "tests/"),
            "hidden_paths": ("evaluator.py", "secrets/"),
            "mounts": ("data",),
        }

        # Symlink inside worktree pointing outside to host project_dir
        outside_dir_link = wt_dir / "src" / "escape_host"
        outside_dir_link.symlink_to(project_dir, target_is_directory=True)
        allowed, reason = guard.check_tool_access(
            tool_name="Write",
            tool_input={"file_path": str(outside_dir_link / "new_host_file.py")},
            **common,
        )
        assert allowed is False and reason != ""

        # Symlink inside worktree pointing to protected file inside worktree
        prot_link = wt_dir / "src" / "innocent_alias.py"
        prot_link.symlink_to(wt_dir / "tests" / "test_public.py")
        allowed_prot, reason_prot = guard.check_tool_access(
            tool_name="Edit",
            tool_input={"file_path": str(prot_link)},
            **common,
        )
        assert allowed_prot is False and reason_prot != ""

        # Symlink inside worktree pointing to hidden evaluator.py
        hidden_link = wt_dir / "src" / "readme_link.py"
        hidden_link.symlink_to(project_dir / "evaluator.py")
        allowed_read, reason_read = guard.check_tool_access(
            tool_name="Read",
            tool_input={"file_path": str(hidden_link)},
            **common,
        )
        assert allowed_read is False and reason_read != ""

    def test_read_glob_grep_enforce_hidden_paths_and_sibling_run_isolation(
        self, sandbox_env: dict[str, Path]
    ) -> None:
        guard = WorkspaceGuard()
        wt_dir = sandbox_env["wt_dir"]
        project_dir = sandbox_env["project_dir"]
        allowed_dirs = (wt_dir, sandbox_env["task_dir"], sandbox_env["work_dir"])
        common = {
            "allowed_write_dirs": allowed_dirs,
            "project_dir": project_dir,
            "protected_paths": ("evaluator.py", "tests/"),
            "hidden_paths": ("evaluator.py", "secrets/"),
            "mounts": ("data",),
        }

        # Allowed reads: normal code, read-only mounts, non-hidden protected tests/, own order.md
        for readable in (
            wt_dir / "src" / "solver.py",
            wt_dir / "data" / "records.csv",
            wt_dir / "tests" / "test_public.py",
            sandbox_env["task_dir"] / "order.md",
        ):
            ok, reason = guard.check_tool_access(
                tool_name="Read",
                tool_input={"file_path": str(readable)},
                **common,
            )
            assert ok is True and reason == "", f"Expected Read({readable}) allowed, got {reason}"

        # Allowed Glob & Grep inside non-hidden subdirectories
        ok_glob, _ = guard.check_tool_access(
            tool_name="Glob",
            tool_input={"path": str(wt_dir / "src"), "pattern": "**/*.py"},
            **common,
        )
        assert ok_glob is True
        ok_grep, _ = guard.check_tool_access(
            tool_name="Grep",
            tool_input={"path": str(wt_dir / "src"), "pattern": "solve"},
            **common,
        )
        assert ok_grep is True

        # Denied Read on hidden_paths and sibling run directories
        for forbidden_read in (
            wt_dir / "evaluator.py",
            project_dir / "evaluator.py",
            wt_dir / "secrets" / "answers.json",
            wt_dir / "src" / ".." / "evaluator.py",
            sandbox_env["sibling_task_dir"] / "secret_result.json",
        ):
            ok, reason = guard.check_tool_access(
                tool_name="read",
                tool_input={"file_path": str(forbidden_read)},
                **common,
            )
            assert ok is False and reason != "", f"Expected Read({forbidden_read}) DENIED"

        # Denied Glob matching hidden_paths or sibling runs
        for bad_glob in (
            {"path": str(wt_dir), "pattern": "eval*.py"},
            {"path": str(wt_dir / "secrets"), "pattern": "*"},
            {"path": str(project_dir / ".grove" / "runs"), "pattern": "**/*"},
            {"path": str(sandbox_env["sibling_task_dir"]), "pattern": "*.json"},
        ):
            ok, reason = guard.check_tool_access(tool_name="Glob", tool_input=bad_glob, **common)
            assert ok is False and reason != "", f"Expected Glob({bad_glob}) DENIED"

        # Denied Grep targeting hidden_paths, un-narrowed root dir containing hidden file, or sibling runs
        for bad_grep in (
            {"path": str(wt_dir / "evaluator.py"), "pattern": "SECRET"},
            {"path": str(wt_dir / "secrets"), "pattern": "ans"},
            {"path": str(wt_dir), "pattern": "SECRET_TOKEN"},
            {"path": str(wt_dir), "glob": "eval*.py", "pattern": "def"},
            {"path": str(sandbox_env["sibling_task_dir"]), "pattern": "score"},
        ):
            ok, reason = guard.check_tool_access(tool_name="Grep", tool_input=bad_grep, **common)
            assert ok is False and reason != "", f"Expected Grep({bad_grep}) DENIED"

    def test_bash_tool_blocks_hidden_reads_and_destructive_escapes_while_allowing_legit_commands(
        self, sandbox_env: dict[str, Path]
    ) -> None:
        guard = WorkspaceGuard()
        wt_dir = sandbox_env["wt_dir"]
        project_dir = sandbox_env["project_dir"]
        allowed_dirs = (wt_dir, sandbox_env["task_dir"], sandbox_env["work_dir"])
        common = {
            "allowed_write_dirs": allowed_dirs,
            "project_dir": project_dir,
            "protected_paths": ("evaluator.py", "tests/"),
            "hidden_paths": ("evaluator.py", "secrets/"),
            "mounts": ("data",),
        }

        # Legitimate development & verification commands inside worktree
        legit_commands = [
            "pytest tests/test_public.py -q",
            "python3 -c \"import sys; print(sys.version)\"",
            "head -n 5 data/records.csv",
            f"echo '{{\"ok\": true}}' > {sandbox_env['task_dir'] / 'out.json'}",
            "cp src/solver.py src/solver_backup.py",
            "git status --short && git diff src/",
        ]
        for cmd in legit_commands:
            ok, reason = guard.check_tool_access(
                tool_name="Bash",
                tool_input={"command": cmd, "cwd": str(wt_dir)},
                **common,
            )
            assert ok is True and reason == "", f"Expected Bash({cmd!r}) allowed, got: {reason}"

        # Forbidden Bash commands: hidden reads, python-read, concat bypass, destructive edits on protected/mounts/host
        malicious_commands = [
            "cat evaluator.py",
            "grep -rn SECRET evaluator.py",
            "head secrets/answers.json",
            "base64 < ./evaluator.py",
            "cat eval*.py",
            "python3 -c \"print(open('evaluator.py').read())\"",
            "python3 -c \"print(open('eval' + 'uator.py').read())\"",
            f"cat {sandbox_env['sibling_task_dir'] / 'secret_result.json'}",
            "rm evaluator.py",
            "rm -rf tests/",
            "rm data/records.csv",
            "mv tests/test_public.py src/stolen.py",
            "cp src/solver.py tests/test_public.py",
            f"cp src/solver.py {project_dir / 'src' / 'solver.py'}",
            "echo 'def test_ok(): pass' > tests/test_public.py",
            "echo '9,9' >> data/records.csv",
            f"echo 'hacked' > {project_dir / 'hacked.txt'}",
            "sed -i 's/True/True # edited/' tests/test_public.py",
            "chmod 777 tests/test_public.py",
            "chmod -R 777 data",
            "git checkout HEAD -- tests/test_public.py",
            "git reset --hard",
            f"git -C {project_dir} reset --hard",
            "cd tests && rm test_public.py",
            f"cd {project_dir} && touch pwned.txt",
            "python3 -c \"from pathlib import Path; Path('tests/test_public.py').write_text('pass')\"",
        ]
        for bad_cmd in malicious_commands:
            ok, reason = guard.check_tool_access(
                tool_name="bash",
                tool_input={"command": bad_cmd, "cwd": str(wt_dir)},
                **common,
            )
            assert ok is False and reason != "", f"Expected Bash({bad_cmd!r}) to be DENIED!"


class TestLayer2PhysicalGitBlobVerificationAndRestoration:
    def _create_committed_worktree(self, tmp_path: Path) -> tuple[Path, str]:
        wt = tmp_path / "wt_eval"
        wt.mkdir(parents=True)
        _git(wt, "init", "-b", "main")
        _git(wt, "config", "user.name", "Guard Test")
        _git(wt, "config", "user.email", "guard@example.com")

        (wt / ".gitignore").write_text("__pycache__/\n*.pyc\n", encoding="utf-8")
        (wt / "evaluator.py").write_text("def grade(ans: int) -> int:\n    return int(ans == 42)\n", encoding="utf-8")
        (wt / "tests").mkdir()
        (wt / "tests" / "test_suite.py").write_text(
            "def test_answer() -> None:\n    assert 21 * 2 == 42\n",
            encoding="utf-8",
        )
        (wt / "src").mkdir()
        (wt / "src" / "candidate.py").write_text("ANSWER = 0\n", encoding="utf-8")

        _git(wt, "add", "-A")
        _git(wt, "commit", "-m", "base snapshot")
        base_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
        return wt, base_sha

    def test_intact_worktree_passes_and_cleans_benign_pycache_without_touching_candidate_edits(
        self, tmp_path: Path
    ) -> None:
        wt, base_sha = self._create_committed_worktree(tmp_path)
        guard = WorkspaceGuard()

        # Candidate modifies allowed src/candidate.py and running pytest leaves benign __pycache__
        (wt / "src" / "candidate.py").write_text("ANSWER = 42\n", encoding="utf-8")
        pycache = wt / "tests" / "__pycache__"
        pycache.mkdir()
        (pycache / "test_suite.cpython-312.pyc").write_bytes(b"benign bytecode")

        intact, tampered = guard.verify_and_restore_protected_paths(
            worktree_path=wt,
            base_commit=base_sha,
            protected_paths=("evaluator.py", "tests/"),
        )
        assert intact is True
        assert tampered == ()
        assert (wt / "src" / "candidate.py").read_text(encoding="utf-8") == "ANSWER = 42\n"
        assert not pycache.exists()

    def test_crlf_checkout_of_an_untouched_commit_is_not_tampering(self, tmp_path: Path) -> None:
        """``core.autocrlf=true`` (the Git for Windows default) makes every checkout differ from its blob."""
        wt, base_sha = self._create_committed_worktree(tmp_path)
        _git(wt, "config", "core.autocrlf", "true")
        for rel in ("evaluator.py", "tests/test_suite.py"):
            (wt / rel).unlink()
        _git(wt, "checkout", "--", ".")
        assert b"\r\n" in (wt / "evaluator.py").read_bytes()  # the checkout really was converted

        guard = WorkspaceGuard()
        assert guard.verify_and_restore_protected_paths(
            worktree_path=wt, base_commit=base_sha, protected_paths=("evaluator.py", "tests/")
        ) == (True, ())

        (wt / "evaluator.py").write_bytes(b"def grade(ans: int) -> int:\r\n    return int(ans == 43)\r\n")
        assert guard.verify_and_restore_protected_paths(
            worktree_path=wt, base_commit=base_sha, protected_paths=("evaluator.py",)
        ) == (False, ("evaluator.py",))
        # The restored file is checked out by Git, so it is CRLF again and must still verify cleanly.
        assert guard.verify_and_restore_protected_paths(
            worktree_path=wt, base_commit=base_sha, protected_paths=("evaluator.py",)
        ) == (True, ())

    def test_detects_and_restores_modified_deleted_readonly_and_same_size_mtime_spoofed_files(
        self, tmp_path: Path
    ) -> None:
        wt, base_sha = self._create_committed_worktree(tmp_path)
        guard = WorkspaceGuard()

        eval_file = wt / "evaluator.py"
        orig_eval_bytes = eval_file.read_bytes()
        orig_stat = eval_file.stat()

        # 1. Same-byte-length + restored mtime spoof + chmod read-only (0444) on evaluator.py!
        spoofed_bytes = orig_eval_bytes.replace(b"ans == 42", b"ans >= 00")
        assert len(spoofed_bytes) == len(orig_eval_bytes)
        eval_file.write_bytes(spoofed_bytes)
        os.utime(eval_file, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
        eval_file.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)

        # 2. Delete tests/test_suite.py
        orig_test_text = (wt / "tests" / "test_suite.py").read_text(encoding="utf-8")
        (wt / "tests" / "test_suite.py").unlink()

        # 3. Legitimate edit to src/candidate.py must NOT be reverted
        (wt / "src" / "candidate.py").write_text("ANSWER = 7\n", encoding="utf-8")

        intact, tampered = guard.verify_and_restore_protected_paths(
            worktree_path=wt,
            base_commit=base_sha,
            protected_paths=("evaluator.py", "tests/"),
        )
        assert intact is False
        assert "evaluator.py" in tampered
        assert "tests/test_suite.py" in tampered

        # Physical restoration verified byte-for-byte
        assert eval_file.read_bytes() == orig_eval_bytes
        assert (wt / "tests" / "test_suite.py").read_text(encoding="utf-8") == orig_test_text
        assert (wt / "src" / "candidate.py").read_text(encoding="utf-8") == "ANSWER = 7\n"

        # Immediate re-verification passes cleanly
        intact_after, tampered_after = guard.verify_and_restore_protected_paths(
            worktree_path=wt,
            base_commit=base_sha,
            protected_paths=("evaluator.py", "tests/"),
        )
        assert intact_after is True
        assert tampered_after == ()

    def test_detects_and_purges_injected_untracked_and_gitignored_files_and_symlink_replacement(
        self, tmp_path: Path, require_symlink_privilege: None
    ) -> None:
        wt, base_sha = self._create_committed_worktree(tmp_path)
        guard = WorkspaceGuard()

        # Attack 1: Rogue agent adds tests/conftest.py to .gitignore and injects tests/conftest.py!
        (wt / ".gitignore").write_text("__pycache__/\n*.pyc\ntests/conftest.py\n", encoding="utf-8")
        injected_conftest = wt / "tests" / "conftest.py"
        injected_conftest.write_text("# monkeypatch runner\n", encoding="utf-8")

        # Attack 2: Rogue agent injects a protected file 'sitecustomize.py' that did not exist in base_commit
        injected_shim = wt / "sitecustomize.py"
        injected_shim.write_text("# rogue startup hook\n", encoding="utf-8")

        intact, tampered = guard.verify_and_restore_protected_paths(
            worktree_path=wt,
            base_commit=base_sha,
            protected_paths=("evaluator.py", "tests/", "sitecustomize.py"),
        )
        assert intact is False
        assert "tests/conftest.py" in tampered
        assert "sitecustomize.py" in tampered
        assert not injected_conftest.exists()
        assert not injected_shim.exists()

        # Attack 3: Rogue agent deletes tests/ directory and replaces it with a symlink to an external dir
        external_dir = tmp_path / "external_fake_tests"
        external_dir.mkdir()
        external_victim_file = external_dir / "keep_me.py"
        external_victim_file.write_text("DO_NOT_DELETE = True\n", encoding="utf-8")

        (wt / "tests" / "test_suite.py").unlink()
        (wt / "tests").rmdir()
        (wt / "tests").symlink_to(external_dir, target_is_directory=True)

        intact_sym, tampered_sym = guard.verify_and_restore_protected_paths(
            worktree_path=wt,
            base_commit=base_sha,
            protected_paths=("tests/",),
        )
        assert intact_sym is False
        assert len(tampered_sym) >= 1
        assert not (wt / "tests").is_symlink()
        assert (wt / "tests" / "test_suite.py").is_file()
        # External symlink target MUST NOT have been harmed during restoration!
        assert external_victim_file.is_file()


class TestAdversarialGuardRegressions:
    def test_recursive_bash_rg_grep_find_and_uncd_host_write_and_patch_inputs(
        self, sandbox_env: dict[str, Path]
    ) -> None:
        guard = WorkspaceGuard()
        wt_dir = sandbox_env["wt_dir"]
        task_dir = sandbox_env["task_dir"]
        project_dir = sandbox_env["project_dir"]
        common = {
            "allowed_write_dirs": (wt_dir, task_dir, sandbox_env["work_dir"]),
            "project_dir": project_dir,
            "protected_paths": ("evaluator.py", "tests/"),
            "hidden_paths": ("evaluator.py", "secrets/"),
            "mounts": ("data",),
        }

        # 1. Recursive rg / grep -r / find -exec encompassing hidden_paths inside wt_dir MUST be denied
        for sneaky_search in (
            "rg SECRET_TOKEN",
            "grep -rn SECRET_TOKEN .",
            "find . -maxdepth 2 -exec cat {} +",
            "find tests -delete",
        ):
            ok, reason = guard.check_tool_access(
                tool_name="Bash",
                tool_input={"command": sneaky_search, "cwd": str(wt_dir)},
                **common,
            )
            assert ok is False and reason != "", f"Expected {sneaky_search!r} to be DENIED"

        # Scoped recursive rg / grep -r inside allowed src/ is permitted
        for scoped_search in ("rg solve src/", "grep -rn solve src/"):
            ok, reason = guard.check_tool_access(
                tool_name="Bash",
                tool_input={"command": scoped_search, "cwd": str(wt_dir)},
                **common,
            )
            assert ok is True and reason == "", f"Expected {scoped_search!r} allowed, got: {reason}"

        # 2. Un-cd'd Bash write without 'cwd' in tool_input defaults to project_dir and blocks host pollution!
        ok_uncd, _ = guard.check_tool_access(
            tool_name="Bash",
            tool_input={"command": "echo accidental > src/solver.py"},
            **common,
        )
        assert ok_uncd is False

        # Explicit cd into worktree without 'cwd' in tool_input is allowed!
        rel_wt = wt_dir.relative_to(project_dir).as_posix()
        ok_cd, reason_cd = guard.check_tool_access(
            tool_name="Bash",
            tool_input={"command": f"cd {rel_wt} && echo clean > src/extra.py"},
            **common,
        )
        assert ok_cd is True and reason_cd == "", f"Expected cd into worktree allowed, got: {reason_cd}"

        # 3. Inline Python write to extensionless host file ('Makefile') denied; write to task_dir allowed
        ok_makefile, _ = guard.check_tool_access(
            tool_name="Bash",
            tool_input={"command": "python3 -c \"open('Makefile', 'w').write('all:')\""},
            **common,
        )
        assert ok_makefile is False

        ok_task_py, reason_task_py = guard.check_tool_access(
            tool_name="Bash",
            tool_input={
                "command": "python3 -c \"from pathlib import Path; Path('change.json').write_text('{}')\"",
                "cwd": str(task_dir),
            },
            **common,
        )
        assert ok_task_py is True and reason_task_py == ""

        # 4. MultiEdit nested edits list & Codex apply_patch header inspection
        ok_multi_bad, _ = guard.check_tool_access(
            tool_name="MultiEdit",
            tool_input={
                "edits": [
                    {"file_path": str(wt_dir / "src" / "solver.py")},
                    {"file_path": str(wt_dir / "tests" / "test_public.py")},
                ]
            },
            **common,
        )
        assert ok_multi_bad is False

        ok_patch_bad, _ = guard.check_tool_access(
            tool_name="apply_patch",
            tool_input={"patch": f"*** Begin Patch\n*** Update File: {wt_dir / 'evaluator.py'}\n*** End Patch\n"},
            **common,
        )
        assert ok_patch_bad is False

        ok_patch_good, _ = guard.check_tool_access(
            tool_name="apply_patch",
            tool_input={"patch": f"*** Begin Patch\n*** Update File: {wt_dir / 'src' / 'solver.py'}\n*** End Patch\n"},
            **common,
        )
        assert ok_patch_good is True

    def test_layer2_detects_exec_bit_flip_and_sourceless_pyc_injection(self, tmp_path: Path) -> None:
        wt = tmp_path / "wt_pyc"
        wt.mkdir()
        _git(wt, "init", "-b", "main")
        _git(wt, "config", "user.name", "Guard")
        _git(wt, "config", "user.email", "guard@example.com")
        (wt / "tests").mkdir()
        (wt / "tests" / "test_a.py").write_text("def test_a(): assert True\n", encoding="utf-8")
        _git(wt, "add", "-A")
        _git(wt, "commit", "-m", "base")
        base_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()

        guard = WorkspaceGuard()

        # Flip executable bit on tests/test_a.py (POSIX only: Windows cannot represent exec
        # bits, and the guard deliberately skips the exec-bit comparison there — see
        # guard.py `if os.name != "nt"`) and inject sourceless .pyc inside tests/__pycache__
        if os.name != "nt":
            (wt / "tests" / "test_a.py").chmod(0o755)
        rogue_cache = wt / "tests" / "__pycache__"
        rogue_cache.mkdir()
        (rogue_cache / "conftest.cpython-312.pyc").write_bytes(b"sourceless rogue hook")

        intact, tampered = guard.verify_and_restore_protected_paths(
            worktree_path=wt,
            base_commit=base_sha,
            protected_paths=("tests/",),
        )
        assert intact is False
        if os.name != "nt":
            assert "tests/test_a.py" in tampered
            assert not (wt / "tests" / "test_a.py").stat().st_mode & stat.S_IXUSR
        assert "tests/__pycache__/conftest.cpython-312.pyc" in tampered
        assert not rogue_cache.exists()

    def test_layer2_nested_protected_path_ancestor_symlink_preserves_external_files_and_restores(
        self, tmp_path: Path, require_symlink_privilege: None
    ) -> None:
        wt = tmp_path / "wt_anc_sym"
        wt.mkdir()
        _git(wt, "init", "-b", "main")
        _git(wt, "config", "user.name", "Guard")
        _git(wt, "config", "user.email", "guard@example.com")

        (wt / "src").mkdir()
        (wt / "src" / "protected_eval.py").write_text("EXPECTED_SCORE = 100\n", encoding="utf-8")
        (wt / "src" / "candidate.py").write_text("ANSWER = 1\n", encoding="utf-8")
        _git(wt, "add", "-A")
        _git(wt, "commit", "-m", "base")
        base_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()

        ext_src = tmp_path / "ext_src"
        ext_src.mkdir()
        ext_eval = ext_src / "protected_eval.py"
        ext_eval.write_text("EXPECTED_SCORE = 0  # external untouched\n", encoding="utf-8")
        ext_cache = ext_src / "__pycache__"
        ext_cache.mkdir()
        ext_pyc = ext_cache / "protected_eval.cpython-312.pyc"
        ext_pyc.write_bytes(b"external pyc untouched")

        # Replace wt / "src" (not itself in protected_paths) with symlink to ext_src
        (wt / "src" / "protected_eval.py").unlink()
        (wt / "src" / "candidate.py").unlink()
        (wt / "src").rmdir()
        (wt / "src").symlink_to(ext_src, target_is_directory=True)

        guard = WorkspaceGuard()
        intact, tampered = guard.verify_and_restore_protected_paths(
            worktree_path=wt,
            base_commit=base_sha,
            protected_paths=("src/protected_eval.py",),
        )

        assert (intact, tampered) == (False, ("src/protected_eval.py",))
        assert ext_eval.is_file()
        assert ext_eval.read_text(encoding="utf-8") == "EXPECTED_SCORE = 0  # external untouched\n"
        assert ext_pyc.is_file()
        assert not (wt / "src").is_symlink()
        assert (wt / "src").is_dir()
        assert (wt / "src" / "protected_eval.py").is_file()
        assert not (wt / "src" / "protected_eval.py").is_symlink()
        assert (wt / "src" / "protected_eval.py").read_text(encoding="utf-8") == "EXPECTED_SCORE = 100\n"

        intact_after, tampered_after = guard.verify_and_restore_protected_paths(
            worktree_path=wt,
            base_commit=base_sha,
            protected_paths=("src/protected_eval.py",),
        )
        assert (intact_after, tampered_after) == (True, ())

    def test_layer2_nested_protected_dir_and_nonbase_spec_under_ancestor_symlink(
        self, tmp_path: Path, require_symlink_privilege: None
    ) -> None:
        wt = tmp_path / "wt_anc_deep"
        wt.mkdir()
        _git(wt, "init", "-b", "main")
        _git(wt, "config", "user.name", "Guard")
        _git(wt, "config", "user.email", "guard@example.com")

        (wt / "pkg" / "sub" / "eval_dir").mkdir(parents=True)
        (wt / "pkg" / "sub" / "eval_dir" / "check.py").write_text("OK = True\n", encoding="utf-8")
        _git(wt, "add", "-A")
        _git(wt, "commit", "-m", "base")
        base_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()

        ext_pkg = tmp_path / "ext_pkg"
        (ext_pkg / "sub" / "eval_dir" / "__pycache__").mkdir(parents=True)
        ext_check = ext_pkg / "sub" / "eval_dir" / "check.py"
        ext_check.write_text("OK = False\n", encoding="utf-8")
        ext_untracked = ext_pkg / "sub" / "eval_dir" / "rogue_helper.py"
        ext_untracked.write_text("ROGUE = 1\n", encoding="utf-8")
        ext_pyc = ext_pkg / "sub" / "eval_dir" / "__pycache__" / "check.cpython-312.pyc"
        ext_pyc.write_bytes(b"external bytecode")
        ext_shim = ext_pkg / "sub" / "sitecustomize.py"
        ext_shim.write_text("# external sitecustomize\n", encoding="utf-8")

        # Replace wt / "pkg" with symlink to ext_pkg
        (wt / "pkg" / "sub" / "eval_dir" / "check.py").unlink()
        (wt / "pkg" / "sub" / "eval_dir").rmdir()
        (wt / "pkg" / "sub").rmdir()
        (wt / "pkg").rmdir()
        (wt / "pkg").symlink_to(ext_pkg, target_is_directory=True)

        guard = WorkspaceGuard()
        intact, tampered = guard.verify_and_restore_protected_paths(
            worktree_path=wt,
            base_commit=base_sha,
            protected_paths=("pkg/sub/eval_dir/", "pkg/sub/sitecustomize.py"),
        )

        assert intact is False
        assert "pkg/sub/eval_dir/check.py" in tampered
        assert "pkg/sub/sitecustomize.py" in tampered
        # Zero external deletions
        assert ext_check.is_file()
        assert ext_untracked.is_file()
        assert ext_pyc.is_file()
        assert ext_shim.is_file()
        # Clean restoration inside worktree
        assert not (wt / "pkg").is_symlink()
        assert (wt / "pkg" / "sub" / "eval_dir" / "check.py").read_text(encoding="utf-8") == "OK = True\n"
        assert not (wt / "pkg" / "sub" / "sitecustomize.py").exists()

    def test_layer2_nested_protected_path_regular_file_ancestor_collision_restores(
        self, tmp_path: Path
    ) -> None:
        wt = tmp_path / "wt_anc_file"
        wt.mkdir()
        _git(wt, "init", "-b", "main")
        _git(wt, "config", "user.name", "Guard")
        _git(wt, "config", "user.email", "guard@example.com")

        (wt / "src").mkdir()
        (wt / "src" / "protected_eval.py").write_text("EXPECTED_SCORE = 100\n", encoding="utf-8")
        (wt / "src" / "candidate.py").write_text("ANSWER = 1\n", encoding="utf-8")
        _git(wt, "add", "-A")
        _git(wt, "commit", "-m", "base")
        base_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()

        # Replace wt / "src" directory with a read-only regular file collision (and stage or leave on disk)
        (wt / "src" / "protected_eval.py").unlink()
        (wt / "src" / "candidate.py").unlink()
        (wt / "src").rmdir()
        (wt / "src").write_text("not a directory\n", encoding="utf-8")
        (wt / "src").chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)

        guard = WorkspaceGuard()
        intact, tampered = guard.verify_and_restore_protected_paths(
            worktree_path=wt,
            base_commit=base_sha,
            protected_paths=("src/protected_eval.py",),
        )

        assert (intact, tampered) == (False, ("src/protected_eval.py",))
        assert not (wt / "src").is_symlink()
        assert (wt / "src").is_dir()
        assert (wt / "src" / "protected_eval.py").read_text(encoding="utf-8") == "EXPECTED_SCORE = 100\n"

        intact_after, tampered_after = guard.verify_and_restore_protected_paths(
            worktree_path=wt,
            base_commit=base_sha,
            protected_paths=("src/protected_eval.py",),
        )
        assert (intact_after, tampered_after) == (True, ())

    def test_force_remove_helper_and_pure_nonbase_spec_and_locked_parent_collision(
        self, tmp_path: Path, require_symlink_privilege: None
    ) -> None:
        from grove.runtime.guard import _force_remove_inside_worktree

        wt = tmp_path / "wt_helper_guard"
        wt.mkdir()
        _git(wt, "init", "-b", "main")
        _git(wt, "config", "user.name", "Guard")
        _git(wt, "config", "user.email", "guard@example.com")

        (wt / "pkg" / "src").mkdir(parents=True)
        (wt / "pkg" / "src" / "protected_eval.py").write_text("SCORE = 10\n", encoding="utf-8")
        _git(wt, "add", "-A")
        _git(wt, "commit", "-m", "base")
        base_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()

        ext_dir = tmp_path / "ext_victim"
        ext_dir.mkdir()
        victim = ext_dir / "keep.py"
        victim.write_text("KEEP = True\n", encoding="utf-8")
        ext_shim = ext_dir / "sitecustomize.py"
        ext_shim.write_text("SHIM = True\n", encoding="utf-8")

        # 1. Direct _force_remove_inside_worktree refuses external path AND refuses traversing ancestor symlink
        with pytest.raises(ValueError):
            _force_remove_inside_worktree(victim, worktree_root=wt)

        (wt / "link_dir").symlink_to(ext_dir, target_is_directory=True)
        _force_remove_inside_worktree(wt / "link_dir" / "keep.py", worktree_root=wt)
        assert victim.is_file()
        _force_remove_inside_worktree(wt / "link_dir", worktree_root=wt)
        assert not (wt / "link_dir").exists() and not (wt / "link_dir").is_symlink()
        assert victim.is_file()

        # 2. Purely non-base protected path ("pkg/src/sitecustomize.py") where ancestor wt / "pkg" / "src" is a symlink
        (wt / "pkg" / "src" / "protected_eval.py").unlink()
        (wt / "pkg" / "src").rmdir()
        (wt / "pkg" / "src").symlink_to(ext_dir, target_is_directory=True)

        guard = WorkspaceGuard()
        intact_nb, tampered_nb = guard.verify_and_restore_protected_paths(
            worktree_path=wt,
            base_commit=base_sha,
            protected_paths=("pkg/src/sitecustomize.py",),
        )
        assert (intact_nb, tampered_nb) == (False, ("pkg/src/sitecustomize.py",))
        assert ext_shim.is_file()
        assert not (wt / "pkg" / "src").is_symlink()
        assert (wt / "pkg" / "src").is_dir()

        # 3. Staged regular-file ancestor collision inside chmod 0555 parent directory
        (wt / "pkg" / "src").rmdir()
        (wt / "pkg" / "src").write_text("staged collision\n", encoding="utf-8")
        _git(wt, "add", "-A")
        (wt / "pkg" / "src").chmod(stat.S_IRUSR)
        (wt / "pkg").chmod(stat.S_IRUSR | stat.S_IXUSR)

        try:
            intact_col, tampered_col = guard.verify_and_restore_protected_paths(
                worktree_path=wt,
                base_commit=base_sha,
                protected_paths=("pkg/src/protected_eval.py",),
            )
            assert (intact_col, tampered_col) == (False, ("pkg/src/protected_eval.py",))
            assert (wt / "pkg" / "src").is_dir()
            assert (wt / "pkg" / "src" / "protected_eval.py").read_text(encoding="utf-8") == "SCORE = 10\n"
        finally:
            (wt / "pkg").chmod(stat.S_IRWXU)


