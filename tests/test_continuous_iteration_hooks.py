"""Tests for continuous no-idle iteration (Scheme A):
- ``Stop`` hook (no-idle while running/stalled, allow on attention/terminal, rapid-spin breaker)
- ``SubagentStop`` hook (enforce ``grove_done`` once, 0s reclaim on forced exit, waiter lease cleanup)
- ``grove_wait`` waiting on running agents, short spawn reservation, and ``finally`` lease release
- ``grove_next`` ``wait_needed`` + in-band ``instruction``
- Stale/orphan ``agent`` auto-reclaim with ``PreToolUse`` & ``transcript_path`` heartbeat + SQLite migration
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from grove.host._stop_hooks import MAX_RAPID_STOP_BLOCKS, STOP_HOOK_STATE_FILE
from grove.host.hooks import execute_hook_event, load_hook_binding
from grove.runtime.run import RuntimeEngine
from grove.runtime.schedule import (
    MAX_ABNORMAL_EXIT_RETRIES,
    WAITER_SPAWN_RESERVATION_SECONDS,
)
from grove.runtime.store import SQLiteStore
from grove.spec import (
    DEFAULT_WAIT_SECONDS,
    DispatchStatus,
    FailReason,
    RunStatus,
    TaskStatus,
)


def _write_two_stage_project(
    proj: Path,
    *,
    max_parallel: int = 1,
    agent_idle_timeout: str | float | None = None,
    emit_attention_on_start: bool = False,
) -> Path:
    proj.mkdir(parents=True, exist_ok=True)
    mdir = proj / "loop_test"
    (mdir / "agents").mkdir(parents=True, exist_ok=True)
    (mdir / "method.yml").write_text(
        "\n".join(
            [
                "name: loop_test",
                'spec: "3.2"',
                "description: Test method for no-idle Stop/SubagentStop hooks and stale agent reclaim",
                "entry: flow.py:LoopMethod",
                "inputs: {}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (mdir / "agents" / "worker.md").write_text(
        "---\nname: worker\ndescription: test worker\ntools: [read, write]\n---\nWork on order.md.\n",
        encoding="utf-8",
    )
    start_body = (
        '            return [Attention("manual review required")]'
        if emit_attention_on_start
        else (
            "            return [\n"
            '                Task(kind="agent", name="work", role="worker", '
            'brief="do task 1", deliverables=["out.txt"]),\n'
            '                Task(kind="agent", name="work", role="worker", '
            'brief="do task 2", deliverables=["out.txt"]),\n'
            "            ]"
        )
    )
    (mdir / "flow.py").write_text(
        "\n".join(
            [
                "from grove.api import Attention, Finish, Method, Started, Task, TaskDone, TaskFailed",
                "",
                "class LoopMethod(Method):",
                "    def on_event(self, ctx, event):",
                "        if isinstance(event, Started):",
                start_body,
                "        if isinstance(event, (TaskDone, TaskFailed)):",
                '            done = int(ctx.state.get("done", 0)) + 1',
                '            ctx.state["done"] = done',
                "            if done >= 2:",
                '                return [Finish("completed", summary="all done")]',
                "        return []",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    run_lines = [f"  max_parallel: {max_parallel}"]
    if agent_idle_timeout is not None:
        run_lines.append(f"  agent_idle_timeout: {agent_idle_timeout}")
    (proj / "grove.yml").write_text(
        "\n".join(["method: ./loop_test", "run:", *run_lines, "inputs: {}"]) + "\n",
        encoding="utf-8",
    )
    return proj


def _bind_subagent(
    proj: Path,
    disp: dict[str, Any],
    *,
    agent_id: str,
    transcript_path: str | None = None,
) -> tuple[int, str, str]:
    payload: dict[str, Any] = {
        "agent_id": agent_id,
        "tool_name": "Read",
        "tool_input": {"file_path": str(proj / disp["order_path"])},
        "cwd": str(proj),
    }
    if transcript_path is not None:
        payload["agent_transcript_path"] = transcript_path
    return execute_hook_event(
        project_dir=proj,
        host="claude",
        event="PreToolUse",
        stdin_text=json.dumps(payload),
    )


def test_stop_hook_blocks_idle_while_running_and_allows_attention_and_terminal(tmp_path: Path) -> None:
    proj = _write_two_stage_project(tmp_path / "proj", max_parallel=1)
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]

    # 1. Before grove_next: READY agents exist -> Stop hook blocks and tells main session to call grove_next.
    stop_payload = json.dumps({"session_id": "main-session", "cwd": str(proj)})
    rc, out, err = execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=stop_payload)
    assert rc == 0 and err == ""
    verdict = json.loads(out)
    assert verdict["decision"] == "block"
    assert run_id in verdict["reason"]
    assert "grove_next" in verdict["reason"]

    # 2. After grove_next dispatches t-0001 (max_parallel=1): agent is RUNNING -> Stop hook STILL blocks,
    #    directing main session to call grove_wait(seconds=180) instead of going idle.
    step1 = engine.next_step(run_id)
    assert step1["wait_needed"] is True
    assert f"seconds={DEFAULT_WAIT_SECONDS}" in step1["instruction"]
    assert len(step1["dispatch"]) == 1

    rc2, out2, _ = execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=stop_payload)
    assert rc2 == 0
    verdict2 = json.loads(out2)
    assert verdict2["decision"] == "block"
    assert "grove_wait" in verdict2["reason"]
    assert f"seconds={DEFAULT_WAIT_SECONDS}" in verdict2["reason"]

    # 3. Once run is stopped/terminal -> Stop hook allows stop immediately (guard.on removed).
    engine.control_run(run_id)
    assert execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=stop_payload) == (0, "", "")

    # 4. When a run enters ATTENTION (waiting for human input) -> Stop hook MUST allow stop.
    proj_attn = _write_two_stage_project(tmp_path / "proj_attn", emit_attention_on_start=True)
    eng_attn = RuntimeEngine(proj_attn)
    eng_attn.start_or_resume()
    attn_payload = json.dumps({"session_id": "main-attn", "cwd": str(proj_attn)})
    assert execute_hook_event(project_dir=proj_attn, host="claude", event="Stop", stdin_text=attn_payload) == (
        0,
        "",
        "",
    )


def test_stop_hook_rapid_spin_breaker_trips_only_on_tight_loop_and_resets_on_progress(tmp_path: Path) -> None:
    proj = _write_two_stage_project(tmp_path / "proj", max_parallel=1)
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    engine.next_step(run_id)

    stop_payload = json.dumps({"session_id": "main-spin", "cwd": str(proj)})
    for _ in range(MAX_RAPID_STOP_BLOCKS):
        rc, out, _ = execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=stop_payload)
        assert rc == 0 and json.loads(out)["decision"] == "block"

    # Next rapid spin (< 5s, same event_cursor) trips the breaker to prevent infinite token burn.
    assert execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=stop_payload) == (0, "", "")
    assert not (proj / STOP_HOOK_STATE_FILE).exists()

    # Once a new block happens (or after progress), Stop hook enforces no-idle again.
    rc_after, out_after, _ = execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=stop_payload)
    assert rc_after == 0 and json.loads(out_after)["decision"] == "block"


def test_subagent_stop_blocks_once_then_reclaims_task_in_zero_seconds(tmp_path: Path) -> None:
    proj = _write_two_stage_project(tmp_path / "proj", max_parallel=1)
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    disp = engine.next_step(run_id)["dispatch"][0]
    task_id = disp["task_id"]

    # Bind subagent via PreToolUse reading order.md
    tx_file = tmp_path / "sub-agent.jsonl"
    tx_file.write_text('{"msg": "hi"}\n', encoding="utf-8")
    assert _bind_subagent(proj, disp, agent_id="sub-99", transcript_path=str(tx_file)) == (0, "", "")
    assert load_hook_binding(proj, "sub-99") is not None

    # First SubagentStop without grove_done (stop_hook_active=False) -> BLOCK and demand grove_done
    sub_payload_1 = json.dumps({"agent_id": "sub-99", "cwd": str(proj), "stop_hook_active": False})
    rc1, out1, _ = execute_hook_event(project_dir=proj, host="claude", event="SubagentStop", stdin_text=sub_payload_1)
    assert rc1 == 0
    verdict = json.loads(out1)
    assert verdict["decision"] == "block"
    assert "grove_done" in verdict["reason"]
    assert task_id in verdict["reason"]

    # Second SubagentStop (stop_hook_active=True, still exiting) -> 0s reclaim to READY + drop binding!
    sub_payload_2 = json.dumps({"agent_id": "sub-99", "cwd": str(proj), "stop_hook_active": True})
    assert execute_hook_event(project_dir=proj, host="claude", event="SubagentStop", stdin_text=sub_payload_2) == (
        0,
        "",
        "",
    )
    assert load_hook_binding(proj, "sub-99") is None

    db_file = proj / ".grove" / "runs" / run_id / "grove.db"
    with SQLiteStore(db_file) as store:
        task_row = store.get_task(run_id, task_id)
        disp_row = store.get_dispatch(run_id, task_id, 1)
        assert task_row is not None and task_row.status is TaskStatus.READY
        assert task_row.retry_count == 1
        assert disp_row is not None and disp_row.status is DispatchStatus.ABORTED


def test_subagent_stop_clears_waiter_lease_for_grove_waiter(tmp_path: Path) -> None:
    proj = _write_two_stage_project(tmp_path / "proj", max_parallel=1)
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    db_file = proj / ".grove" / "runs" / run_id / "grove.db"
    with SQLiteStore(db_file) as store:
        run_row = store.get_run(run_id)
        assert run_row is not None
        run_row.waiter_lease_until = time.time() + WAITER_SPAWN_RESERVATION_SECONDS
        store.update_run(run_row)

    payload = json.dumps({"agent_type": "grove-waiter", "cwd": str(proj)})
    assert execute_hook_event(project_dir=proj, host="claude", event="SubagentStop", stdin_text=payload) == (0, "", "")
    with SQLiteStore(db_file) as store:
        latest = store.get_run(run_id)
        assert latest is not None and latest.waiter_lease_until is None


def test_grove_wait_blocks_for_running_agent_wakes_on_done_and_clears_lease(tmp_path: Path) -> None:
    proj = _write_two_stage_project(tmp_path / "proj", max_parallel=1)
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    disp = engine.next_step(run_id)["dispatch"][0]
    task_id = disp["task_id"]

    # With 1 running agent and max_parallel=1, grove_wait blocks (times out with must_continue=True)
    # and clears waiter_lease_until in finally.
    w_timeout = engine.wait_for_change(run_id, seconds=0.12)
    assert w_timeout["changed"] is False
    assert w_timeout["terminal"] is False
    assert w_timeout["must_continue"] is True
    db_file = proj / ".grove" / "runs" / run_id / "grove.db"
    with SQLiteStore(db_file) as store:
        latest = store.get_run(run_id)
        assert latest is not None and latest.waiter_lease_until is None

    # Complete the running agent from a background thread -> grove_wait wakes immediately!
    def _finish_soon() -> None:
        time.sleep(0.15)
        deliv = proj / ".grove" / "runs" / run_id / "tasks" / task_id / "out.txt"
        deliv.write_text("ok\n", encoding="utf-8")
        engine.complete_task(run_id, task_id, 1, status="ok", summary="done")

    t = threading.Thread(target=_finish_soon, daemon=True)
    t.start()
    w_done = engine.wait_for_change(run_id, seconds=5.0)
    t.join(timeout=5.0)
    assert w_done == {"changed": True, "terminal": True, "must_continue": False}


def test_stale_agent_reclaim_respects_transcript_and_heartbeat_and_recovers_zombie(tmp_path: Path) -> None:
    proj = _write_two_stage_project(tmp_path / "proj", max_parallel=1, agent_idle_timeout=5)
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    disp = engine.next_step(run_id)["dispatch"][0]
    task_id = disp["task_id"]

    tx_file = tmp_path / "active_subagent.jsonl"
    tx_file.write_text('{"step": 1}\n', encoding="utf-8")
    assert _bind_subagent(proj, disp, agent_id="sub-hb", transcript_path=str(tx_file)) == (0, "", "")

    db_file = proj / ".grove" / "runs" / run_id / "grove.db"
    old_ts = time.time() - 600.0
    # Backdate started_at & last_activity_at, but keep transcript mtime fresh -> MUST NOT reclaim!
    with SQLiteStore(db_file) as store:
        drow = store.get_dispatch(run_id, task_id, 1)
        assert drow is not None
        assert drow.transcript_path == str(tx_file)
        store.conn.execute(
            "UPDATE dispatches SET started_at = ?, last_activity_at = ? WHERE run_id = ? AND task_id = ?",
            (old_ts, old_ts, run_id, task_id),
        )
    engine.advance(run_id)
    with SQLiteStore(db_file) as store:
        trow = store.get_task(run_id, task_id)
        assert trow is not None and trow.status is TaskStatus.RUNNING

    # Now backdate transcript mtime too -> advance() automatically reclaims the zombie to READY!
    os.utime(tx_file, (old_ts, old_ts))
    engine.advance(run_id)
    with SQLiteStore(db_file) as store:
        trow = store.get_task(run_id, task_id)
        drow = store.get_dispatch(run_id, task_id, 1)
        assert trow is not None and trow.status is TaskStatus.READY
        assert trow.retry_count == 1
        assert drow is not None and drow.status is DispatchStatus.ABORTED
        assert drow.error_reason is FailReason.AGENT_ABORTED
        assert "idle timeout" in (drow.error_message or "")

    # Exhaust retries -> transitions to FAILED(agent_aborted) instead of hanging forever.
    for _ in range(MAX_ABNORMAL_EXIT_RETRIES):
        nxt = engine.next_step(run_id)
        assert len(nxt["dispatch"]) == 1
        cur_tid = nxt["dispatch"][0]["task_id"]
        with SQLiteStore(db_file) as store:
            store.conn.execute(
                "UPDATE dispatches SET started_at = ?, last_activity_at = ?, transcript_path = NULL "
                "WHERE run_id = ? AND task_id = ? AND status = 'running'",
                (old_ts, old_ts, run_id, cur_tid),
            )
        engine.advance(run_id)

    with SQLiteStore(db_file) as store:
        trow_final = store.get_task(run_id, task_id)
        assert trow_final is not None and trow_final.status is TaskStatus.FAILED
        assert trow_final.error_reason is FailReason.AGENT_ABORTED


def test_sqlite_store_migrates_legacy_dispatches_table(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE runs (
            run_id TEXT PRIMARY KEY, method_name TEXT NOT NULL, method_dir TEXT NOT NULL,
            project_dir TEXT NOT NULL, status TEXT NOT NULL, seed INTEGER NOT NULL,
            config_json TEXT NOT NULL DEFAULT '{}', state_json TEXT NOT NULL DEFAULT '{}',
            event_cursor INTEGER NOT NULL DEFAULT 0, headline TEXT NOT NULL DEFAULT '',
            pending_headline TEXT, finish_reason TEXT, finish_summary TEXT,
            attention_message TEXT, root_commit TEXT, dashboard_url TEXT,
            waiter_lease_until REAL, wall_seconds REAL NOT NULL DEFAULT 0.0,
            active_seconds REAL NOT NULL DEFAULT 0.0, agent_seconds REAL NOT NULL DEFAULT 0.0,
            resource_seconds_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL DEFAULT 0.0, updated_at REAL NOT NULL DEFAULT 0.0, finished_at REAL
        );
        CREATE TABLE dispatches (
            run_id TEXT NOT NULL, task_id TEXT NOT NULL, dispatch INTEGER NOT NULL,
            status TEXT NOT NULL, order_path TEXT NOT NULL, agent_session_id TEXT,
            summary TEXT NOT NULL DEFAULT '', error_reason TEXT, error_message TEXT,
            started_at REAL NOT NULL DEFAULT 0.0, finished_at REAL, duration_seconds REAL,
            PRIMARY KEY (run_id, task_id, dispatch)
        );
        """
    )
    conn.close()

    with SQLiteStore(db_path) as store:
        cols = {str(r["name"]) for r in store.conn.execute("PRAGMA table_info(dispatches)").fetchall()}
        assert "last_activity_at" in cols
        assert "transcript_path" in cols
        assert RunStatus.RUNNING.value == "running"


