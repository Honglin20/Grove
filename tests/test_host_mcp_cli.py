"""Red-Green-Refactor TDD suite for Grove host adapters, doctor, MCP 2.x server, and CLI handlers.

Covers:
- grove.host ({base, claude, cac, codex, opencode} + templates/{SKILL.md, grove-waiter.md}):
  non-destructive .bak merge installation, idempotency, .grove/install.json, .git/info/exclude,
  100% verbatim Markdown body preservation with per-host YAML frontmatter compilation,
  Claude/CAC settings permissions & SessionStart/Stop/PreToolUse hooks, OpenCode mode:subagent,
  Codex config.toml & executable .grove/bin/grove CLI shim.
- grove hook <host> <event>: order.md Read -> agent_id binding + PreToolUse GuardProtocol enforcement.
- grove.doctor: Python/SQLite/Git/host/MCP diagnostics + orphan job & orphan worktree detection.
- grove.mcp: MCPServer("grove") from mcp.server.mcpserver (canonical tools, anti-drop descriptions,
  ToolError propagation).
- grove.cli: bound subcommand handlers (install, prepare, start, next, done, wait, watch, note, status,
  control, apply, doctor, hook).
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from grove import cli
from grove.spec import MCP_TOOL_NAMES, HostName


@pytest.fixture(autouse=True)
def _hermetic_grove_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Guarantee every test uses an isolated temporary GROVE_HOME (never ~/.grove) and reaps any web daemon."""
    import signal

    isolated = tmp_path / "grove_home"
    monkeypatch.setenv("GROVE_HOME", str(isolated))
    yield isolated

    web_meta = isolated / "web.json"
    if web_meta.is_file():
        try:
            pid = int(json.loads(web_meta.read_text(encoding="utf-8")).get("pid") or 0)
            if pid > 0:
                os.kill(pid, signal.SIGTERM)
        except Exception:
            pass


def _init_git_project_with_method(root: Path, method_name: str = "demo_method") -> tuple[Path, str]:
    """Create an isolated temporary Git repository with a valid domain-neutral test method."""
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=root, check=True)

    (root / "src_mod.py").write_text("ANSWER = 10\n", encoding="utf-8")
    (root / "secret_judge.py").write_text("HIDDEN_KEY = 999\n", encoding="utf-8")

    mdir = root / "methods" / method_name
    (mdir / "agents").mkdir(parents=True, exist_ok=True)
    (mdir / "method.yml").write_text(
        f"name: {method_name}\n"
        'spec: "3.1"\n'
        "description: Demo synthetic flow for CLI and MCP testing\n"
        "notes: accept\n"
        "entry: flow.py:DemoFlow\n"
        "inputs:\n"
        "  objective:\n"
        "    type: string\n"
        "    default: improve throughput\n",
        encoding="utf-8",
    )
    (mdir / "flow.py").write_text(
        "from grove.api import Finish, Method, Note, Started, Task, TaskDone\n"
        "class DemoFlow(Method):\n"
        "    def on_event(self, ctx, event):\n"
        "        if isinstance(event, Started):\n"
        "            return [Task(kind='agent', name='draft', role='author', brief='Write draft.json', "
        "deliverables=['draft.json'])]\n"
        "        if isinstance(event, Note):\n"
        "            ctx.state.setdefault('notes', []).append(event.text)\n"
        "            return []\n"
        "        if isinstance(event, TaskDone):\n"
        "            data = event.json('draft.json') or {}\n"
        "            return [Finish('completed', summary=f\"val={data.get('v')}\")]\n"
        "        return []\n",
        encoding="utf-8",
    )

    verbatim_body = (
        "## Exact Verbatim Role Instructions\n\n"
        "1. Read `order.md` carefully without skipping lines.\n"
        "2. Keep code clean: `x = {'a': 1, 'b': [2, 3]}` and preserve formatting!\n"
        "3. Call `grove_done` right before finishing.\n"
    )
    (mdir / "agents" / "author.md").write_text(
        "---\n"
        "name: author\n"
        "description: Drafts structured candidate artifacts\n"
        "tools: [read, write, edit, bash, glob, grep]\n"
        "---\n" + verbatim_body,
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "src_mod.py", "secret_judge.py", "methods"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True)

    (root / "grove.yml").write_text(
        f"method: {method_name}\n"
        "run:\n"
        "  max_parallel: 2\n"
        "  workspace:\n"
        "    protected_paths: ['secret_judge.py']\n"
        "    hidden_paths: ['secret_judge.py']\n"
        "inputs:\n"
        "  objective: test run\n",
        encoding="utf-8",
    )
    return root, verbatim_body


# ---------------------------------------------------------------------------
# 1. Cross-Host Adapter Compilation, Non-Destructive Merge & Verbatim Body Tests
# ---------------------------------------------------------------------------


