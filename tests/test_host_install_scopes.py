"""Installation scopes, per-project role files, and the host hook contract (Spec v3.2 §6).

- ``grove install`` at user scope writes the constant parts once under the home directory and nothing
  into the project; the project scope keeps its layout but installs only the ``PreToolUse`` hook and
  the roles of one method.
- ``grove_start`` compiles the method's roles into the project, rewrites them when the method or its
  role files change, and removes the roles of the method that ran before.
- The hook binds one agent per file, does nothing while the project has no unfinished run, and its
  bindings are dropped once the subagent is over.
- Preparation, confirmation and start refusals come back as structured data.
"""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from grove import cli
from grove.host.claude import ClaudeHostAdapter
from grove.host.hooks import clear_hook_bindings, execute_hook_event, hook_binding_path, load_hook_binding
from grove.host.templates import load_skill_template, load_waiter_template
from grove.runtime.run import RuntimeEngine
from grove.spec import GUARD_SENTINEL_NAME, guard_is_on, resolve_grove_home

_FLOW = '''from grove.api import Method, Task


class Flow(Method):
    def on_event(self, ctx, event):
        if type(event).__name__ == "Started":
            return [Task(kind="agent", name=f"t{i}", role="worker", brief="work", deliverables=[]) for i in range(4)]
        return []
'''


class _StubExporter:
    """Keeps the detached web dashboard out of these tests."""

    def ensure_server(
        self,
        *,
        project_dir: Path,
        host: str = "127.0.0.1",
        port: int = 0,
        run_id: str | None = None,
    ) -> None:
        return None

    def export_run_archive(self, run_dir: Path) -> Path:
        return Path(run_dir) / "run-page.html"


def _make_project(
    root: Path,
    *,
    method: str = "alpha",
    roles: tuple[str, ...] = ("worker",),
    ask: bool = False,
    max_parallel: int | None = 4,
) -> Path:
    root.mkdir(parents=True)
    mdir = root / "methods" / method
    (mdir / "agents").mkdir(parents=True)
    (mdir / "flow.py").write_text(_FLOW, encoding="utf-8")
    inputs = "inputs:\n  goal:\n    type: string\n    ask: What is the goal?\n" if ask else ""
    (mdir / "method.yml").write_text(
        f'name: {method}\nspec: "3.1"\ndescription: test method\nentry: flow.py:Flow\n{inputs}', encoding="utf-8"
    )
    for role in roles:
        (mdir / "agents" / f"{role}.md").write_text(
            f"---\nname: {role}\ndescription: {role} role\ntools: [read, write]\n---\nDo the {role} work.\n",
            encoding="utf-8",
        )
    run = f"run:\n  max_parallel: {max_parallel}\n" if max_parallel is not None else ""
    (root / "grove.yml").write_text(f"method: methods/{method}\n{run}inputs: {{}}\n", encoding="utf-8")
    return root


def _engine(proj: Path) -> RuntimeEngine:
    return RuntimeEngine(proj, exporter=_StubExporter())


@pytest.fixture(autouse=True)
def _own_grove_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The user-level receipt lives in ``GROVE_HOME``: with a private home per test it needs one too."""
    grove_home = tmp_path / "grove_home"
    monkeypatch.setenv("GROVE_HOME", str(grove_home))
    return grove_home


def _claim_all(engine: RuntimeEngine, run_id: str) -> list[dict[str, Any]]:
    return [item for _ in range(2) for item in engine.next_step(run_id)["dispatch"]]


def _bind(proj: Path, dispatch: dict[str, Any], agent_id: str) -> tuple[int, str, str]:
    order_abs = str((proj / dispatch["order_path"]).resolve())
    return execute_hook_event(
        project_dir=proj,
        host="claude",
        event="PreToolUse",
        stdin_text=json.dumps({"agent_id": agent_id, "tool_name": "Read", "tool_input": {"file_path": order_abs}}),
    )


def _install(
    proj: Path, capsys: pytest.CaptureFixture[str], *extra: str, host: str = "claude"
) -> tuple[int, dict[str, Any]]:
    rc = cli.main(["install", "--project-dir", str(proj), "--host", host, "--json", *extra])
    return rc, json.loads(capsys.readouterr().out)


def _tool_json(result: Any) -> Any:
    return json.loads(result.content[0].text)


def _user_settings() -> dict[str, Any]:
    return json.loads((Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8"))


def _seed_home(tmp_path: Path) -> Path:
    """A home directory with Claude Code's two files already in use."""
    home = Path.home()
    assert str(home).startswith(str(tmp_path))  # the suite never touches the real home
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text('{"theme": "solarized"}', encoding="utf-8")
    (home / ".claude.json").write_text('{"numStartups": 7}', encoding="utf-8")
    return home