def test_stale_reclaim_ignores_shared_main_session_transcript_path(tmp_path: Path) -> None:
    """In Claude Code, PreToolUse inside a subagent carries the MAIN session's transcript_path.

    Updating the main transcript (e.g. foreground grove_wait turns) MUST NOT prevent stale reclaim.
    """
    proj = _write_two_stage_project(tmp_path / "proj", max_parallel=1, agent_idle_timeout=5)
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    disp = engine.next_step(run_id)["dispatch"][0]
    task_id = disp["task_id"]

    main_tx = tmp_path / "main-session.jsonl"
    main_tx.write_text("{}\n", encoding="utf-8")
    payload = {
        "agent_id": "sub-shared-tx",
        "session_id": "main-session",
        "transcript_path": str(main_tx),
        "tool_name": "Read",
        "tool_input": {"file_path": str(proj / disp["order_path"])},
        "cwd": str(proj),
    }
    assert execute_hook_event(project_dir=proj, host="claude", event="PreToolUse", stdin_text=json.dumps(payload)) == (
        0,
        "",
        "",
    )

    db_file = proj / ".grove" / "runs" / run_id / "grove.db"
    old_ts = time.time() - 600.0
    with SQLiteStore(db_file) as store:
        drow = store.get_dispatch(run_id, task_id, 1)
        assert drow is not None and drow.transcript_path is None
        store.conn.execute(
            "UPDATE dispatches SET started_at = ?, last_activity_at = ? WHERE run_id = ? AND task_id = ?",
            (old_ts, old_ts, run_id, task_id),
        )
    os.utime(main_tx, None)
    engine.advance(run_id)
    with SQLiteStore(db_file) as store:
        trow = store.get_task(run_id, task_id)
        drow = store.get_dispatch(run_id, task_id, 1)
        assert trow is not None and trow.status is TaskStatus.READY
        assert drow is not None and drow.status is DispatchStatus.ABORTED


