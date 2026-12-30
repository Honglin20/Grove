"""Codex installs coexist with Claude and CAC, including when they drive the same project."""

from __future__ import annotations

import asyncio
import json
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
from test_host_install_scopes import _engine, _install, _make_project, _tool_json

from grove.doctor import run_doctor
from grove.host import install_host
from grove.host.codex import HOOK_EVENTS, codex_home
from grove.host.hooks import load_hook_binding
from grove.host.registry import resolve_project_host
from grove.spec import HostName, resolve_grove_home, resolve_session_project_dir


@pytest.fixture(autouse=True)
def _private_grove_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "registry"))


def _hooks(directory: Path) -> dict[str, Any]:
    return json.loads((directory / "hooks.json").read_text(encoding="utf-8"))["hooks"]


def test_user_install_merges_repeatedly_and_respects_codex_home(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _make_project(tmp_path / "project")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "custom home"))
    home = codex_home()
    home.mkdir()
    config = home / "config.toml"
    original = (
        '# keep this\nmodel = "custom"\n[mcp_servers.elsewhere]\ncommand = "keep"\n'
        '[mcp_servers.grove]\ncommand = "old"\nenabled_tools = ["grove_next"]\n'
        '[mcp_servers.grove.env]\nEXTRA = "keep"\n'
    )
    config.write_text(original, encoding="utf-8")
    other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo hello"}]}
    hook_file = home / "hooks.json"
    old_hooks = json.dumps({"hooks": {"PreToolUse": [other]}, "description": "custom"})
    hook_file.write_text(old_hooks, encoding="utf-8")
    for _ in range(2):
        rc, receipt = _install(project, capsys, host="codex")
        assert rc == 0 and receipt["scope"] == "user" and "/hooks" in receipt["notice"]
        assert (resolve_grove_home() / "install-codex.json").is_file()
        assert not (resolve_grove_home() / "install.json").exists()
        assert not (project / ".grove").exists()
        assert not (project / ".codex").exists()
        assert not (Path.home() / ".codex").exists()
        assert not (Path.home() / ".claude").exists()
        text = config.read_text(encoding="utf-8")
        assert "# keep this" in text and str(project) not in text
        servers = tomllib.loads(text)["mcp_servers"]
        assert servers["elsewhere"]["command"] == "keep"
        assert servers["grove"]["enabled_tools"] == ["grove_next"]
        assert servers["grove"]["env"]["EXTRA"] == "keep"
        assert servers["grove"]["env"]["GROVE_CODEX_HOST"] == "1"
        assert "--project-dir" not in servers["grove"]["args"]
        assert _hooks(home)["PreToolUse"][0] == other
        assert [len(_hooks(home)[event]) for event in HOOK_EVENTS] == [2, 1, 1]
        assert (home / "config.toml.bak").read_text(encoding="utf-8") == original
        assert (home / "hooks.json.bak").read_text(encoding="utf-8") == old_hooks
    assert (home / "skills/grove-prepare/SKILL.md").is_file()
    skill = (home / "skills/grove/SKILL.md").read_text(encoding="utf-8")
    assert "spawn_agent" in skill and "run_in_background" not in skill and "GROVE_AGENT_OK" in skill
    assert skill.index("confirmation") < skill.index("grove_start(confirmed=true)")
    waiter = tomllib.loads((home / "agents/grove-waiter.toml").read_text(encoding="utf-8"))
    assert "grove_wait" in waiter["developer_instructions"]
    assert resolve_project_host(project) == HostName.CODEX
    assert run_doctor(project)["installed_host"] == "codex"
    config.write_text('model = "custom"\n', encoding="utf-8")
    checks = {c["name"]: c for c in run_doctor(project)["checks"]}
    assert not checks["mcp"]["ok"] and "mcp_servers.grove" in checks["mcp"]["detail"]
    config.write_text(text, encoding="utf-8")
    hook_file.write_text(old_hooks, encoding="utf-8")
    assert not run_doctor(project)["ok"]


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("config.toml", "invalid = ["),
        ("config.toml", '[mcp_servers.grove]\nurl = "https://example.org"\n'),
        ("config.toml", '[mcp_servers.grove]\ncwd = "/pinned"\n'),
        ("hooks.json", "[1]"),
        ("hooks.json", '{"hooks":{"Stop":5}}'),
        ("hooks.json", "{broken"),
    ],
)
def test_broken_or_conflicting_config_leaves_user_files_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], filename: str, content: str
) -> None:
    home = codex_home()
    home.mkdir()
    (home / "config.toml").write_text('model = "mine"', encoding="utf-8")
    (home / filename).write_text(content, encoding="utf-8")
    before = {f: f.read_bytes() for f in home.iterdir()}
    rc, error = _install(tmp_path, capsys, host="codex")
    assert rc == 1 and error["error"]
    assert {f: f.read_bytes() for f in home.iterdir()} == before
    assert not (resolve_grove_home() / "install-codex.json").exists()