# ---------------------------------------------------------------------------
# grove install: scopes
# ---------------------------------------------------------------------------


def test_cli_install_defaults_to_user_scope_and_names_no_project(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    home = _seed_home(tmp_path)

    rc, receipt = _install(proj, capsys)
    assert rc == 0
    assert (receipt["scope"], receipt["host"], receipt["method_names"]) == ("user", "claude", [])
    assert receipt["project_dir"] == str(home)

    assert (home / ".claude" / "skills" / "grove" / "SKILL.md").is_file()
    assert (home / ".claude" / "agents" / "grove-waiter.md").is_file()
    settings = _user_settings()
    assert settings["theme"] == "solarized"
    assert settings["permissions"]["allow"] == [
        "mcp__grove__*",
        "Skill(grove)",
        "Agent(grove-*)",
        "Bash(* -m grove wait *)",
        "Bash(grove wait *)",
    ]
    assert list(settings["hooks"]) == ["PreToolUse", "Stop", "SubagentStop"]
    entry = settings["hooks"]["PreToolUse"][0]
    assert entry["matcher"] == ""
    command = entry["hooks"][0]["command"]
    assert command == ClaudeHostAdapter().hook_command()
    assert command.startswith('[ -e "${CLAUDE_PROJECT_DIR}/.grove/guard.on" ] || exit 0; ')
    assert command.endswith(" -m grove hook claude PreToolUse")
    assert str(proj) not in command  # one entry serves every project
    for ev_name in ("Stop", "SubagentStop"):
        ev_entry = settings["hooks"][ev_name][0]
        assert ev_entry["matcher"] == ""
        ev_cmd = ev_entry["hooks"][0]["command"]
        assert ev_cmd == ClaudeHostAdapter().hook_command(ev_name)
        assert ev_cmd.startswith('[ -e "${CLAUDE_PROJECT_DIR}/.grove/guard.on" ] || exit 0; ')
        assert ev_cmd.endswith(f" -m grove hook claude {ev_name}")

    server = json.loads((home / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]["grove"]
    assert server["args"] == ["-m", "grove", "mcp"]
    assert json.loads((resolve_grove_home() / "install.json").read_text(encoding="utf-8"))["scope"] == "user"
    assert sorted(p.name for p in proj.iterdir()) == []  # nothing was written into the project


def test_user_scope_install_is_idempotent_and_keeps_the_first_backup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    home = _seed_home(tmp_path)

    assert _install(proj, capsys)[0] == 0
    (home / ".claude" / "settings.json").write_text('{"theme": "dark", "permissions": {"deny": []}}', encoding="utf-8")
    (home / ".claude.json").write_text('{"numStartups": 8}', encoding="utf-8")

    assert _install(proj, capsys)[0] == 0
    settings = _user_settings()
    assert settings["theme"] == "dark" and settings["permissions"]["deny"] == []
    assert settings["permissions"]["allow"].count("mcp__grove__*") == 1
    assert len(settings["hooks"]["PreToolUse"]) == 1
    assert len(settings["hooks"]["Stop"]) == 1
    assert len(settings["hooks"]["SubagentStop"]) == 1
    # Each backup still shows the state before Grove first touched the file, not a later one.
    assert json.loads((home / ".claude" / "settings.json.bak").read_text(encoding="utf-8")) == {"theme": "solarized"}
    assert json.loads((home / ".claude.json.bak").read_text(encoding="utf-8")) == {"numStartups": 7}
    assert json.loads((home / ".claude.json").read_text(encoding="utf-8"))["numStartups"] == 8


def test_user_scope_refuses_to_replace_an_unreadable_claude_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    home = Path.home()
    (home / ".claude").mkdir(parents=True)
    truncated = '{"numStartups": 7, "mcpServers": '
    (home / ".claude.json").write_text(truncated, encoding="utf-8")

    rc, payload = _install(proj, capsys)
    assert rc == 1
    assert "not readable JSON" in payload["error"]
    assert (home / ".claude.json").read_text(encoding="utf-8") == truncated
    assert sorted(p.name for p in home.iterdir()) == [".claude", ".claude.json"]


def test_user_scope_retires_the_project_level_hooks_of_the_project_it_runs_in(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    proj = _make_project(tmp_path / "proj")
    old_settings = {
        "hooks": {
            "SessionStart": [
                {"matcher": "", "hooks": [{"type": "command", "command": "py -m grove hook claude SessionStart"}]}
            ],
            "Stop": [{"matcher": "", "hooks": [{"type": "command", "command": "echo user_stop"}]}],
            "PreToolUse": [
                {
                    "matcher": ".*",
                    "hooks": [
                        {"type": "command", "command": "echo user_guard"},
                        {"type": "command", "command": "py -m grove hook claude PreToolUse --project-dir /old"},
                    ],
                }
            ],
        }
    }
    (proj / ".claude").mkdir()
    (proj / ".claude" / "settings.json").write_text(json.dumps(old_settings), encoding="utf-8")

    assert _install(proj, capsys)[0] == 0

    project_settings = json.loads((proj / ".claude" / "settings.json").read_text(encoding="utf-8"))
    # Grove's entries go, whichever event they sat in; the user's own hooks in the same events stay.
    assert "SessionStart" not in project_settings["hooks"]
    assert project_settings["hooks"]["Stop"] == [
        {"matcher": "", "hooks": [{"type": "command", "command": "echo user_stop"}]}
    ]
    assert project_settings["hooks"]["PreToolUse"] == [
        {"matcher": ".*", "hooks": [{"type": "command", "command": "echo user_guard"}]}
    ]
    assert json.loads((proj / ".claude" / "settings.json.bak").read_text(encoding="utf-8")) == old_settings
    # From now on the user-level hook is what guards this project.
    assert len(_user_settings()["hooks"]["PreToolUse"]) == 1


@pytest.mark.parametrize("host", ["codex", "opencode", "cac"])
def test_hosts_without_a_user_level_installation_stay_project_scoped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], host: str
) -> None:
    proj = _make_project(tmp_path / "proj")

    rc, payload = _install(proj, capsys, "--scope", "user", host=host)
    assert rc == 1 and "no user-level installation" in payload["error"]

    rc, receipt = _install(proj, capsys, host=host)
    assert rc == 0
    assert receipt["scope"] == "project"
    assert "installed for this project" in receipt["notice"]


def test_the_method_option_belongs_to_the_project_scope(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    proj = _make_project(tmp_path / "proj")
    rc, payload = _install(proj, capsys, "--method", "alpha")
    assert rc == 1 and "--method applies to --scope project" in payload["error"]
    assert not (Path.home() / ".claude").exists()


def test_project_scope_installs_the_roles_of_one_method_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    proj = _make_project(tmp_path / "proj")
    agents_dir = proj / ".claude" / "agents"
    assert _install(proj, capsys, "--scope", "project")[0] == 0
    assert sorted(p.name for p in agents_dir.iterdir()) == ["grove-alpha-worker.md", "grove-waiter.md"]
    assert json.loads((proj / ".grove" / "install.json").read_text(encoding="utf-8"))["method_names"] == ["alpha"]

    # A project that names no method gets no role files: the other built-in methods are not poured into it.
    (proj / "grove.yml").unlink()
    assert _install(proj, capsys, "--scope", "project")[0] == 0
    assert sorted(p.name for p in agents_dir.iterdir()) == ["grove-alpha-worker.md", "grove-waiter.md"]
    assert json.loads((proj / ".grove" / "install.json").read_text(encoding="utf-8"))["method_names"] == []


# ---------------------------------------------------------------------------
# grove_start: role files of the project
# ---------------------------------------------------------------------------


def test_grove_start_compiles_the_roles_and_reports_them(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "proj", max_parallel=None)
    role_file = proj / ".claude" / "agents" / "grove-alpha-worker.md"
    engine = _engine(proj)

    first = engine.start_or_resume()
    assert first["agents"] == ["grove-alpha-worker"]
    assert first["agents_refreshed"] is True
    compiled = role_file.read_text(encoding="utf-8")
    assert compiled.startswith("---\nname: grove-alpha-worker\n")
    assert compiled.endswith("---\nDo the worker work.\n")
    assert len(first["notes"]) == 1 and "max_parallel is 1" in first["notes"][0]
    stamp = role_file.stat().st_mtime_ns
    engine.control_run(first["run_id"])

    second = engine.start_or_resume()
    assert second["agents_refreshed"] is False
    assert role_file.stat().st_mtime_ns == stamp  # unchanged content is not rewritten
    assert second["notes"] == ["max_parallel is 1 (the default): agent tasks are dispatched one at a time. "
                               "Set run.max_parallel in grove.yml to dispatch more of them in parallel."]
    engine.control_run(second["run_id"])

    (proj / "grove.yml").write_text("method: methods/alpha\nrun:\n  max_parallel: 2\ninputs: {}\n", encoding="utf-8")
    assert "notes" not in _engine(proj).start_or_resume()  # set explicitly: nothing to hint at


def test_switching_methods_removes_the_previous_roles_and_keeps_user_agents(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    proj = _make_project(root, method="alpha", roles=("worker", "scout"))
    beta = root / "methods" / "beta"
    (beta / "agents").mkdir(parents=True)
    (beta / "flow.py").write_text(_FLOW, encoding="utf-8")
    (beta / "method.yml").write_text('name: beta\nspec: "3.1"\ndescription: b\nentry: flow.py:Flow\n', encoding="utf-8")
    (beta / "agents" / "builder.md").write_text(
        "---\nname: builder\ndescription: b\ntools: [read]\n---\nBuild.\n", encoding="utf-8"
    )
    agents_dir = proj / ".claude" / "agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "my-own-agent.md").write_text("---\nname: my-own-agent\n---\nmine\n", encoding="utf-8")
    engine = _engine(proj)

    assert engine.start_or_resume()["agents"] == ["grove-alpha-scout", "grove-alpha-worker"]
    assert sorted(p.name for p in agents_dir.iterdir()) == [
        "grove-alpha-scout.md",
        "grove-alpha-worker.md",
        "my-own-agent.md",
    ]
    engine.control_run(engine.get_status()["run_id"])

    (proj / "grove.yml").write_text("method: methods/beta\nrun:\n  max_parallel: 4\ninputs: {}\n", encoding="utf-8")
    switched = engine.start_or_resume()
    assert switched["agents"] == ["grove-beta-builder"] and switched["agents_refreshed"] is True
    assert sorted(p.name for p in agents_dir.iterdir()) == ["grove-beta-builder.md", "my-own-agent.md"]
    assert json.loads((proj / ".grove" / "agents.json").read_text(encoding="utf-8"))["method"] == "beta"
    assert not (proj / ".git").exists()  # none of this needs the project to be a repository
    engine.control_run(switched["run_id"])


def test_resume_refreshes_role_files_edited_in_the_meantime(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "proj")
    engine = _engine(proj)
    run_id = engine.start_or_resume()["run_id"]

    (proj / "methods" / "alpha" / "agents" / "worker.md").write_text(
        "---\nname: worker\ndescription: worker role v2\ntools: [read]\n---\nDo the work, v2.\n", encoding="utf-8"
    )
    assert engine.start_or_resume(run_id)["agents_refreshed"] is True
    role_file = (proj / ".claude" / "agents" / "grove-alpha-worker.md").read_text(encoding="utf-8")
    assert "description: worker role v2" in role_file and role_file.endswith("---\nDo the work, v2.\n")
    engine.control_run(run_id)


def test_a_broken_role_file_stops_the_start_before_any_run_exists(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "proj")
    (proj / "methods" / "alpha" / "agents" / "worker.md").write_text(
        "---\nname: [unclosed\n---\nbody\n", encoding="utf-8"
    )

    with pytest.raises(ValueError, match="Cannot compile the role files of method 'alpha'"):
        _engine(proj).start_or_resume()
    assert not (proj / ".grove" / "runs").exists()
    assert not (proj / ".grove" / GUARD_SENTINEL_NAME).exists()


# ---------------------------------------------------------------------------
# Host hook: sentinel, one binding per agent, cleanup
# ---------------------------------------------------------------------------


def test_hook_does_nothing_while_the_project_has_no_unfinished_run(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "proj")
    payload = json.dumps({"agent_id": "sub-1", "tool_name": "Write", "tool_input": {"file_path": str(proj / "x.py")}})

    assert guard_is_on(proj) is False
    assert execute_hook_event(project_dir=proj, host="claude", event="PreToolUse", stdin_text=payload) == (0, "", "")
    assert not (proj / ".grove").exists()
    # SessionStart and Stop entries left behind by earlier installs are accepted and ignored.
    assert execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=payload) == (0, "", "")

    engine = _engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    assert guard_is_on(proj) is True
    (proj / ".grove" / GUARD_SENTINEL_NAME).unlink()
    assert execute_hook_event(project_dir=proj, host="claude", event="PreToolUse", stdin_text=payload) == (0, "", "")
    engine.advance(run_id)  # the next advance heals a marker removed by hand
    assert guard_is_on(proj) is True
    engine.control_run(run_id)
    assert guard_is_on(proj) is False


def test_concurrent_agents_keep_separate_bindings_and_the_legacy_file_is_still_read(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "proj")
    engine = _engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    claimed = _claim_all(engine, run_id)
    assert len(claimed) == 4

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda pair: _bind(proj, pair[1], f"agent-{pair[0]}"), enumerate(claimed)))
    assert results == [(0, "", "")] * 4

    bindings_dir = proj / ".grove" / "bindings"
    assert sorted(p.name for p in bindings_dir.iterdir()) == sorted(
        hook_binding_path(proj, f"agent-{i}").name for i in range(4)
    )
    for i, dispatch in enumerate(claimed):
        bound = load_hook_binding(proj, f"agent-{i}")
        assert (bound["run_id"], bound["task_id"]) == (run_id, dispatch["task_id"])
    assert not (proj / ".grove" / "hook_bindings.json").exists()  # nothing is written to the old single file

    (proj / ".grove" / "hook_bindings.json").write_text(
        json.dumps({"legacy-agent": {"run_id": "r-old", "task_id": "t-old"}}), encoding="utf-8"
    )
    assert load_hook_binding(proj, "legacy-agent")["task_id"] == "t-old"
    assert load_hook_binding(proj, "nobody") is None
    engine.control_run(run_id)