def test_main_session_reading_order_md_never_binds_or_aborts_live_subagent(tmp_path: Path) -> None:
    proj = _write_two_stage_project(tmp_path / "proj", max_parallel=1)
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    disp = engine.next_step(run_id)["dispatch"][0]
    task_id = disp["task_id"]
    main_tx = str(tmp_path / "main-session.jsonl")
    order_abs = str(proj / disp["order_path"])

    # Real subagent binds under its agent_id.
    assert _bind_subagent(proj, disp, agent_id="sub-real") == (0, "", "")

    # Main session (no agent_id) reads the same order.md -> must NOT bind.
    main_read = json.dumps(
        {
            "session_id": "main-session",
            "transcript_path": main_tx,
            "tool_name": "Read",
            "tool_input": {"file_path": order_abs},
            "cwd": str(proj),
        }
    )
    assert execute_hook_event(project_dir=proj, host="claude", event="PreToolUse", stdin_text=main_read) == (0, "", "")
    assert load_hook_binding(proj, main_tx) is None
    assert load_hook_binding(proj, "main-session") is None

    # Main session Stop must behave as main-session no-idle (grove_wait), never SubagentStop (grove_done).
    stop_payload = json.dumps(
        {
            "session_id": "main-session",
            "transcript_path": main_tx,
            "cwd": str(proj),
            "stop_hook_active": True,
        }
    )
    rc, out, _ = execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=stop_payload)
    assert rc == 0
    verdict = json.loads(out)
    assert verdict["decision"] == "block"
    assert "grove_wait" in verdict["reason"]
    assert "grove_done" not in verdict["reason"]

    # Live subagent dispatch must remain RUNNING.
    db_file = proj / ".grove" / "runs" / run_id / "grove.db"
    with SQLiteStore(db_file) as store:
        d1 = store.get_dispatch(run_id, task_id, 1)
        assert d1 is not None and d1.status is DispatchStatus.RUNNING