@pytest.mark.parametrize("previous", ["claude", "cac"])
def test_both_scopes_preserve_other_host_and_role_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, previous: str
) -> None:
    project = _make_project(tmp_path / "project")
    install_host(project, host="claude", scope="user")
    install_host(project, host=previous)
    other_files = {
        p: (p.read_bytes(), p.stat().st_mtime_ns)
        for root in (Path.home(), project, resolve_grove_home())
        for p in root.rglob("*")
        if p.is_file()
    }
    install_host(project, host="codex", scope="user")
    receipt = install_host(project, host="codex", scope="project", method_ref="greedy")
    assert ".grove/install-codex.json" in receipt.written_files
    config = tomllib.loads((project / ".codex/config.toml").read_text(encoding="utf-8"))
    assert config["mcp_servers"]["grove"]["args"][-2:] == ["--project-dir", str(project)]
    assert (project / ".agents/skills/grove/SKILL.md").is_file()
    assert resolve_project_host(project) == previous
    monkeypatch.setenv("GROVE_CODEX_HOST", "1")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path / "other"))
    monkeypatch.chdir(project / "methods")
    assert resolve_session_project_dir() == project
    assert resolve_project_host(project) == HostName.CODEX
    assert resolve_project_host(project, previous) == previous
    assert _engine(project).prepare("alpha")["agents"] == ["grove-alpha-worker"]
    roles = project / ".codex/agents"
    assert not (roles / "grove-greedy-mutator.toml").exists()
    role = tomllib.loads((roles / "grove-alpha-worker.toml").read_text(encoding="utf-8"))
    assert role["name"] == "grove-alpha-worker" and role["developer_instructions"] == "Do the worker work.\n"
    assert _engine(project).prepare("alpha")["agents_refreshed"] is False
    for file, stat in other_files.items():
        assert file.is_file() and (file.read_bytes(), file.stat().st_mtime_ns) == stat, file
    monkeypatch.delenv("GROVE_CODEX_HOST")
    assert resolve_project_host(project) == previous
    assert run_doctor(project)["ok"]


def test_codex_mcp_and_installed_hooks_on_real_dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from grove.mcp import create_mcp_server

    project = _make_project(tmp_path / "grove project")
    install_host(project, host="codex", scope="user")
    monkeypatch.setenv("GROVE_CODEX_HOST", "1")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path / "other"))
    monkeypatch.chdir(project)
    engine = _engine(project)
    server = create_mcp_server(None, engine=engine)

    def mcp(name: str, **args: Any) -> dict[str, Any]:
        return _tool_json(asyncio.run(server.call_tool(name, args)))

    def hook(event: str, **args: Any) -> subprocess.CompletedProcess[str]:
        command = _hooks(codex_home())[event][0]["hooks"][0]["command"]
        return subprocess.run(
            command,
            shell=True,
            cwd=project,
            capture_output=True,
            encoding="utf-8",
            timeout=15,
            check=False,
            input=json.dumps({"session_id": "main", "cwd": str(project), **args}),
        )

    assert hook("Stop").stdout == ""
    assert not (project / ".grove").exists()
    assert mcp("grove_start")["error"] == "confirmation_required"
    run_id = mcp("grove_start", confirmed=True)["run_id"]
    assert hook("Stop").stdout == ""  # not driving until the first Grove tool call on the active run
    assert hook("PreToolUse", tool_name="mcp__grove__grove_next", tool_input={"run_id": run_id}).returncode == 0
    stop = json.loads(hook("Stop").stdout)
    assert stop["decision"] == "block" and "run_in_background" not in stop["reason"]
    result = mcp("grove_next", run_id=run_id)
    assert "spawn_agent" in result["instruction"] and "run_in_background" not in result["instruction"]
    item = result["dispatch"][0]
    read_command = item["prompt"].splitlines()[1].removeprefix("First run only: ")
    worker = {"agent_id": "worker", "agent_type": item["agent_name"]}
    compound = hook("PreToolUse", **worker, tool_name="Bash", tool_input={"command": read_command + "; echo hi"})
    assert compound.returncode == 2 and load_hook_binding(project, "worker") is None
    pre = hook("PreToolUse", **worker, tool_name="Bash", tool_input={"command": read_command})
    assert pre.returncode == 0, pre.stderr
    binding = load_hook_binding(project, "worker")
    assert binding and binding["task_id"] == item["task_id"] and binding["host"] == "codex"
    for command in (f"cat -- '{item['order_path']}'", f'Get-Content -Raw -LiteralPath "{item["order_path"]}"'):
        assert hook("PreToolUse", **worker, tool_name="Bash", tool_input={"command": command}).returncode == 0

    def patch(path: str) -> subprocess.CompletedProcess[str]:
        command = f"*** Begin Patch\n*** Add File: {path}\n+hello\n*** End Patch"
        return hook("PreToolUse", **worker, tool_name="apply_patch", tool_input={"command": command})

    assert patch(str(Path(item["order_path"]).parent / "output.txt")).returncode == 0
    blocked = patch("outside.txt")
    assert blocked.returncode == 2 and "blocked" in blocked.stderr
    assert json.loads(hook("SubagentStop", **worker).stdout)["decision"] == "block"
    mcp("grove_done", run_id=run_id, task_id=item["task_id"], dispatch=item["dispatch"])
    assert hook("SubagentStop", **worker).stdout == ""
    assert load_hook_binding(project, "worker") is None
    engine.control_run(run_id)