def test_bindings_are_dropped_once_the_subagent_is_over(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "proj")
    engine = _engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    first, second, *_ = _claim_all(engine, run_id)
    assert _bind(proj, first, "agent-a")[0] == 0
    assert _bind(proj, second, "agent-b")[0] == 0

    engine.complete_task(run_id, first["task_id"], 1)
    assert load_hook_binding(proj, "agent-a") is None
    assert load_hook_binding(proj, "agent-b") is not None

    assert clear_hook_bindings(proj, run_id=run_id) >= 1
    assert not list((proj / ".grove" / "bindings").iterdir())
    engine.control_run(run_id)


def test_a_bound_subagent_cannot_edit_the_grove_control_files(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "proj")
    engine = _engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    assert _bind(proj, _claim_all(engine, run_id)[0], "rogue")[0] == 0

    for target in (
        proj / ".grove" / "bindings" / "x.json",
        proj / ".grove" / GUARD_SENTINEL_NAME,
        proj / ".grove" / "agents.json",
    ):
        payload = json.dumps(
            {"agent_id": "rogue", "tool_name": "Write", "tool_input": {"file_path": str(target), "content": "{}"}}
        )
        rc, out, _err = execute_hook_event(project_dir=proj, host="claude", event="PreToolUse", stdin_text=payload)
        assert rc == 2, target
        assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert guard_is_on(proj) is True
    engine.control_run(run_id)