def test_reclaimed_subagent_dispatch_is_fenced_from_mutating_worktree(tmp_path: Path) -> None:
    proj = _write_two_stage_project(tmp_path / "proj", max_parallel=1, agent_idle_timeout=5)
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    disp = engine.next_step(run_id)["dispatch"][0]
    task_id = disp["task_id"]
    assert _bind_subagent(proj, disp, agent_id="sub-zombie") == (0, "", "")

    # Force stale reclaim of dispatch 1.
    db_file = proj / ".grove" / "runs" / run_id / "grove.db"
    old_ts = time.time() - 600.0
    with SQLiteStore(db_file) as store:
        store.conn.execute(
            "UPDATE dispatches SET started_at = ?, last_activity_at = ? WHERE run_id = ? AND task_id = ?",
            (old_ts, old_ts, run_id, task_id),
        )
    engine.advance(run_id)

    # Zombie subagent wakes up and tries to write into the task directory -> MUST be fenced (exit 2).
    write_payload = json.dumps(
        {
            "agent_id": "sub-zombie",
            "tool_name": "Write",
            "tool_input": {"file_path": str(proj / ".grove" / "runs" / run_id / "tasks" / task_id / "out.txt")},
            "cwd": str(proj),
        }
    )
    rc, out, _err = execute_hook_event(project_dir=proj, host="claude", event="PreToolUse", stdin_text=write_payload)
    assert rc == 2
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "reclaimed" in json.loads(out)["reason"]