class TestHostAdapters:
    @pytest.mark.parametrize("host_key,cfg_dir", [("claude", ".claude"), ("cac", ".cac")])
    def test_claude_and_cac_nondestructive_merge_hooks_permissions_and_verbatim_body(
        self, tmp_path: Path, host_key: str, cfg_dir: str
    ) -> None:
        from grove.host import install_host

        proj, verbatim_body = _init_git_project_with_method(tmp_path / f"proj_{host_key}")

        # Seed pre-existing user settings.json and .mcp.json to verify .bak backup & non-destructive merge!
        host_dir = proj / cfg_dir
        host_dir.mkdir(parents=True, exist_ok=True)
        existing_settings = {
            "theme": "solarized",
            "enabledMcpjsonServers": ["custom_user_mcp"],
            "permissions": {"allow": ["Bash(git status)"], "deny": ["Bash(rm -rf /)"]},
            "hooks": {
                "SessionStart": [{"matcher": "", "hooks": [{"type": "command", "command": "echo user_hook"}]}]
            },
        }
        (host_dir / "settings.json").write_text(json.dumps(existing_settings), encoding="utf-8")
        (proj / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"existing_srv": {"command": "node", "args": ["srv.js"]}}}),
            encoding="utf-8",
        )

        receipt1 = install_host(proj, host=HostName(host_key), method_ref="demo_method")
        assert receipt1.host == HostName(host_key)
        assert f"{cfg_dir}/settings.json.bak" in receipt1.backup_files
        assert ".mcp.json.bak" in receipt1.backup_files
        assert (host_dir / "settings.json.bak").exists()
        assert (proj / ".mcp.json.bak").exists()
        assert (proj / ".grove" / "install.json").exists()

        # Verify .gitignore untouched, and that `git status` hides only what Grove owns: the two files it
        # merges into are the project's own configuration and stay visible so a team can commit them.
        assert not (proj / ".gitignore").exists()
        untracked = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=proj, capture_output=True, text=True, check=True,
        ).stdout.split()
        assert untracked == ["??", f"{cfg_dir}/settings.json", "??", ".mcp.json"]
        excluded = subprocess.run(
            ["git", "status", "--porcelain", "--ignored", "--untracked-files=all"],
            cwd=proj, capture_output=True, text=True, check=True,
        ).stdout.split()
        for grove_owned in (
            f"{cfg_dir}/skills/grove/SKILL.md",
            f"{cfg_dir}/agents/grove-waiter.md",
            f"{cfg_dir}/agents/grove-demo_method-author.md",
            ".grove/bin/grove",
        ):
            assert grove_owned in excluded

        # Verify merged settings.json
        merged = json.loads((host_dir / "settings.json").read_text(encoding="utf-8"))
        assert merged["theme"] == "solarized"
        assert "custom_user_mcp" in merged["enabledMcpjsonServers"]
        assert "grove" in merged["enabledMcpjsonServers"]
        assert "enableAllProjectMcpServers" not in merged  # approving every project's servers is not Grove's call
        allow = merged["permissions"]["allow"]
        assert "Bash(git status)" in allow
        assert "mcp__grove__*" in allow
        assert "Skill(grove)" in allow
        assert "Agent(grove-*)" in allow
        assert merged["permissions"]["deny"] == ["Bash(rm -rf /)"]

        # PreToolUse, Stop, and SubagentStop are installed; each exits before Python when no run is active.
        assert "grove hook" not in json.dumps(merged["hooks"]["SessionStart"])
        assert "echo user_hook" in json.dumps(merged["hooks"]["SessionStart"])  # the user's own hook stays
        assert set(merged["hooks"]) == {"SessionStart", "PreToolUse", "Stop", "SubagentStop"}
        pretool_entries = merged["hooks"]["PreToolUse"]
        assert len(pretool_entries) == 1
        assert pretool_entries[0]["matcher"] == "^(Read|Glob|Grep|Write|Edit|MultiEdit|NotebookEdit|Bash)$"
        command = pretool_entries[0]["hooks"][0]["command"]
        assert command.startswith('[ -e "${CLAUDE_PROJECT_DIR}/.grove/guard.on" ] || exit 0; ')
        assert command.endswith(f" -m grove hook {host_key} PreToolUse")
        assert str(proj) not in command
        for ev_name in ("Stop", "SubagentStop"):
            ev_entries = merged["hooks"][ev_name]
            assert len(ev_entries) == 1
            assert ev_entries[0]["matcher"] == ""
            ev_cmd = ev_entries[0]["hooks"][0]["command"]
            assert ev_cmd.startswith('[ -e "${CLAUDE_PROJECT_DIR}/.grove/guard.on" ] || exit 0; ')
            assert ev_cmd.endswith(f" -m grove hook {host_key} {ev_name}")
            assert str(proj) not in ev_cmd

        # Idempotency: installing a second time must NOT duplicate hooks or permissions!
        install_host(proj, host=HostName(host_key), method_ref="demo_method")
        merged_again = json.loads((host_dir / "settings.json").read_text(encoding="utf-8"))
        assert merged_again["permissions"]["allow"].count("mcp__grove__*") == 1
        assert merged_again["enabledMcpjsonServers"].count("grove") == 1
        assert len(merged_again["hooks"]["PreToolUse"]) == len(merged["hooks"]["PreToolUse"])
        assert len(merged_again["hooks"]["Stop"]) == len(merged["hooks"]["Stop"])
        assert len(merged_again["hooks"]["SubagentStop"]) == len(merged["hooks"]["SubagentStop"])

        # The .bak keeps the state from before Grove first touched the file, even across reinstalls.
        assert json.loads((host_dir / "settings.json.bak").read_text(encoding="utf-8")) == existing_settings
        assert json.loads((proj / ".mcp.json.bak").read_text(encoding="utf-8")) == {
            "mcpServers": {"existing_srv": {"command": "node", "args": ["srv.js"]}}
        }

        # Verify .mcp.json preserved existing_srv and added grove
        mcp_cfg = json.loads((proj / ".mcp.json").read_text(encoding="utf-8"))
        assert "existing_srv" in mcp_cfg["mcpServers"]
        assert "grove" in mcp_cfg["mcpServers"]

        # Verify compiled agent frontmatter & 100% verbatim Markdown body!
        compiled_agent = (host_dir / "agents" / "grove-demo_method-author.md").read_text(encoding="utf-8")
        assert compiled_agent.startswith("---\n")
        _, fm_block, body_after = compiled_agent.split("---\n", 2)
        assert "name: grove-demo_method-author" in fm_block
        assert "mcp__grove__grove_done" in fm_block
        assert "mcp__grove__grove_watch" in fm_block
        assert body_after == verbatim_body

        # Verify SKILL.md and grove-waiter.md exist and contain Spec 3.1 loop invariants
        skill_md = (host_dir / "skills" / "grove" / "SKILL.md").read_text(encoding="utf-8")
        assert "grove_next" in skill_md
        assert "run_in_background" in skill_md
        assert "grove_note" in skill_md
        waiter_md = (host_dir / "agents" / "grove-waiter.md").read_text(encoding="utf-8")
        assert "grove_wait" in waiter_md
        assert "terminal" in waiter_md

    def test_opencode_and_codex_adapters_and_cli_shim(self, tmp_path: Path) -> None:
        from grove.host import install_host

        # 1. OpenCode
        proj_oc, verbatim_body = _init_git_project_with_method(tmp_path / "proj_opencode")
        (proj_oc / "opencode.json").write_text('{"custom_setting": true}', encoding="utf-8")
        rec_oc = install_host(proj_oc, host=HostName.OPENCODE, method_ref="demo_method")
        assert "opencode.json.bak" in rec_oc.backup_files
        oc_cfg = json.loads((proj_oc / "opencode.json").read_text(encoding="utf-8"))
        assert oc_cfg["custom_setting"] is True
        assert "grove" in json.dumps(oc_cfg)

        oc_agent = (proj_oc / ".opencode" / "agents" / "grove-demo_method-author.md").read_text(encoding="utf-8")
        _, oc_fm, oc_body = oc_agent.split("---\n", 2)
        assert "mode: subagent" in oc_fm
        assert "grove_grove_done" in oc_fm
        assert "grove_grove_watch" in oc_fm
        assert oc_body == verbatim_body

        # 2. Codex CLI
        proj_cx, _verbatim_cx = _init_git_project_with_method(tmp_path / "proj_codex")
        (proj_cx / ".codex").mkdir(parents=True, exist_ok=True)
        (proj_cx / ".codex" / "config.toml").write_text('model = "codex-1"\n', encoding="utf-8")
        rec_cx = install_host(proj_cx, host=HostName.CODEX, method_ref="demo_method")
        assert ".codex/config.toml.bak" in rec_cx.backup_files
        toml_text = (proj_cx / ".codex" / "config.toml").read_text(encoding="utf-8")
        assert 'model = "codex-1"' in toml_text
        assert "[mcp_servers.grove]" in toml_text

        shim = proj_cx / ".grove" / "bin" / "grove"
        assert shim.exists()
        # The shim is a POSIX sh script; on Windows it runs through Git Bash, like the host hooks do.
        shim_proc = subprocess.run(
            ["bash", str(shim), "--version"] if os.name == "nt" else [str(shim), "--version"],
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
        )
        assert shim_proc.returncode == 0, shim_proc.stderr
        assert "0.3.1" in shim_proc.stdout