# ---------------------------------------------------------------------------
# grove_start refusals, project resolution, doctor, templates
# ---------------------------------------------------------------------------


def test_prepare_without_config_compiles_roles_without_executing_flow(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    proj = _make_project(tmp_path / "proj", ask=True)
    config = proj / "grove.yml"
    config.unlink()
    (proj / "methods/alpha/flow.py").write_text("raise RuntimeError('must not run')", encoding="utf-8")
    assert cli.main(["prepare", "alpha", "--project-dir", str(proj), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["existing_config"] is None and result["confirmation_required"] is True
    assert result["inputs_schema"]["goal"]["ask"] == "What is the goal?"
    assert result["agents"] == ["grove-alpha-worker"] and result["agents_refreshed"] is True
    assert "Do the worker work." in (proj / ".claude/agents/grove-alpha-worker.md").read_text(encoding="utf-8")
    assert not config.exists() and not (proj / ".grove/runs").exists() and not guard_is_on(proj)


def test_confirmation_required_for_each_new_run_but_not_resume(tmp_path: Path) -> None:
    from grove.mcp import create_mcp_server

    proj = _make_project(tmp_path / "proj", ask=True)
    config = proj / "grove.yml"
    original = b"method: alpha\ninputs: {goal: approved}\n"
    config.write_bytes(original)
    engine = _engine(proj)
    server = create_mcp_server(proj, engine=engine)

    async def call(name: str, **args: Any) -> dict[str, Any]:
        return _tool_json(await server.call_tool(name, args))

    async def exercise() -> None:
        for args in ({}, {"confirmed": False}, {"run_id": " "}):
            assert (await call("grove_start", **args))["error"] == "confirmation_required"
        for changed in (True, False):
            draft = await call("grove_prepare", method="alpha")
            assert draft["confirmation_required"] is True and draft["agents_refreshed"] is changed
            assert draft["existing_config"]["inputs"] == {"goal": "approved"}
        assert config.read_bytes() == original and not (proj / ".grove/runs").exists()
        run_id = (await call("grove_start", confirmed=True))["run_id"]
        busy = await call("grove_prepare", method="greedy")
        assert busy["error"] == "active_run_exists" and busy["run_id"] == run_id
        assert (proj / ".claude/agents/grove-alpha-worker.md").is_file()
        assert (await call("grove_start", run_id=run_id))["run_id"] == run_id
        engine.control_run(run_id)
        assert (await call("grove_start"))["error"] == "confirmation_required"

    asyncio.run(exercise())


def test_grove_start_refusals_are_structured_data(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from grove.mcp import create_mcp_server

    proj = _make_project(tmp_path / "proj", ask=True)
    engine = _engine(proj)
    server = create_mcp_server(proj, engine=engine)

    async def _exercise() -> tuple[dict[str, Any], dict[str, Any], str]:
        missing = _tool_json(await server.call_tool("grove_start", {"confirmed": True}))
        (proj / "grove.yml").write_text(
            "method: methods/alpha\nrun:\n  max_parallel: 4\ninputs:\n  goal: ship it\n", encoding="utf-8"
        )
        run_id = _tool_json(await server.call_tool("grove_start", {"confirmed": True}))["run_id"]
        return missing, _tool_json(await server.call_tool("grove_start", {"confirmed": True})), run_id

    missing, active, run_id = asyncio.run(_exercise())
    assert missing["ok"] is False and missing["error"] == "missing_inputs"
    assert missing["missing_inputs"] == {"goal": "What is the goal?"}
    assert active["ok"] is False and active["error"] == "active_run_exists"
    assert (active["run_id"], active["status"]) == (run_id, "running")
    engine.control_run(run_id)

    # Anything else is still reported as a tool error, as before.
    with pytest.raises(ToolError):
        asyncio.run(server.call_tool("grove_status", {"run_id": "r-no-such-run"}))

    assert cli.main(["start", "--project-dir", str(tmp_path / "nope"), "--json"]) == 1
    assert json.loads(capsys.readouterr().out) == {
        "ok": False,
        "command": "start",
        "error": f"Project configuration file not found: {tmp_path / 'nope' / 'grove.yml'}",
    }


def test_cli_start_reports_the_same_structured_refusals(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    proj = _make_project(tmp_path / "proj", ask=True)

    assert cli.main(["start", "--project-dir", str(proj), "--json"]) == 1
    refused = json.loads(capsys.readouterr().out)
    assert refused["ok"] is False and refused["command"] == "start"
    assert refused["error"] == "missing_inputs"
    assert refused["missing_inputs"] == {"goal": "What is the goal?"}

    assert cli.main(["start", "--project-dir", str(proj)]) == 1
    assert "goal: What is the goal?" in capsys.readouterr().err


def test_mcp_server_takes_its_project_from_the_host_variable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from grove.mcp import create_mcp_server

    proj = _make_project(tmp_path / "zqx_project")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    server = create_mcp_server(None, engine=_engine(proj))

    # The error names the run directory of the session's project, so that is the project it serves.
    with pytest.raises(ToolError, match="zqx_project"):
        asyncio.run(server.call_tool("grove_status", {"run_id": "r-no-such-run"}))


def test_doctor_covers_the_user_installation_and_the_project_roles(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from grove.doctor import run_doctor

    proj = _make_project(tmp_path / "proj")
    checks = {c["name"]: c for c in run_doctor(proj)["checks"]}
    assert checks["host"]["status"] == "warn" and "not yet installed" in checks["host"]["detail"]

    assert _install(proj, capsys)[0] == 0
    checks = {c["name"]: c for c in run_doctor(proj)["checks"]}
    assert checks["host"]["status"] == "ok" and "user level" in checks["host"]["detail"]
    assert checks["mcp"]["status"] == "ok" and "user-level entry" in checks["mcp"]["detail"]
    assert checks["role_files"]["status"] == "warn" and "grove-alpha-worker.md" in checks["role_files"]["detail"]

    engine = _engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    checks = {c["name"]: c for c in run_doctor(proj)["checks"]}
    assert checks["role_files"]["status"] == "ok"
    engine.control_run(run_id)

    (Path.home() / ".claude" / "skills" / "grove" / "SKILL.md").unlink()
    report = run_doctor(proj)
    checks = {c["name"]: c for c in report["checks"]}
    assert checks["host"]["status"] == "error" and "SKILL.md" in checks["host"]["detail"]
    assert report["ok"] is False


def test_skill_template_carries_the_agent_checkpoint() -> None:
    skill = load_skill_template(bg_param="run_in_background")
    assert "{{BG_PARAM}}" not in skill and "run_in_background: true" in skill
    for required in (
        "GROVE_AGENT_OK",
        "agents_refreshed",
        "missing_inputs",
        "active_run_exists",
        "grove_status()",
        "Even with a complete existing",
        "confirmation_required",
        "On cancellation stop without saving",
        "show the revised proposal and ask again",
    ):
        assert required in skill, required
    assert "sleep 3" not in skill and "继续" in skill
    assert skill.index("grove_prepare(") < skill.index("End the turn") < skill.index("before saving")
    assert skill.index("before saving") < skill.index("grove_start(confirmed=true)")


def test_waiter_template_unchanged() -> None:
    waiter = ClaudeHostAdapter().compile_waiter_markdown(load_waiter_template())
    assert waiter.startswith("---\nname: grove-waiter\n")
    assert "grove_wait" in waiter and "terminal" in waiter