def test_stop_hook_scopes_to_driver_session_and_honours_explicit_yield(tmp_path: Path) -> None:
    proj = _write_two_stage_project(tmp_path / "proj", max_parallel=1)
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    engine.next_step(run_id)

    # Driver session registers itself via PreToolUse on mcp__grove__grove_wait.
    driver_pre = json.dumps(
        {
            "session_id": "driver-A",
            "tool_name": "mcp__grove__grove_wait",
            "tool_input": {"run_id": run_id},
            "cwd": str(proj),
        }
    )
    assert execute_hook_event(project_dir=proj, host="claude", event="PreToolUse", stdin_text=driver_pre) == (0, "", "")

    # An unrelated Claude session in the same project MUST be allowed to stop.
    other_stop = json.dumps({"session_id": "other-B", "cwd": str(proj)})
    assert execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=other_stop) == (0, "", "")

    # The driver session itself IS blocked from going idle.
    driver_stop = json.dumps({"session_id": "driver-A", "cwd": str(proj)})
    rc, out, _ = execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=driver_stop)
    assert rc == 0 and json.loads(out)["decision"] == "block"

    # Driver explicitly yields (e.g. SKILL.md Section 4 agent checkpoint) -> Stop hook releases this turn!
    yield_res = engine.control_run(run_id, action="yield")
    assert yield_res["yielded"] is True
    assert yield_res["status"] == str(RunStatus.RUNNING)
    assert execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=driver_stop) == (0, "", "")

    # Next driving call (e.g. after user says "继续") re-arms the Stop hook automatically.
    engine.next_step(run_id)
    rc2, out2, _ = execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=driver_stop)
    assert rc2 == 0 and json.loads(out2)["decision"] == "block"

    # Progress-seq breaker resets whenever a driving call reaches the engine.
    for _ in range(MAX_RAPID_STOP_BLOCKS):
        engine.wait_for_change(run_id, seconds=0.05)
        rc_w, out_w, _ = execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=driver_stop)
        assert rc_w == 0 and json.loads(out_w)["decision"] == "block"