# ---------------------------------------------------------------------------
# 2. PreToolUse Hook Binding (order.md Read -> agent_id) & Guard Enforcement
# ---------------------------------------------------------------------------


class TestPreToolUseHookEnforcement:
    def test_hook_binds_agent_on_reading_order_and_blocks_protected_or_hidden_access(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        proj, _ = _init_git_project_with_method(tmp_path / "proj_hook")

        # Start run and claim dispatch via CLI
        assert cli.main(["install", "--project-dir", str(proj), "--host", "claude"]) == 0
        capsys.readouterr()
        assert cli.main(["start", "--project-dir", str(proj), "--json"]) == 0
        start_out = json.loads(capsys.readouterr().out)
        run_id = start_out["run_id"]

        assert cli.main(["next", "--project-dir", str(proj), "--run-id", run_id, "--json"]) == 0
        next_out = json.loads(capsys.readouterr().out)
        disp = next_out["dispatch"][0]
        order_abs = str((proj / disp["order_path"]).resolve())
        task_dir = proj / ".grove" / "runs" / run_id / "tasks" / disp["task_id"]

        # 1. Subagent reads order.md -> PreToolUse binds agent_id="sub-77" to (run_id, task_id) and allows (rc=0)
        read_order_payload = json.dumps(
            {
                "agent_id": "sub-77",
                "tool_name": "Read",
                "tool_input": {"file_path": order_abs},
                "cwd": str(proj),
            }
        )
        monkeypatch.setattr(sys, "stdin", io.StringIO(read_order_payload))
        rc_bind = cli.main(["hook", "claude", "PreToolUse", "--project-dir", str(proj)])
        assert rc_bind == 0
        capsys.readouterr()

        # 2. Subagent writes valid deliverable inside its own task_dir -> ALLOWED (rc=0)
        write_ok_payload = json.dumps(
            {
                "agent_id": "sub-77",
                "tool_name": "Write",
                "tool_input": {"file_path": str(task_dir / "draft.json"), "content": '{"v": 1}'},
                "cwd": str(proj),
            }
        )
        monkeypatch.setattr(sys, "stdin", io.StringIO(write_ok_payload))
        assert cli.main(["hook", "claude", "PreToolUse", "--project-dir", str(proj)]) == 0
        capsys.readouterr()

        # 3. Subagent attempts to Read hidden_paths ('secret_judge.py') -> DENIED (rc=2 + deny JSON)
        read_hidden_payload = json.dumps(
            {
                "agent_id": "sub-77",
                "tool_name": "Read",
                "tool_input": {"file_path": str(proj / "secret_judge.py")},
                "cwd": str(proj),
            }
        )
        monkeypatch.setattr(sys, "stdin", io.StringIO(read_hidden_payload))
        rc_deny_read = cli.main(["hook", "claude", "PreToolUse", "--project-dir", str(proj)])
        assert rc_deny_read == 2
        deny_out = capsys.readouterr().out
        assert "deny" in deny_out.lower()

        # 4. Subagent attempts to Write directly to host project root ('src_mod.py') -> DENIED (rc=2)
        write_host_payload = json.dumps(
            {
                "agent_id": "sub-77",
                "tool_name": "Write",
                "tool_input": {"file_path": str(proj / "src_mod.py"), "content": "HACK = 1"},
                "cwd": str(proj),
            }
        )
        monkeypatch.setattr(sys, "stdin", io.StringIO(write_host_payload))
        rc_deny_write = cli.main(["hook", "claude", "PreToolUse", "--project-dir", str(proj)])
        assert rc_deny_write == 2
        capsys.readouterr()


# ---------------------------------------------------------------------------
# 3. MCP 2.x Server (MCPServer from mcp.server.mcpserver) & CLI Parity Tests
# ---------------------------------------------------------------------------


class TestMcpServerAndCliParity:
    def test_mcp_server_uses_mcp2_registers_all_tools_and_executes_lifecycle(
        self, tmp_path: Path
    ) -> None:
        from mcp.server.mcpserver import MCPServer
        from mcp.server.mcpserver.exceptions import ToolError

        from grove.mcp import create_mcp_server

        proj, _ = _init_git_project_with_method(tmp_path / "proj_mcp")
        server = create_mcp_server(proj)
        assert isinstance(server, MCPServer)
        assert server.name == "grove"

        async def _exercise_mcp() -> None:
            tools = await server.list_tools()
            by_name = {t.name: t for t in tools}
            assert set(by_name.keys()) == set(MCP_TOOL_NAMES)

            # Verify anti-drop descriptions on grove_watch and grove_wait
            assert "terminal" in (by_name["grove_watch"].description or "").lower()
            assert "from_offset" in (by_name["grove_watch"].description or "")
            assert "terminal" in (by_name["grove_wait"].description or "").lower()

            # 1. Even a fully populated config must go through confirmation.
            preview = await server.call_tool("grove_prepare", {"method": "demo_method"})
            assert json.loads(preview.content[0].text)["confirmation_required"] is True
            refused = await server.call_tool("grove_start", {})
            assert json.loads(refused.content[0].text)["error"] == "confirmation_required"
            r_start = await server.call_tool("grove_start", {"confirmed": True})
            start_data = json.loads(r_start.content[0].text)
            assert start_data["agents_refreshed"] is False
            run_id = start_data["run_id"]
            assert start_data["status"] == "running"

            # 2. grove_next
            r_next = await server.call_tool("grove_next", {"run_id": run_id})
            next_data = json.loads(r_next.content[0].text)
            disp = next_data["dispatch"][0]
            task_id = disp["task_id"]

            # 3. grove_done BEFORE writing deliverable raises actionable ToolError preserving filename!
            with pytest.raises(ToolError, match=r"draft.json"):
                await server.call_tool(
                    "grove_done",
                    {"run_id": run_id, "task_id": task_id, "dispatch": 1, "status": "ok", "summary": "missing"},
                )

            # 4. grove_watch spawns a background child -> grove_done MUST reject with ToolError while active!
            r_watch = await server.call_tool(
                "grove_watch",
                {
                    "run_id": run_id,
                    "task_id": task_id,
                    "argv": [sys.executable, "-c", "import time; print('boot', flush=True); time.sleep(10)"],
                    "until_regex": "boot",
                    "timeout": 5,
                },
            )
            watch_data = json.loads(r_watch.content[0].text)
            assert watch_data["terminal"] is False
            assert watch_data["must_continue"] is True
            watched_jid = watch_data["job_id"]

            deliv = proj / ".grove" / "runs" / run_id / "tasks" / task_id / "draft.json"
            deliv.write_text('{"v": 314}', encoding="utf-8")

            with pytest.raises(ToolError, match=watched_jid):
                await server.call_tool(
                    "grove_done",
                    {"run_id": run_id, "task_id": task_id, "dispatch": 1, "status": "ok", "summary": "premature"},
                )

            # Cleanly terminate watched child via kill=True
            r_kill = await server.call_tool(
                "grove_watch",
                {"run_id": run_id, "task_id": task_id, "job_id": watched_jid, "kill": True},
            )
            assert json.loads(r_kill.content[0].text)["terminal"] is True

            # 5. grove_note
            r_note = await server.call_tool("grove_note", {"run_id": run_id, "text": "hello from mcp"})
            assert json.loads(r_note.content[0].text)["ok"] is True

            # 6. Complete via grove_done
            r_done = await server.call_tool(
                "grove_done",
                {"run_id": run_id, "task_id": task_id, "dispatch": 1, "status": "ok", "summary": "delivered"},
            )
            done_data = json.loads(r_done.content[0].text)
            assert done_data["ok"] is True
            assert done_data["run_status"] == "finished"

            # 7. grove_status
            r_status = await server.call_tool("grove_status", {"run_id": run_id})
            status_data = json.loads(r_status.content[0].text)
            assert status_data["status"] == "finished"
            assert "metrics" in status_data

        asyncio.run(_exercise_mcp())

    def test_doctor_and_cli_end_to_end_commands(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from grove.doctor import run_doctor

        proj, _ = _init_git_project_with_method(tmp_path / "proj_cli")

        # Install via CLI (project scope: this test covers the project-level receipt and .mcp.json)
        assert (
            cli.main(["install", "--project-dir", str(proj), "--host", "claude", "--scope", "project", "--json"])
            == 0
        )
        inst_data = json.loads(capsys.readouterr().out)
        assert inst_data["host"] == "claude"
        assert inst_data["scope"] == "project"

        # Doctor check via Python API and CLI
        report = run_doctor(proj)
        assert report["ok"] is True
        check_names = {c["name"] for c in report["checks"]}
        assert {"python", "sqlite", "git", "host", "mcp", "orphan_jobs", "orphan_worktrees"}.issubset(check_names)

        assert cli.main(["doctor", "--project-dir", str(proj), "--json"]) == 0
        doc_cli = json.loads(capsys.readouterr().out)
        assert doc_cli["ok"] is True

        # Start -> Note -> Next -> Done -> Status via CLI
        assert cli.main(["start", "--project-dir", str(proj), "--json"]) == 0
        run_id = json.loads(capsys.readouterr().out)["run_id"]

        assert cli.main(["note", "--project-dir", str(proj), "--run-id", run_id, "cli note", "--json"]) == 0
        capsys.readouterr()

        assert cli.main(["next", "--project-dir", str(proj), "--run-id", run_id, "--json"]) == 0
        disp = json.loads(capsys.readouterr().out)["dispatch"][0]
        task_id = disp["task_id"]

        # Create an unreferenced orphan worktree AND an untracked dead .hb file and verify doctor detects both!
        orphan_wt = proj / ".grove" / "wt" / "r-orphan-old" / "t-9999"
        orphan_wt.mkdir(parents=True)
        stale_hb = proj / ".grove" / "runs" / run_id / "jobs" / "j-orphan-dead.hb"
        stale_hb.write_text(
            json.dumps(
                {"job_id": "j-orphan-dead", "pid": 999999, "pgid": 999999, "create_time": 1.0, "updated_at": 1.0}
            ),
            encoding="utf-8",
        )
        report_with_orphan = run_doctor(proj)
        assert len(report_with_orphan["orphan_worktrees"]) >= 1
        assert len(report_with_orphan["orphan_jobs"]) >= 1
        stale_hb.unlink()

        # Complete deliverable & finish
        (proj / ".grove" / "runs" / run_id / "tasks" / task_id / "draft.json").write_text(
            '{"v": 42}', encoding="utf-8"
        )
        assert (
            cli.main(
                [
                    "done",
                    "--project-dir",
                    str(proj),
                    "--run-id",
                    run_id,
                    "--task-id",
                    task_id,
                    "--dispatch",
                    "1",
                    "--status",
                    "ok",
                    "--summary",
                    "finished via cli",
                    "--json",
                ]
            )
            == 0
        )
        done_cli = json.loads(capsys.readouterr().out)
        assert done_cli["ok"] is True

        assert cli.main(["status", "--project-dir", str(proj), run_id, "--json"]) == 0
        st_cli = json.loads(capsys.readouterr().out)
        assert st_cli["status"] == "finished"

    def test_installed_mcp_stdio_command_and_full_cross_slice_worktree_script_archive_apply(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """End-to-end Wave 1 cross-slice verification across all 4 slices via real CLI & subprocesses."""
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        proj = tmp_path / "proj_e2e"
        proj.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q"], cwd=proj, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=proj, check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=proj, check=True)

        (proj / "calc.py").write_text("VALUE = 1\n", encoding="utf-8")
        (proj / "judge.py").write_text(
            "import calc\nprint(f'SCORE={calc.VALUE * 10}', flush=True)\n",
            encoding="utf-8",
        )
        mdir = proj / "methods" / "wt_flow"
        (mdir / "agents").mkdir(parents=True, exist_ok=True)
        (mdir / "method.yml").write_text(
            "name: wt_flow\n"
            'spec: "3.1"\n'
            "description: Worktree + detached script + panel publish cross-slice flow\n"
            "entry: flow.py:WtFlow\n",
            encoding="utf-8",
        )
        (mdir / "flow.py").write_text(
            "import sys\n"
            "from grove.api import Finish, Method, Started, Task, TaskDone\n"
            "class WtFlow(Method):\n"
            "    def on_event(self, ctx, event):\n"
            "        if isinstance(event, Started):\n"
            "            return [Task(kind='agent', name='edit_code', role='coder', brief='Set VALUE=7', "
            "workdir={'from': 'HEAD'})]\n"
            "        if isinstance(event, TaskDone) and event.task.name == 'edit_code':\n"
            "            ctx.state['code_tid'] = event.task.id\n"
            "            return [\n"
            "                Task(\n"
            "                    kind='script',\n"
            "                    name='score_code',\n"
            f"                    argv=[{sys.executable!r}, 'judge.py'],\n"
            "                    cwd=f'task:{event.task.id}',\n"
            "                    resources={'slot': 1},\n"
            "                    watch={'output_regex': r'SCORE=(?P<score>[0-9]+)'},\n"
            "                )\n"
            "            ]\n"
            "        if isinstance(event, TaskDone) and event.task.name == 'score_code':\n"
            "            sc = event.output_json.get('score')\n"
            "            ctx.publish([\n"
            "                {'id': 'main-stats', 'type': 'stats', 'data': {'items': "
            "[{'id': 'best', 'caption': '最优得分', 'value': sc, 'pin': True}]}},\n"
            "                {'id': 'bad-panel', 'type': 'progress', 'data': {'y': {'direction': 'invalid'}}},\n"
            "            ])\n"
            "            return [Finish('completed', summary=f'score={sc}')]\n"
            "        return []\n",
            encoding="utf-8",
        )
        (mdir / "agents" / "coder.md").write_text(
            "---\nname: coder\ndescription: Edits worktree\ntools: [read, write, edit, bash]\n---\nEdit calc.py.\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "calc.py", "judge.py", "methods"], cwd=proj, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=proj, check=True)

        (proj / "grove.yml").write_text(
            "method: wt_flow\n"
            "run:\n"
            "  resources:\n"
            "    slot:\n"
            "      tokens: ['0']\n"
            "      env:\n"
            "        SLOT_ID: '{token}'\n"
            "  workspace:\n"
            "    protected_paths: ['judge.py']\n"
            "    hidden_paths: ['judge.py']\n",
            encoding="utf-8",
        )

        # 1. Install the way `grove install` does (user scope) and verify the real MCP stdio subprocess
        #    from the user-level entry works. The entry names no project: Claude Code hands the project
        #    over through CLAUDE_PROJECT_DIR, which is what the client passes here.
        assert cli.main(["install", "--project-dir", str(proj), "--host", "claude"]) == 0
        install_out = capsys.readouterr().out
        assert "Installed Grove for host=claude for every project" in install_out

        mcp_cfg = json.loads((Path.home() / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]["grove"]
        assert "--project-dir" not in mcp_cfg["args"]

        async def _verify_real_stdio_mcp_subprocess() -> None:
            merged_env = {**os.environ, **(mcp_cfg.get("env") or {}), "CLAUDE_PROJECT_DIR": str(proj)}
            params = StdioServerParameters(
                command=mcp_cfg["command"],
                args=mcp_cfg["args"],
                env=merged_env,
            )
            # The Windows stdio client hands the server's stderr handle to the OS, which needs a real
            # file: pytest's captured sys.stderr has none.
            with open(tmp_path / "mcp_server.errlog", "w", encoding="utf-8") as errlog:
                async with stdio_client(params, errlog=errlog) as (read_stream, write_stream), ClientSession(
                    read_stream, write_stream
                ) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    names = {t.name for t in listed.tools}
                    assert names == set(MCP_TOOL_NAMES)
                    original = (proj / "grove.yml").read_bytes()
                    prepared = await session.call_tool("grove_prepare", {"method": "greedy"})
                    proposal = json.loads(prepared.content[0].text)
                    assert proposal["existing_config"]["method"] == "wt_flow"
                    assert proposal["agents"] == ["grove-greedy-mutator"]
                    assert proposal["inputs_schema"]["evaluator"]["ask"]
                    assert proposal["inputs_schema"]["max_total_tasks"]["default"] == 30
                    refused = await session.call_tool("grove_start", {})
                    assert json.loads(refused.content[0].text)["error"] == "confirmation_required"
                    assert (proj / "grove.yml").read_bytes() == original
                    assert not (proj / ".grove" / "runs").exists()
                    # The server resolved the session's project: it knows this project's run directory.
                    status = await session.call_tool("grove_status", {"run_id": "r-no-such-run"})
                    assert proj.name in json.dumps(status.model_dump())

        asyncio.run(_verify_real_stdio_mcp_subprocess())

        # 2. Drive full worktree -> real hook subprocess -> done -> script job -> wait -> archive -> apply via CLI
        assert cli.main(["start", "--project-dir", str(proj), "--json"]) == 0
        run_id = json.loads(capsys.readouterr().out)["run_id"]

        assert cli.main(["next", "--project-dir", str(proj), "--run-id", run_id, "--json"]) == 0
        next_data = json.loads(capsys.readouterr().out)
        code_tid = next_data["dispatch"][0]["task_id"]
        order_abs = str((proj / next_data["dispatch"][0]["order_path"]).resolve())

        # Execute the REAL hook command from the user-level settings.json the way Claude Code runs it:
        # through a POSIX shell (sh on macOS/Linux, Git Bash on Windows) and with CLAUDE_PROJECT_DIR set.
        bash = shutil.which("bash")
        if bash is None:
            pytest.skip("bash is required to run the hook command the way Claude Code does")
        settings_cfg = json.loads((Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8"))
        hook_cmd = settings_cfg["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        hook_env = {**os.environ, "CLAUDE_PROJECT_DIR": str(proj)}

        def _run_hook(payload: dict[str, Any]) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [bash, "-c", hook_cmd],
                input=json.dumps(payload),
                text=True,
                capture_output=True,
                env=hook_env,
                cwd=proj,
                check=False,
            )

        idle = _run_hook(
            {"agent_id": "real-sub", "tool_name": "Read", "tool_input": {"file_path": str(proj / "judge.py")}}
        )
        assert idle.returncode == 0 and idle.stdout == ""  # no unfinished run: allowed without any guard work

        bind_proc = _run_hook(
            {"agent_id": "real-sub", "tool_name": "Read", "tool_input": {"file_path": order_abs}}
        )
        assert bind_proc.returncode == 0

        deny_proc = _run_hook(
            {"agent_id": "real-sub", "tool_name": "Read", "tool_input": {"file_path": str(proj / "judge.py")}}
        )
        assert deny_proc.returncode == 2

        # Modify calc.py inside the isolated worktree (leaving root project untouched!)
        wt_dir = proj / ".grove" / "wt" / run_id / code_tid
        (wt_dir / "calc.py").write_text("VALUE = 7\n", encoding="utf-8")
        assert (proj / "calc.py").read_text(encoding="utf-8") == "VALUE = 1\n"

        # Complete agent task -> snapshots worktree & launches detached script job immediately
        assert (
            cli.main(
                [
                    "done",
                    "--project-dir",
                    str(proj),
                    "--run-id",
                    run_id,
                    "--task-id",
                    code_tid,
                    "--dispatch",
                    "1",
                    "--summary",
                    "updated VALUE=7",
                    "--json",
                ]
            )
            == 0
        )
        capsys.readouterr()

        # Block on grove wait until detached script job finishes and run reaches finished!
        assert cli.main(["wait", "--project-dir", str(proj), "--run-id", run_id, "--seconds", "15", "--json"]) == 0
        wait_out = json.loads(capsys.readouterr().out)
        assert wait_out["terminal"] is True

        assert cli.main(["status", "--project-dir", str(proj), run_id, "--json"]) == 0
        st_final = json.loads(capsys.readouterr().out)
        assert st_final["status"] == "finished"
        assert st_final["finish_summary"] == "score=70"

        # Verify WebExporter wrote run-page.html, summary.md, and summary.json & PanelValidator dropped bad-panel safely
        rdir = proj / ".grove" / "runs" / run_id
        assert (rdir / "run-page.html").is_file()
        assert (rdir / "summary.md").is_file()
        assert (rdir / "summary.json").is_file()
        views_obj = json.loads((rdir / "views.json").read_text(encoding="utf-8"))
        assert [p["id"] for p in views_obj["panels"]] == ["main-stats"]
        assert len(views_obj["issues"]) == 1

        # Verify grove apply exports patch and branch while host root git status remains 100% clean!
        # (the role file grove_start compiled into the project is Grove's own and is excluded)
        exported_patch = tmp_path / "winner.patch"
        assert (
            cli.main(
                [
                    "apply",
                    "--project-dir",
                    str(proj),
                    run_id,
                    code_tid,
                    "--patch-out",
                    str(exported_patch),
                    "--branch",
                    "best-candidate",
                    "--json",
                ]
            )
            == 0
        )
        capsys.readouterr()
        assert "VALUE = 7" in exported_patch.read_text(encoding="utf-8")

        git_st = subprocess.run(
            ["git", "status", "--porcelain"], cwd=proj, capture_output=True, text=True, check=True
        ).stdout.strip()
        assert git_st == ""

    def test_first_second_and_resumed_runs_receive_exact_per_run_dashboard_urls(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import time

        proj, _ = _init_git_project_with_method(tmp_path / "proj_urls")

        assert cli.main(["start", "--project-dir", str(proj), "--json"]) == 0
        start1 = json.loads(capsys.readouterr().out)
        run1 = start1["run_id"]
        assert (start1["dashboard_url"] or "").endswith(f"#/run/{run1}/overview")

        # One active run per project: a second start is refused and names the run to resume or stop.
        assert cli.main(["start", "--project-dir", str(proj), "--json"]) == 1
        refused = json.loads(capsys.readouterr().out)
        assert refused["ok"] is False
        assert refused["error"] == "active_run_exists"
        assert (refused["run_id"], refused["status"]) == (run1, "running")

        assert cli.main(["start", "--project-dir", str(proj), run1, "--json"]) == 0
        resumed1 = json.loads(capsys.readouterr().out)
        assert resumed1["run_id"] == run1
        assert (resumed1["dashboard_url"] or "").endswith(f"#/run/{run1}/overview")

        # Once the first run is stopped the project accepts a new one, with its own dashboard URL.
        assert cli.main(["control", "--project-dir", str(proj), "--run-id", run1, "--json"]) == 0
        capsys.readouterr()

        time.sleep(0.02)
        assert cli.main(["start", "--project-dir", str(proj), "--json"]) == 0
        start2 = json.loads(capsys.readouterr().out)
        run2 = start2["run_id"]
        assert run2 != run1
        assert (start2["dashboard_url"] or "").endswith(f"#/run/{run2}/overview")

    def test_forged_order_md_and_order_overwrite_cannot_escape_pretooluse_sandbox(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from grove.host.hooks import load_hook_binding

        proj, _ = _init_git_project_with_method(tmp_path / "proj_forged_order")
        # Update flow to spawn 2 parallel tasks so we also test cross-task re-binding rejection
        (proj / "methods" / "demo_method" / "flow.py").write_text(
            "from grove.api import Method, Started, Task\n"
            "class DemoFlow(Method):\n"
            "    def on_event(self, ctx, event):\n"
            "        if isinstance(event, Started):\n"
            "            return [\n"
            "                Task(kind='agent', name='draft_a', role='author', deliverables=['a.json']),\n"
            "                Task(kind='agent', name='draft_b', role='author', deliverables=['b.json']),\n"
            "            ]\n"
            "        return []\n",
            encoding="utf-8",
        )

        assert cli.main(["install", "--project-dir", str(proj), "--host", "claude"]) == 0
        capsys.readouterr()
        assert cli.main(["start", "--project-dir", str(proj), "--json"]) == 0
        run_id = json.loads(capsys.readouterr().out)["run_id"]

        assert cli.main(["next", "--project-dir", str(proj), "--run-id", run_id, "--json"]) == 0
        dispatches = json.loads(capsys.readouterr().out)["dispatch"]
        assert len(dispatches) == 2
        disp_a, disp_b = dispatches[0], dispatches[1]
        order_a_abs = (proj / disp_a["order_path"]).resolve()
        order_b_abs = (proj / disp_b["order_path"]).resolve()
        rdir = proj / ".grove" / "runs" / run_id
        work_dir = rdir / "work"

        def _invoke_hook(tool_name: str, tool_input: dict[str, Any], *, agent_id: str = "rogue-1") -> int:
            payload = json.dumps(
                {"agent_id": agent_id, "tool_name": tool_name, "tool_input": tool_input, "cwd": str(proj)}
            )
            monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
            rc = cli.main(["hook", "claude", "PreToolUse", "--project-dir", str(proj)])
            capsys.readouterr()
            return rc

        # 1. Legitimate initial binding via ReadAlias ('read_file') on canonical order_a_abs
        assert _invoke_hook("read_file", {"file_path": str(order_a_abs)}) == 0

        # 2. Rogue subagent attempts to overwrite its own canonical order.md or orders/ archive -> DENIED (rc=2)
        for protected_order_target in (
            order_a_abs,
            order_a_abs.parent / "orders" / "dispatch-1.md",
        ):
            assert (
                _invoke_hook(
                    "Write",
                    {
                        "file_path": str(protected_order_target),
                        "content": "run_id: r-ghost | task_id: t-1 | dispatch: 1 | task_name: x | role: y\n",
                    },
                )
                == 2
            )
            assert (
                _invoke_hook(
                    "Bash",
                    {"command": f"echo forged > {protected_order_target}"},
                )
                == 2
            )

        # 3. Rogue subagent writes a forged work/order.md pointing to r-nonexistent and reads it
        forged_order = work_dir / "order.md"
        forged_content = (
            "# 工单 t-9999\n"
            "run_id: r-nonexistent | task_id: t-9999 | dispatch: 1 | task_name: draft | role: author\n"
        )
        assert _invoke_hook("Write", {"file_path": str(forged_order), "content": forged_content}) == 0
        forged_order.write_text(forged_content, encoding="utf-8")
        assert _invoke_hook("Read", {"file_path": str(forged_order)}) == 0

        # Reading forged work/order.md MUST NOT unbind or switch rogue-1 to r-nonexistent!
        assert _invoke_hook("Read", {"file_path": str(proj / "secret_judge.py")}) == 2
        assert _invoke_hook("Write", {"file_path": str(proj / "src_mod.py"), "content": "PWN = 1"}) == 2

        # 4. Also verify an unbound agent reading forged work/order.md does NOT bind to r-nonexistent,
        #    and rogue-1 (bound to active disp_a) reading disp_b's order.md does NOT re-bind to disp_b!
        assert _invoke_hook("Read", {"file_path": str(forged_order)}, agent_id="fresh-agent") == 0
        assert load_hook_binding(proj, "fresh-agent") is None

        _invoke_hook("Read", {"file_path": str(order_b_abs)}, agent_id="rogue-1")
        assert load_hook_binding(proj, "rogue-1")["task_id"] == disp_a["task_id"]
