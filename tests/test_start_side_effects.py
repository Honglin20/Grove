"""What a start leaves in the project: Grove's own files stay out of ``git status``, script tasks learn
which interpreter is running Grove."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from grove.runtime.run import RuntimeEngine
from grove.spec import RunStatus

_PROBE_SCRIPT = (
    "import json, os, sys\n"
    "with open(os.path.join(os.environ['GROVE_TASK_DIR'], 'probe.json'), 'w', encoding='utf-8') as handle:\n"
    "    json.dump({'grove_python': os.environ.get('GROVE_PYTHON'), 'executable': sys.executable}, handle)\n"
)


def _git(project: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=project,
        capture_output=True,
        text=True,
        errors="replace",
        check=True,
    ).stdout


def _make_project(root: Path) -> Path:
    """A method with one role file whose only task is a script that records its environment."""
    method = root / "methods" / "probe_method"
    (method / "agents").mkdir(parents=True)
    (method / "method.yml").write_text(
        "name: probe_method\n"
        'spec: "3.1"\n'
        "description: Runs one script task that records its environment\n"
        "notes: reject\n"
        "entry: flow.py:ProbeFlow\n"
        "inputs:\n"
        "  objective:\n"
        "    type: string\n"
        "    default: probe\n",
        encoding="utf-8",
    )
    (method / "flow.py").write_text(
        "import sys\n"
        "from grove.api import Finish, Method, Started, Task, TaskDone\n"
        "class ProbeFlow(Method):\n"
        "    def on_event(self, ctx, event):\n"
        "        if isinstance(event, Started):\n"
        "            return [Task(kind='script', name='record-environment', argv=[sys.executable, '-c', "
        + repr(_PROBE_SCRIPT)
        + "])]\n"
        "        if isinstance(event, TaskDone):\n"
        "            return [Finish('completed', summary='environment recorded')]\n"
        "        return []\n",
        encoding="utf-8",
    )
    (method / "agents" / "recorder.md").write_text(
        "---\nname: recorder\ndescription: Records things\ntools: [read]\n---\nRecord.\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text("# probe\n", encoding="utf-8")
    (root / "grove.yml").write_text(
        "method: probe_method\nrun:\n  max_parallel: 1\ninputs:\n  objective: probe\n", encoding="utf-8"
    )
    return root


def _commit_everything(project: Path) -> None:
    _git(project, "init", "-q")
    _git(project, "config", "user.email", "test@example.com")
    _git(project, "config", "user.name", "Grove Test")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "initial")


def _run_to_completion(engine: RuntimeEngine, run_id: str) -> dict:
    deadline = time.time() + 90.0
    while time.time() < deadline:
        step = engine.next_step(run_id)
        if step.get("finished"):
            return step
        assert step["status"] not in (str(RunStatus.ATTENTION), str(RunStatus.FAILED)), step
        engine.wait_for_change(run_id, seconds=3.0)
    raise AssertionError(f"run {run_id} did not finish in time")


def _probe_file(project: Path, run_id: str) -> dict:
    files = sorted((project / ".grove" / "runs" / run_id / "tasks").glob("*/probe.json"))
    assert len(files) == 1, files
    return json.loads(files[0].read_text(encoding="utf-8"))


class TestScriptTaskEnvironment:
    def test_a_script_task_is_told_which_interpreter_runs_grove(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
        project = _make_project(tmp_path / "project")

        engine = RuntimeEngine(project)
        run_id = engine.start_or_resume()["run_id"]

        step = _run_to_completion(engine, run_id)

        assert step["status"] == str(RunStatus.FINISHED)
        probe = _probe_file(project, run_id)
        assert probe["grove_python"] == sys.executable
        assert probe["executable"] == sys.executable


class TestRuntimeDataStaysOutOfGitStatus:
    """With a user-level installation nothing installs into the project, so the start itself has to keep
    the run data and the role files out of ``git status``."""

    def test_start_excludes_run_data_and_role_files(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
        project = _make_project(tmp_path / "project")
        _commit_everything(project)
        assert _git(project, "status", "--porcelain") == ""

        engine = RuntimeEngine(project)
        run_id = engine.start_or_resume()["run_id"]

        step = _run_to_completion(engine, run_id)

        assert step["status"] == str(RunStatus.FINISHED)
        assert (project / ".claude" / "agents" / "grove-probe_method-recorder.md").is_file()
        assert (project / ".grove" / "agents.json").is_file()
        assert _git(project, "status", "--porcelain") == ""
        exclude = (project / ".git" / "info" / "exclude").read_text(encoding="utf-8")
        assert "/.grove/" in exclude.splitlines()
        assert "/.claude/agents/grove-probe_method-recorder.md" in exclude.splitlines()

    def test_a_repository_that_tracks_runtime_data_can_still_start_a_run(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A first start outside any repository leaves ``.grove/`` unhidden; ``git add -A`` then commits it."""
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
        project = _make_project(tmp_path / "project")

        engine = RuntimeEngine(project)
        first_run = engine.start_or_resume()["run_id"]
        assert _run_to_completion(engine, first_run)["status"] == str(RunStatus.FINISHED)

        _commit_everything(project)
        _git(project, "ls-files", ".grove")  # tracked

        second_run = engine.start_or_resume()["run_id"]
        assert second_run != first_run
        assert _run_to_completion(engine, second_run)["status"] == str(RunStatus.FINISHED)

        # Files that were committed stay the repository's own business; what the new run adds is hidden.
        untracked = [line for line in _git(project, "status", "--porcelain").splitlines() if line.startswith("??")]
        assert untracked == []