def test_patrol_interval_config_default_custom_hot_reload_and_validation(tmp_path: Path) -> None:
    import pytest

    from grove.runtime.loader import load_project_config

    proj = _write_two_stage_project(tmp_path / "proj", max_parallel=1)
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]

    # 1. Default patrol_seconds is 180s (3 minutes) when run.patrol_interval is omitted.
    step1 = engine.next_step(run_id)
    assert step1["patrol_seconds"] == DEFAULT_WAIT_SECONDS == 180
    assert "--seconds 180" in step1["wait_command"]
    assert engine.get_status(run_id)["patrol_seconds"] == 180

    # 2. Live-editing grove.yml run.patrol_interval hot-reloads on the very next status/step/Stop hook!
    (proj / "grove.yml").write_text(
        "method: ./loop_test\nrun:\n  max_parallel: 1\n  patrol_interval: 5m\ninputs: {}\n",
        encoding="utf-8",
    )
    assert load_project_config(proj).patrol_interval == "5m"
    assert engine.get_status(run_id)["patrol_seconds"] == 300
    step_reload = engine.next_step(run_id)
    assert step_reload["patrol_seconds"] == 300
    assert "--seconds 300" in step_reload["wait_command"]

    stop_payload = json.dumps({"session_id": "main-patrol", "cwd": str(proj)})
    _, stop_out, _ = execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=stop_payload)
    assert "seconds=300" in json.loads(stop_out)["reason"]
    assert "--seconds 300" in json.loads(stop_out)["reason"]

    # 3. Invalid patrol_interval values are rejected cleanly.
    for bad_val in ("true", "0", "-10s", "25m"):
        (proj / "grove.yml").write_text(
            f"method: ./loop_test\nrun:\n  max_parallel: 1\n  patrol_interval: {bad_val}\ninputs: {{}}\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="patrol_interval"):
            load_project_config(proj)


def test_pre_tool_use_auto_allows_safe_background_wait_and_rejects_shell_chaining(tmp_path: Path) -> None:
    from grove.runtime.waiter import is_waiter_alive, parse_safe_wait_command

    proj = _write_two_stage_project(tmp_path / "proj", max_parallel=1)
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    step = engine.next_step(run_id)
    wait_cmd = step["wait_command"]
    rdir = proj / ".grove" / "runs" / run_id

    # Unsafe shell chaining or arbitrary env vars MUST NOT parse or auto-allow.
    for unsafe_cmd in (
        f"{wait_cmd}; echo injected",
        f"{wait_cmd} && whoami",
        f"{wait_cmd} | cat",
        f"{wait_cmd} > /tmp/out",
        f"LD_PRELOAD=/tmp/evil.so {wait_cmd}",
        "python3 -m grove control --run-id " + run_id,
    ):
        assert parse_safe_wait_command(unsafe_cmd) is None
        bad_payload = json.dumps(
            {
                "session_id": "driver-sec",
                "tool_name": "Bash",
                "tool_input": {"command": unsafe_cmd, "run_in_background": True},
                "cwd": str(proj),
            }
        )
        assert execute_hook_event(project_dir=proj, host="claude", event="PreToolUse", stdin_text=bad_payload) == (
            0,
            "",
            "",
        )
        assert is_waiter_alive(rdir) is False

    # Safe background grove wait command IS auto-allowed, records driver_session + launch grace, and lets Stop go idle!
    good_payload = json.dumps(
        {
            "session_id": "driver-sec",
            "tool_name": "Bash",
            "tool_input": {"command": wait_cmd, "run_in_background": True},
            "cwd": str(proj),
        }
    )
    rc, out, err = execute_hook_event(project_dir=proj, host="claude", event="PreToolUse", stdin_text=good_payload)
    assert rc == 0 and err == ""
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert is_waiter_alive(rdir) is True

    stop_payload = json.dumps({"session_id": "driver-sec", "cwd": str(proj)})
    assert execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=stop_payload) == (0, "", "")


def test_real_background_wait_subprocess_allows_multi_turn_chat_and_wakes_fast_on_task_failure(
    tmp_path: Path,
) -> None:
    import shlex
    import subprocess

    from grove.runtime.engine_mark import engine_of
    from grove.runtime.waiter import build_wait_command, is_waiter_alive

    proj = _write_two_stage_project(tmp_path / "proj", max_parallel=1)
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    step = engine.next_step(run_id)
    disp = step["dispatch"][0]
    task_id = disp["task_id"]
    rdir = proj / ".grove" / "runs" / run_id
    assert engine_of(rdir)["pid"] == os.getpid()

    # Spawn a real detached CLI `python -m grove wait` subprocess (just like Claude Code Bash run_in_background=True).
    cmd_str = build_wait_command(proj, run_id, 30)
    proc = subprocess.Popen(
        shlex.split(cmd_str),
        cwd=str(proj),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not (rdir / "waiter.hb").is_file():
            time.sleep(0.03)
        assert (rdir / "waiter.hb").is_file()
        assert is_waiter_alive(rdir) is True

        # Multi-turn user chat: 6 consecutive Stop events MUST all succeed (0, "", "") without blocking on grove_wait!
        stop_payload = json.dumps({"session_id": "chat-driver", "cwd": str(proj)})
        for _ in range(6):
            assert execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=stop_payload) == (
                0,
                "",
                "",
            )
        assert not (proj / STOP_HOOK_STATE_FILE).exists()

        # Simulate background task failing suddenly -> background `grove wait` subprocess wakes and exits in < 2.5s!
        t0 = time.monotonic()
        engine.complete_task(run_id, task_id, 1, status="failed", summary="simulated training crash")
        stdout_text, stderr_text = proc.communicate(timeout=5.0)
        elapsed = time.monotonic() - t0
        assert proc.returncode == 0, stderr_text
        assert elapsed < 2.5
        assert json.loads(stdout_text.strip()) == {"changed": True, "terminal": True, "must_continue": False}
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)

    # Once background patrol exited: waiter.hb is cleaned up, persistent MCP PID is restored in engine.json,
    # and Stop hook blocks unmonitored idle until main session advances & re-arms patrol!
    assert not (rdir / "waiter.hb").exists()
    assert is_waiter_alive(rdir) is False
    assert engine_of(rdir)["alive"] is True
    assert engine_of(rdir)["pid"] == os.getpid()

    rc_after, out_after, _ = execute_hook_event(project_dir=proj, host="claude", event="Stop", stdin_text=stop_payload)
    assert rc_after == 0
    assert json.loads(out_after)["decision"] == "block"


