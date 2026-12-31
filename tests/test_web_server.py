"""The dashboard's HTTP server, its archive and its exporter (``grove.web``)."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from grove.runtime._contracts import WebExporterProtocol
from grove.web.archive import build_archive_bundle
from grove.web.export import WebExporter
from grove.web.files import open_db_readonly
from grove.web.server import create_server


def find_chrome() -> Path | None:
    """The Chrome executable to drive: ``GROVE_TEST_CHROME``, else the usual install locations.

    Same detection as ``tests/test_ui_layout_dom.py::find_chrome``; the old hardcoded
    ``/usr/bin/google-chrome`` check skipped this test on Windows where Chrome is present.
    """
    from_env = os.environ.get("GROVE_TEST_CHROME", "").strip()
    if from_env:
        return Path(from_env).expanduser()
    candidates = [
        Path("/usr/bin/google-chrome"),
        Path("/usr/bin/google-chrome-stable"),
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    ]
    for env_var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(env_var, "").strip()
        if base:
            candidates.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


CHROME_EXECUTABLE = find_chrome()

# Captured at import (collection) time, before the private-home fixture of conftest points
# USERPROFILE/HOME at a per-test sandbox.
_REAL_HOME = {name: os.environ.get(name, "") for name in ("USERPROFILE", "HOME")}


def browser_env() -> dict[str, str]:
    """Environment for the browser process alone.

    Chrome refuses to start for remote debugging while USERPROFILE/HOME do not name the real home
    ("DevTools remote debugging requires a non-default data directory"). The test process keeps its
    sandbox; only the browser is started with the real values.
    """
    return {**os.environ, **{name: value for name, value in _REAL_HOME.items() if value}}


def _init_sqlite_run_db(
    db_path: Path,
    *,
    run_id: str,
    project_dir: Path,
    method_name: str = "demo_method",
    status: str = "running",
    goal: str = "Minimize latency under strict memory cap without breaking accuracy invariants",
    budget: dict[str, Any] | None = None,
    with_failed_task: bool = True,
    head_commit: str | None = None,
    base_commit: str | None = None,
    patch_path: Path | None = None,
    log_path: Path | None = None,
) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE runs (
                run_id TEXT PRIMARY KEY,
                method_name TEXT NOT NULL,
                method_dir TEXT NOT NULL,
                project_dir TEXT NOT NULL,
                status TEXT NOT NULL,
                seed INTEGER NOT NULL,
                config_json TEXT NOT NULL DEFAULT '{}',
                state_json TEXT NOT NULL DEFAULT '{}',
                event_cursor INTEGER NOT NULL DEFAULT 0,
                headline TEXT NOT NULL DEFAULT '',
                pending_headline TEXT,
                finish_reason TEXT,
                finish_summary TEXT,
                attention_message TEXT,
                root_commit TEXT,
                dashboard_url TEXT,
                waiter_lease_until REAL,
                wall_seconds REAL NOT NULL DEFAULT 0.0,
                active_seconds REAL NOT NULL DEFAULT 0.0,
                agent_seconds REAL NOT NULL DEFAULT 0.0,
                resource_seconds_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL DEFAULT 0.0,
                updated_at REAL NOT NULL DEFAULT 0.0,
                finished_at REAL
            );
            CREATE TABLE events (
                seq INTEGER PRIMARY KEY,
                run_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}',
                task_id TEXT,
                delivered INTEGER NOT NULL DEFAULT 1,
                created_at REAL NOT NULL DEFAULT 0.0,
                delivered_at REAL,
                idempotency_key TEXT,
                checkpoint_state_json TEXT
            );
            CREATE TABLE tasks (
                task_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                role TEXT,
                tag TEXT,
                brief TEXT NOT NULL DEFAULT '',
                deliverables_json TEXT NOT NULL DEFAULT '[]',
                argv_json TEXT,
                cwd_spec TEXT,
                workdir_json TEXT,
                resources_json TEXT NOT NULL DEFAULT '{}',
                watch_json TEXT,
                env_json TEXT NOT NULL DEFAULT '{}',
                meta_json TEXT NOT NULL DEFAULT '{}',
                timeout_seconds REAL,
                dispatch_count INTEGER NOT NULL DEFAULT 0,
                retry_count INTEGER NOT NULL DEFAULT 0,
                parent_task_id TEXT,
                ref_task_ids_json TEXT NOT NULL DEFAULT '[]',
                worktree_path TEXT,
                base_commit TEXT,
                head_commit TEXT,
                diff_stat TEXT,
                patch_path TEXT,
                summary TEXT NOT NULL DEFAULT '',
                output_json TEXT NOT NULL DEFAULT '{}',
                error_reason TEXT,
                error_message TEXT,
                matched_line TEXT,
                exit_code INTEGER,
                log_path TEXT,
                created_event_seq INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL DEFAULT 0.0,
                started_at REAL,
                finished_at REAL
            );
            CREATE TABLE dispatches (
                run_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                dispatch INTEGER NOT NULL,
                status TEXT NOT NULL,
                order_path TEXT NOT NULL,
                agent_session_id TEXT,
                summary TEXT NOT NULL DEFAULT '',
                error_reason TEXT,
                error_message TEXT,
                started_at REAL NOT NULL DEFAULT 0.0,
                finished_at REAL,
                duration_seconds REAL,
                PRIMARY KEY (run_id, task_id, dispatch)
            );
            CREATE TABLE jobs (
                job_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                status TEXT NOT NULL,
                argv_json TEXT NOT NULL,
                cwd TEXT NOT NULL,
                origin TEXT NOT NULL DEFAULT 'script',
                env_json TEXT NOT NULL DEFAULT '{}',
                watch_json TEXT,
                resources_json TEXT NOT NULL DEFAULT '{}',
                pid INTEGER,
                pgid INTEGER,
                proc_create_time REAL,
                log_path TEXT NOT NULL DEFAULT '',
                hb_path TEXT NOT NULL DEFAULT '',
                exit_path TEXT NOT NULL DEFAULT '',
                output_json_path TEXT NOT NULL DEFAULT '',
                last_offset INTEGER NOT NULL DEFAULT 0,
                exit_code INTEGER,
                term_reason TEXT,
                matched_line TEXT,
                output_json TEXT NOT NULL DEFAULT '{}',
                timeout_seconds REAL,
                started_at REAL NOT NULL DEFAULT 0.0,
                heartbeat_at REAL,
                finished_at REAL
            );
            CREATE TABLE leases (
                lease_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                pool_name TEXT NOT NULL,
                token TEXT NOT NULL,
                holder_kind TEXT NOT NULL,
                holder_id TEXT NOT NULL,
                acquired_at REAL NOT NULL DEFAULT 0.0,
                expires_at REAL,
                released_at REAL
            );
            """
        )

        cfg: dict[str, Any] = {
            "method": method_name,
            "inputs": {"goal": goal},
            "run": {"max_parallel": 2},
        }
        if budget is not None:
            cfg["run"]["budget"] = budget

        conn.execute(
            """
            INSERT INTO runs (
                run_id, method_name, method_dir, project_dir, status, seed,
                config_json, state_json, event_cursor, headline,
                finish_reason, finish_summary,
                wall_seconds, active_seconds, agent_seconds, resource_seconds_json,
                created_at, updated_at, finished_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                method_name,
                str(project_dir / "methods" / method_name),
                str(project_dir),
                status,
                42,
                json.dumps(cfg, ensure_ascii=False),
                json.dumps({"round": 2}, ensure_ascii=False),
                4,
                "Round 2 active",
                "completed" if status == "finished" else None,
                "达标完成" if status == "finished" else None,
                180.0,
                125.0,
                45.0,
                json.dumps({"compute_slot": 240.0}),
                1700000000.0,
                1700000180.0,
                1700000180.0 if status == "finished" else None,
            ),
        )

        task_dir_1 = db_path.parent / "tasks" / "t-0001"
        task_dir_1.mkdir(parents=True, exist_ok=True)
        order_1 = task_dir_1 / "order.md"
        order_1.write_text("# 工单 t-0001\n请优化核心模块并输出 result.json。\n", encoding="utf-8")
        (task_dir_1 / "orders").mkdir(exist_ok=True)
        (task_dir_1 / "orders" / "dispatch-1.md").write_text("# 派发 #1\n首次尝试\n", encoding="utf-8")
        (task_dir_1 / "orders" / "dispatch-2.md").write_text("# 派发 #2\n重试成功\n", encoding="utf-8")
        (task_dir_1 / "result.json").write_text(json.dumps({"score": 0.965}), encoding="utf-8")

        conn.execute(
            """
            INSERT INTO tasks (
                task_id, run_id, name, kind, status, role, tag, brief,
                deliverables_json, meta_json, dispatch_count,
                base_commit, head_commit, diff_stat, patch_path,
                summary, output_json, log_path, created_at, started_at, finished_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "t-0001",
                run_id,
                "implement",
                "agent",
                "done",
                "worker",
                "planned",
                "Implement candidate c1",
                json.dumps(["result.json"]),
                json.dumps({"cand": "c1"}),
                2,
                base_commit,
                head_commit,
                "1 file changed, 2 insertions(+), 1 deletion(-)" if head_commit else None,
                str(patch_path) if patch_path else None,
                "Implemented fast solver for c1",
                json.dumps({"score": 0.965}),
                str(log_path) if log_path else None,
                1700000010.0,
                1700000012.0,
                1700000060.0,
            ),
        )

        conn.execute(
            """
            INSERT INTO dispatches (
                run_id, task_id, dispatch, status, order_path, summary,
                error_reason, error_message, started_at, finished_at, duration_seconds
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                "t-0001",
                1,
                "aborted",
                str(task_dir_1 / "orders" / "dispatch-1.md"),
                "",
                "agent_aborted",
                "Exited before done",
                1700000012.0,
                1700000030.0,
                18.0,
            ),
        )
        conn.execute(
            """
            INSERT INTO dispatches (
                run_id, task_id, dispatch, status, order_path, summary,
                started_at, finished_at, duration_seconds
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                "t-0001",
                2,
                "ok",
                str(order_1),
                "Implemented fast solver for c1",
                1700000031.0,
                1700000060.0,
                29.0,
            ),
        )

        if status == "running":
            conn.execute(
                """
                INSERT INTO tasks (
                    task_id, run_id, name, kind, status, role, meta_json,
                    dispatch_count, summary, created_at, started_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "t-0002",
                    run_id,
                    "implement",
                    "agent",
                    "running",
                    "worker",
                    json.dumps({"cand": "c2"}),
                    1,
                    "",
                    1700000065.0,
                    1700000066.0,
                ),
            )
            conn.execute(
                """
                INSERT INTO tasks (
                    task_id, run_id, name, kind, status, role, meta_json,
                    dispatch_count, summary, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "t-0003",
                    run_id,
                    "verify",
                    "script",
                    "ready",
                    None,
                    json.dumps({"cand": "c2"}),
                    0,
                    "",
                    1700000070.0,
                ),
            )

        if with_failed_task:
            conn.execute(
                """
                INSERT INTO tasks (
                    task_id, run_id, name, kind, status, error_reason, error_message,
                    matched_line, exit_code, created_at, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "t-0004",
                    run_id,
                    "evaluate",
                    "script",
                    "failed",
                    "matched_abort",
                    "Aborted on divergence pattern",
                    "ERROR: numerical divergence at step 7",
                    -9,
                    1700000080.0,
                    1700000081.0,
                    1700000090.0,
                ),
            )

        conn.executemany(
            """
            INSERT INTO events (seq, run_id, kind, payload_json, task_id, delivered, created_at, delivered_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (1, run_id, "started", "{}", None, 1, 1700000000.0, 1700000000.1),
                (
                    2,
                    run_id,
                    "task_done",
                    '{"summary":"Implemented fast solver"}',
                    "t-0001",
                    1,
                    1700000060.0,
                    1700000060.1,
                ),
                (
                    3,
                    run_id,
                    "task_failed",
                    '{"reason":"matched_abort","message":"Aborted on divergence pattern"}',
                    "t-0004",
                    1,
                    1700000090.0,
                    1700000090.1,
                ),
                (4, run_id, "note", '{"text":"Try vectorized block size 64"}', None, 0, 1700000120.0, None),
            ],
        )
        conn.commit()
    finally:
        conn.close()


def _fetch_json(url: str) -> dict[str, Any]:
    with urllib.request.urlopen(url, timeout=5.0) as resp:
        assert resp.status == 200
        return json.loads(resp.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# 1. Read-Only SQLite Mode & Hermetic Multi-Project Discovery
# ---------------------------------------------------------------------------


class TestReadOnlySqliteAndMultiProjectServer:
    def test_open_db_readonly_forbids_writes_and_missing_creation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
        missing_db = tmp_path / "does_not_exist.db"
        with pytest.raises(sqlite3.OperationalError):
            open_db_readonly(missing_db)
        assert not missing_db.exists()

        real_db = tmp_path / "proj" / ".grove" / "runs" / "r-1" / "grove.db"
        _init_sqlite_run_db(real_db, run_id="r-1", project_dir=tmp_path / "proj")

        ro_conn = open_db_readonly(real_db)
        try:
            row = ro_conn.execute("SELECT run_id, status FROM runs").fetchone()
            assert row["run_id"] == "r-1"
            with pytest.raises(sqlite3.OperationalError, match=r"(?i)readonly"):
                ro_conn.execute("UPDATE runs SET status = 'stopped'")
        finally:
            ro_conn.close()

    def test_multi_project_discovery_endpoints_git_ref_diff_and_logs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        grove_home = tmp_path / "grove_home"
        monkeypatch.setenv("GROVE_HOME", str(grove_home))
        (grove_home / "projects").mkdir(parents=True)

        # Project A: finished run (no pinned stats -> fallback to done count & empty best)
        proj_a = tmp_path / "alpha_proj"
        run_a_dir = proj_a / ".grove" / "runs" / "r-alpha"
        _init_sqlite_run_db(run_a_dir / "grove.db", run_id="r-alpha", project_dir=proj_a, status="finished")
        (grove_home / "projects" / "alpha.json").write_text(
            json.dumps(
                {
                    "project_name": "alpha_proj",
                    "project_dir": str(proj_a),
                    "updated_at": 1700000180.0,
                    "latest_run_id": "r-alpha",
                }
            ),
            encoding="utf-8",
        )

        # Project B: active git repo with permanent refs/grove/<run_id>/<task_id>, pruned worktree,
        # 100-line log, and views.json
        proj_b = tmp_path / "beta_repo"
        proj_b.mkdir(parents=True)
        git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        subprocess.run(["git", "init"], cwd=proj_b, env=git_env, check=True, capture_output=True)
        (proj_b / "solver.py").write_text("SCALE = 1\ndef solve(x):\n    return x * SCALE\n", encoding="utf-8")
        subprocess.run(["git", "add", "solver.py"], cwd=proj_b, env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "base"], cwd=proj_b, env=git_env, check=True, capture_output=True)
        base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=proj_b, text=True).strip()

        # Simulate worktree commit onto refs/grove/r-beta/t-0001, then prune worktree!
        wt_dir = proj_b / ".grove" / "wt" / "r-beta" / "t-0001"
        subprocess.run(
            ["git", "worktree", "add", "--detach", str(wt_dir), base_sha],
            cwd=proj_b,
            env=git_env,
            check=True,
            capture_output=True,
        )
        (wt_dir / "solver.py").write_text(
            "SCALE = 8\nOFFSET = 2\ndef solve(x):\n    return x * SCALE + OFFSET\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "solver.py"], cwd=wt_dir, env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "c1 snapshot"], cwd=wt_dir, env=git_env, check=True, capture_output=True)
        head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=wt_dir, text=True).strip()
        subprocess.run(
            ["git", "update-ref", "refs/grove/r-beta/t-0001", head_sha],
            cwd=proj_b,
            env=git_env,
            check=True,
            capture_output=True,
        )
        patch_text = subprocess.check_output(["git", "diff", base_sha, head_sha], cwd=proj_b, text=True)
        # Prune worktree directory completely to prove server reads from patch.diff & refs/grove/*
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(wt_dir)],
            cwd=proj_b,
            env=git_env,
            check=True,
            capture_output=True,
        )
        assert not wt_dir.exists()

        run_b_dir = proj_b / ".grove" / "runs" / "r-beta"
        patch_file = run_b_dir / "tasks" / "t-0001" / "patch.diff"
        patch_file.parent.mkdir(parents=True, exist_ok=True)
        patch_file.write_text(patch_text, encoding="utf-8")

        log_file = run_b_dir / "jobs" / "j-0001.log"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text("".join(f"line-{idx:03d}: ok\n" for idx in range(1, 101)), encoding="utf-8")

        _init_sqlite_run_db(
            run_b_dir / "grove.db",
            run_id="r-beta",
            project_dir=proj_b,
            status="running",
            base_commit=base_sha,
            head_commit=head_sha,
            patch_path=patch_file,
            log_path=log_file,
        )

        # Write views.json with pinned stats, lineage, progress, table, markdown, AND one malformed panel
        panels = [
            {
                "id": "b-stats",
                "type": "stats",
                "span": 2,
                "data": {
                    "items": [
                        {"id": "best_val", "value": "0.9650", "caption": "当前最优", "compare": "c1", "pin": True},
                        {"id": "progress_cnt", "value": "1/10", "caption": "完成进度", "pin": True},
                    ]
                },
            },
            {
                "id": "b-lineage",
                "type": "lineage",
                "title": "候选树",
                "data": {
                    "lanes": [{"id": "l1", "label": "主干"}],
                    "best": "c1",
                    "nodes": [
                        {
                            "id": "start",
                            "label": "起点",
                            "name": "起点：还没改过的初始代码",
                            "gen": 0,
                            "lane": "l1",
                            "parent": None,
                            "quality": None,
                            "state": "done",
                            "clickable": False,
                        },
                        {
                            "id": "c1",
                            "label": "c1",
                            "gen": 1,
                            "lane": "l1",
                            "parent": "start",
                            "quality": 1.0,
                            "state": "done",
                            "ref": {"meta": {"cand": "c1"}},
                        },
                        {
                            "id": "c2",
                            "label": "c2",
                            "gen": 2,
                            "lane": "l1",
                            "parent": "c1",
                            "quality": None,
                            "state": "running",
                            "ref": {"meta": {"cand": "c2"}},
                        },
                    ],
                },
            },
            {
                "id": "b-prog",
                "type": "progress",
                "title": "主指标曲线",
                "span": 2,
                "data": {
                    "x": {"label": "次数", "kind": "index"},
                    # ``metric`` names what the axis measures: the run's baseline for it is drawn as a line
                    "y": {"label": "得分", "direction": "max", "metric": "score"},
                    "series": [{"id": "best", "name": "最优", "role": "primary", "points": [[0, 0.80], [1, 0.965]]}],
                    "attempts": [[0, 0.80], [1, 0.965]],
                },
            },
            {
                "id": "b-table",
                "type": "table",
                "title": "候选排行榜",
                "data": {"columns": ["候选", "得分"], "highlight": 1, "rows": [["c1", "0.9650"]]},
            },
            {
                "id": "b-notes",
                "type": "markdown",
                "title": "经验归纳",
                "data": {"text": "### 关键发现\n- 提高块系数 `SCALE = 8` 显著改善吞吐。"},
            },
            # Malformed panel: extra unknown envelope key -> must be non-fatally dropped & surfaced as warning
            {
                "id": "b-malformed",
                "type": "progress",
                "illegal_envelope_field": True,
                "data": {},
            },
        ]
        (run_b_dir / "views.json").write_text(json.dumps(panels, ensure_ascii=False), encoding="utf-8")
        # What the method measured before changing anything: the baseline every candidate is read against
        (run_b_dir / "baseline.json").write_text(
            json.dumps(
                {
                    "label": "基线：未改动的代码",
                    "metrics": {"score": {"value": 0.8, "unit": None}},
                    "task_id": None,
                    "at": 1.0,
                }
            ),
            encoding="utf-8",
        )
        # A third dispatch whose order file is nowhere on disk: its order text and HTML stay empty
        extra_conn = sqlite3.connect(str(run_b_dir / "grove.db"))
        try:
            extra_conn.execute(
                "INSERT INTO dispatches (run_id, task_id, dispatch, status, order_path, summary,"
                " started_at, finished_at, duration_seconds) VALUES (?, ?, ?, 'ok', '', 'no order file',"
                " 1700000070.0, 1700000080.0, 10.0)",
                ("r-beta", "t-0001", 3),
            )
            extra_conn.commit()
        finally:
            extra_conn.close()
        (grove_home / "projects" / "beta.json").write_text(
            json.dumps(
                {
                    "project_name": "beta_repo",
                    "project_dir": str(proj_b),
                    "updated_at": 1700000200.0,
                    "latest_run_id": "r-beta",
                }
            ),
            encoding="utf-8",
        )

        srv = create_server(project_dir=proj_b, host="127.0.0.1", port=0)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            base_url = srv.url

            # 1. Health & Static fonts
            health = _fetch_json(f"{base_url}/api/health")
            assert health["ok"] is True
            assert health["grove_home"] == str(grove_home.resolve())

            for font_file in ("Inter.woff2", "SpaceGrotesk.woff2", "JetBrainsMono.woff2"):
                with urllib.request.urlopen(f"{base_url}/static/fonts/{font_file}", timeout=5.0) as f_resp:
                    assert f_resp.status == 200
                    assert len(f_resp.read()) > 10000

            with urllib.request.urlopen(f"{base_url}/", timeout=5.0) as html_resp:
                shell_html = html_resp.read().decode("utf-8")
                assert "Grove" in shell_html

            # Static traversal blocked
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(f"{base_url}/static/../../pyproject.toml", timeout=5.0)
            assert exc_info.value.code in (400, 403, 404)

            # 2. Multi-project Home table: running run (r-beta) sorted BEFORE finished run (r-alpha)
            projects_data = _fetch_json(f"{base_url}/api/projects")
            runs_list = projects_data["runs"]
            assert [r["run_id"] for r in runs_list] == ["r-beta", "r-alpha"]
            assert runs_list[0]["best_text"] == "0.9650"
            # An older progress item that says 「1/10」 is read in the method's own units, with air around the slash
            assert runs_list[0]["progress_text"] == "1 / 10"
            assert runs_list[1]["best_text"] == ""
            # Nothing of the method's own says how far this run is: not a task count, but 「尚无进展」
            assert runs_list[1]["progress_text"] == "尚无进展" and runs_list[1]["progress"] is None

            # 3. Single run endpoint: natural status sentence, unset budget -> 不限, dropped panel warning
            run_b = _fetch_json(f"{base_url}/api/run?run_id=r-beta")
            assert "运行中：" in run_b["status_sentence"]
            assert "1 个任务在跑" in run_b["status_sentence"]
            assert "1 个排队中" in run_b["status_sentence"]  # the same word the task chips use
            assert run_b["budget"]["unset"] is True
            assert len(run_b["dropped_panel_issues"]) == 1
            assert run_b["dropped_panel_issues"][0]["panel_id"] == "b-malformed"
            assert run_b["process_canvas"]["kind"] == "lineage"
            # The start node is no candidate: it is not counted in the "现在在哪" line and not on the strip
            canvas = run_b["process_canvas"]
            assert canvas["now_label"] == "已完成 1 个节点 · 1 个进行中 · 当前最优 c1"
            assert [item["label"] for item in run_b["process_strip"]] == ["c1", "c2"]
            assert len(run_b["chart_panels"]) == 2  # b-stats + b-prog
            assert len(run_b["table_panels"]) == 1  # b-table
            assert len(run_b["overview_markdown"]) == 1  # b-notes
            # The run's baseline comes with the run, and is drawn on the chart whose axis names its metric
            assert run_b["baseline"]["label"] == "基线：未改动的代码"
            assert run_b["baseline"]["metrics"] == {"score": {"value": 0.8, "unit": None}}
            progress_card = next(card for card in run_b["chart_panels"] if "主指标曲线" in card)
            assert 'data-role="baseline"' in progress_card and "基线：未改动的代码 0.8" in progress_card
            # A run without a baseline says so
            assert _fetch_json(f"{base_url}/api/run?run_id=r-alpha")["baseline"] is None

            # Run A has no steps/lineage panel -> falls back to Task Strip grouped by task.name
            run_a = _fetch_json(f"{base_url}/api/run?run_id=r-alpha")
            assert run_a["process_canvas"]["kind"] == "task_strip"

            # 4. Task Inspector endpoint: dispatch history, order.md, deliverables, last-40-line log tail
            task_detail = _fetch_json(f"{base_url}/api/task?run_id=r-beta&task_id=t-0001")
            assert len(task_detail["dispatches"]) == 3
            assert "工单 t-0001" in task_detail["order_md"]
            # Every dispatch carries the text of its order; a dispatch without an order has none. The page sets
            # an order out itself, with the same Markdown engine as the agents' messages
            for disp in task_detail["dispatches"][:2]:
                assert "# 派发 #" in disp["order_md"]
            assert task_detail["dispatches"][2]["order_md"] == ""
            assert "order_html" not in task_detail["dispatches"][0]
            assert any(d["path"] == "result.json" for d in task_detail["deliverables"])
            tail_lines = task_detail["log_tail"].strip().splitlines()
            assert len(tail_lines) == 40
            assert tail_lines[0].startswith("line-061:")
            assert tail_lines[-1].startswith("line-100:")
            assert task_detail["has_more_log"] is True

            # Full job log endpoint ("看全部")
            full_log = _fetch_json(f"{base_url}/api/job-log?run_id=r-beta&task_id=t-0001")
            assert full_log["total_lines"] == 100
            assert "line-001: ok" in full_log["log"]

            # 5. The diff comes with the task, parsed; a full file survives .grove/wt/ pruning via refs/grove/*
            assert [f["path"] for f in task_detail["parsed_diff"]] == ["solver.py"]
            assert task_detail["parsed_diff"][0]["additions"] >= 2

            encoded_path = urllib.parse.quote("solver.py")
            file_payload = _fetch_json(f"{base_url}/api/file?run_id=r-beta&task_id=t-0001&path={encoded_path}")
            assert "SCALE = 8" in file_payload["content"]
            assert "OFFSET = 2" in file_payload["content"]

            # Path traversal on /api/file rejected
            bad_path = urllib.parse.quote("../outside.py")
            with pytest.raises(urllib.error.HTTPError) as file_exc:
                urllib.request.urlopen(f"{base_url}/api/file?run_id=r-beta&task_id=t-0001&path={bad_path}", timeout=5.0)
            assert file_exc.value.code == 400
        finally:
            srv.shutdown()
            srv.server_close()

    def test_archive_download_endpoint(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """What the top bar's download asks for: the single-file page of a run, sent as a file named after it."""
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
        proj = tmp_path / "gamma_proj"
        run_dir = proj / ".grove" / "runs" / "r-gamma"
        _init_sqlite_run_db(run_dir / "grove.db", run_id="r-gamma", project_dir=proj, status="finished")

        srv = create_server(project_dir=proj, host="127.0.0.1", port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(f"{srv.url}/api/archive?run_id=r-gamma", timeout=15.0) as resp:
                assert resp.status == 200
                assert resp.headers["Content-Type"] == "text/html; charset=utf-8"
                assert resp.headers["Content-Disposition"] == 'attachment; filename="grove-r-gamma.html"'
                page = resp.read().decode("utf-8")
            # The page stands alone: its fonts are inside, and it carries the run's data and its name
            assert page.lower().startswith("<!doctype html>")
            assert "data:font/woff2;base64," in page
            assert "grove-archive-data" in page
            assert "r-gamma" in page

            # A run that does not exist is a readable 404, not a download of an error page
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(f"{srv.url}/api/archive?run_id=no-such-run", timeout=5.0)
            assert exc_info.value.code == 404
        finally:
            srv.shutdown()
            srv.server_close()

    def test_archive_is_built_once_however_many_ask_and_kept_while_the_run_does_not_change(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Five who ask for a run's archive at once wait for one build. Asked again while the run is as it was,
        the page built before is sent; a run that changed since is read again."""
        from grove.web import archives

        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
        proj = tmp_path / "delta_proj"
        run_dir = proj / ".grove" / "runs" / "r-delta"
        _init_sqlite_run_db(run_dir / "grove.db", run_id="r-delta", project_dir=proj, status="finished")
        builds: list[int] = []
        read_bundle = archives.build_archive_bundle

        def slow_bundle(*args: Any, **kwargs: Any) -> Any:
            builds.append(1)
            time.sleep(0.3)
            return read_bundle(*args, **kwargs)

        monkeypatch.setattr(archives, "build_archive_bundle", slow_bundle)
        srv = create_server(project_dir=proj, host="127.0.0.1", port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        pages: list[bytes] = []

        def ask() -> None:
            with urllib.request.urlopen(f"{srv.url}/api/archive?run_id=r-delta", timeout=15.0) as resp:
                assert resp.status == 200
                pages.append(resp.read())

        def status() -> dict[str, Any]:
            with urllib.request.urlopen(f"{srv.url}/api/archive-build?run_id=r-delta", timeout=5.0) as resp:
                return json.load(resp)

        try:
            askers = [threading.Thread(target=ask) for _ in range(5)]
            for asker in askers:
                asker.start()
            for asker in askers:
                asker.join(timeout=15.0)
            assert len(pages) == 5
            assert len(set(pages)) == 1
            assert len(builds) == 1

            # The build is told of: that it is done, how many tasks it read, how big the page is
            done = status()
            assert done["state"] == "ready"
            assert done["run_id"] == "r-delta"
            assert done["done"] == done["total"] >= 1
            assert done["bytes"] == len(pages[0])

            # Asked for again, the run as it was: the page built before
            ask()
            assert len(builds) == 1
            assert pages[-1] == pages[0]

            # A file of the run changed since: read again
            (run_dir / "views.json").write_text("{}", encoding="utf-8")
            ask()
            assert len(builds) == 2
        finally:
            srv.shutdown()
            srv.server_close()

    def test_archive_build_says_how_far_along_it_is_and_is_started_by_whoever_asks_first(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``/api/archive-build`` answers at once: the build under way, then how many of the run's tasks are read,
        then that the page is there. Many who ask meanwhile start no second build."""
        from grove.web import archives

        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
        proj = tmp_path / "epsilon_proj"
        run_dir = proj / ".grove" / "runs" / "r-epsilon"
        _init_sqlite_run_db(run_dir / "grove.db", run_id="r-epsilon", project_dir=proj, status="finished")
        read_bundle = archives.build_archive_bundle
        builds: list[int] = []

        def slow_bundle(*args: Any, **kwargs: Any) -> Any:
            builds.append(1)
            time.sleep(0.5)
            return read_bundle(*args, **kwargs)

        monkeypatch.setattr(archives, "build_archive_bundle", slow_bundle)
        srv = create_server(project_dir=proj, host="127.0.0.1", port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def status() -> dict[str, Any]:
            with urllib.request.urlopen(f"{srv.url}/api/archive-build?run_id=r-epsilon", timeout=5.0) as resp:
                return json.load(resp)

        try:
            # The page asks first: the build starts with that ask, and the first answer already says so
            first = status()
            assert first["state"] == "building"
            assert first["elapsed"] >= 0.0
            assert srv.archive_builds.building() >= 1
            waiter = threading.Thread(target=status)
            waiter.start()
            under_way = [status() for _ in range(4)]
            waiter.join(timeout=10.0)
            assert all(asked["state"] == "building" and asked["run_id"] == "r-epsilon" for asked in under_way)
            # However many asked, one build; once it has read the tasks, it says how many
            deadline = time.monotonic() + 10.0
            while status()["state"] == "building":
                assert time.monotonic() < deadline, "the build did not end"
                time.sleep(0.05)
            done = status()
            assert done["done"] == done["total"] >= 1
            assert done["bytes"] > 0
            assert len(builds) == 1
            assert srv.archive_builds.building() == 0
        finally:
            srv.shutdown()
            srv.server_close()

    def test_archive_that_cannot_be_built_says_so(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A build that fails is a readable 500 for whoever asks for the download, a failed state for whoever asks
        how far along it is; the cause is in the daemon's output, and the next ask builds again."""
        from grove.web import archives
        from grove.web.server import _INTERNAL_ERROR

        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
        proj = tmp_path / "zeta_proj"
        run_dir = proj / ".grove" / "runs" / "r-zeta"
        _init_sqlite_run_db(run_dir / "grove.db", run_id="r-zeta", project_dir=proj, status="finished")
        read_bundle = archives.build_archive_bundle
        broken = True

        def maybe_broken(*args: Any, **kwargs: Any) -> Any:
            if broken:
                raise OSError("the run's files are gone")
            return read_bundle(*args, **kwargs)

        monkeypatch.setattr(archives, "build_archive_bundle", maybe_broken)
        srv = create_server(project_dir=proj, host="127.0.0.1", port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(f"{srv.url}/api/archive?run_id=r-zeta", timeout=15.0)
            assert exc_info.value.code == 500
            body = json.loads(exc_info.value.read().decode("utf-8"))
            assert body["error"] == _INTERNAL_ERROR
            assert body["state"] == "failed"
            with urllib.request.urlopen(f"{srv.url}/api/archive-build?run_id=r-zeta", timeout=5.0) as resp:
                assert json.load(resp)["state"] == "failed"
            # The cause went to the daemon's output
            captured = capsys.readouterr()
            assert "the run's files are gone" in captured.err

            # Asked again as the page's poll does, it is still the failure that is told: nothing is built again
            # and again behind the person's back
            with urllib.request.urlopen(f"{srv.url}/api/archive-build?run_id=r-zeta", timeout=5.0) as resp:
                assert json.load(resp)["state"] == "failed"

            # The control clicked again asks with a retry: built anew, and this time there is a page
            broken = False
            with urllib.request.urlopen(f"{srv.url}/api/archive-build?run_id=r-zeta&retry=1", timeout=15.0) as resp:
                assert json.load(resp)["state"] in ("building", "ready")
            with urllib.request.urlopen(f"{srv.url}/api/archive?run_id=r-zeta", timeout=15.0) as resp:
                assert resp.status == 200
                assert b"grove-archive-data" in resp.read()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_archive_read_many_tasks_at_a_time_is_the_archive_read_one_at_a_time(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The bundle built with the tasks read at once is the one built one task at a time, task for task; the
        progress is told from 0 to the number of tasks."""
        from grove.web import archive

        proj = tmp_path / "eta_proj"
        run_dir = proj / ".grove" / "runs" / "r-eta"
        _init_sqlite_run_db(run_dir / "grove.db", run_id="r-eta", project_dir=proj, status="finished")

        def bundle_built() -> str:
            _, bundle = build_archive_bundle(run_dir)
            bundle.pop("generated_at")
            return json.dumps(bundle, ensure_ascii=False, sort_keys=True)

        monkeypatch.setattr(archive, "ARCHIVE_READ_WORKERS", 1)
        one_at_a_time = bundle_built()
        monkeypatch.setattr(archive, "ARCHIVE_READ_WORKERS", 8)
        told: list[tuple[int, int]] = []
        _, bundle = build_archive_bundle(run_dir, progress=lambda done, total: told.append((done, total)))
        bundle.pop("generated_at")
        assert json.dumps(bundle, ensure_ascii=False, sort_keys=True) == one_at_a_time
        total = len(bundle["run"]["all_tasks"])
        assert told[0] == (0, total)
        assert told[-1] == (total, total)
        assert [done for done, _ in told] == sorted(done for done, _ in told)
        assert len(told) == total + 1

    def test_file_patch_work_and_run_doc_download_endpoints(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, require_symlink_privilege: None
    ) -> None:
        """Raw attachment downloads work for task deliverables, Git snapshots, unified patches, shared work files,
        and run input documents while enforcing symlink (403) and path-traversal (400) boundaries."""
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
        proj = tmp_path / "dl_proj"
        proj.mkdir(parents=True, exist_ok=True)
        git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        subprocess.run(["git", "init"], cwd=proj, env=git_env, check=True, capture_output=True)
        (proj / "solver.py").write_text("SCALE = 1\n", encoding="utf-8")
        (proj / "README.md").write_text("# Repo README\n", encoding="utf-8")
        subprocess.run(["git", "add", "solver.py", "README.md"], cwd=proj, env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "base"], cwd=proj, env=git_env, check=True, capture_output=True)
        base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=proj, text=True).strip()

        wt_dir = proj / ".grove" / "wt" / "r-dl" / "t-0001"
        subprocess.run(
            ["git", "worktree", "add", "--detach", str(wt_dir), base_sha],
            cwd=proj,
            env=git_env,
            check=True,
            capture_output=True,
        )
        (wt_dir / "solver.py").write_text("SCALE = 16\n", encoding="utf-8")
        raw_weights = b"\x89BIN\x00\xff\x10\x42"
        (wt_dir / "weights.bin").write_bytes(raw_weights)
        subprocess.run(
            ["git", "add", "solver.py", "weights.bin"], cwd=wt_dir, env=git_env, check=True, capture_output=True
        )
        subprocess.run(
            ["git", "commit", "-m", "agent commit"], cwd=wt_dir, env=git_env, check=True, capture_output=True
        )
        head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=wt_dir, text=True).strip()
        subprocess.run(
            ["git", "update-ref", "refs/grove/r-dl/t-0001", head_sha],
            cwd=proj,
            env=git_env,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(wt_dir)],
            cwd=proj,
            env=git_env,
            check=True,
            capture_output=True,
        )

        run_dir = proj / ".grove" / "runs" / "r-dl"
        _init_sqlite_run_db(
            run_dir / "grove.db",
            run_id="r-dl",
            project_dir=proj,
            status="finished",
            base_commit=base_sha,
            head_commit=head_sha,
        )

        # Configure a run input document (with non-ASCII filename) and extra declared deliverables
        (proj / "docs").mkdir(parents=True, exist_ok=True)
        doc_bytes = ("# 需求规格说明\n" + "约束条目\n" * 50).encode("utf-8")
        (proj / "docs" / "需求规格.md").write_bytes(doc_bytes)

        task_dir = run_dir / "tasks" / "t-0001"
        (task_dir / "README.md").write_text("# Task Deliverable README\n", encoding="utf-8")
        (task_dir / "阶段报告.md").write_text("# 阶段报告\n达标\n", encoding="utf-8")
        png_bytes = b"\x89PNG\r\n\x1a\n\x00\x01\x02\x03"
        (task_dir / "plots").mkdir(parents=True, exist_ok=True)
        (task_dir / "plots" / "curve.png").write_bytes(png_bytes)

        work_report = run_dir / "work" / "reports" / "FINAL_REPORT.md"
        work_report.parent.mkdir(parents=True, exist_ok=True)
        work_report.write_text("# 最终交付总报告\n", encoding="utf-8")

        outside_secret = tmp_path / "outside_secret.txt"
        outside_secret.write_text("SECRET", encoding="utf-8")
        (task_dir / "evil_link.md").symlink_to(outside_secret)
        (run_dir / "work" / "evil_work.md").symlink_to(outside_secret)

        conn = sqlite3.connect(str(run_dir / "grove.db"))
        try:
            cfg = {"method": "demo_method", "inputs": {"goal": "Test downloads", "research": "docs/需求规格.md"}}
            conn.execute(
                "UPDATE runs SET config_json = ? WHERE run_id = 'r-dl'",
                (json.dumps(cfg, ensure_ascii=False),),
            )
            conn.execute(
                "UPDATE tasks SET deliverables_json = ? WHERE task_id = 't-0001'",
                (json.dumps(["result.json", "README.md", "阶段报告.md", "plots/curve.png"], ensure_ascii=False),),
            )
            conn.commit()
        finally:
            conn.close()

        srv = create_server(project_dir=proj, host="127.0.0.1", port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            # 1. Task deliverable download vs Git blob priority when filenames collide (README.md)
            with urllib.request.urlopen(
                f"{srv.url}/api/file?run_id=r-dl&task_id=t-0001&path=README.md&source=deliverable&raw=1",
                timeout=5.0,
            ) as resp:
                assert resp.status == 200
                assert resp.headers["Content-Disposition"] == 'attachment; filename="README.md"'
                assert resp.headers["Content-Security-Policy"] == "default-src 'none'"
                assert resp.headers["X-Content-Type-Options"] == "nosniff"
                assert resp.read().decode("utf-8") == "# Task Deliverable README\n"

            with urllib.request.urlopen(
                f"{srv.url}/api/file?run_id=r-dl&task_id=t-0001&path=README.md&raw=1",
                timeout=5.0,
            ) as resp:
                assert resp.read().decode("utf-8") == "# Repo README\n"

            # 2. Binary Git blob and binary task deliverable downloads preserve exact bytes
            with urllib.request.urlopen(
                f"{srv.url}/api/file?run_id=r-dl&task_id=t-0001&path=weights.bin&raw=1",
                timeout=5.0,
            ) as resp:
                assert resp.read() == raw_weights
                assert resp.headers["Content-Disposition"] == 'attachment; filename="weights.bin"'

            with urllib.request.urlopen(
                f"{srv.url}/api/file?run_id=r-dl&task_id=t-0001&path=plots%2Fcurve.png&source=deliverable&raw=1",
                timeout=5.0,
            ) as resp:
                assert resp.read() == png_bytes
                assert resp.headers["Content-Type"].startswith("image/png")
                assert resp.headers["Content-Disposition"] == 'attachment; filename="curve.png"'

            # 3. Non-ASCII filename emits RFC 5987 Content-Disposition without latin-1 header crash
            cn_path = urllib.parse.quote("阶段报告.md")
            with urllib.request.urlopen(
                f"{srv.url}/api/file?run_id=r-dl&task_id=t-0001&path={cn_path}&source=deliverable&raw=1",
                timeout=5.0,
            ) as resp:
                assert resp.status == 200
                cd = resp.headers["Content-Disposition"]
                assert "filename*=UTF-8''%E9%98%B6%E6%AE%B5%E6%8A%A5%E5%91%8A.md" in cd
                assert "达标" in resp.read().decode("utf-8")

            # 4. Unified Git patch download (even without patch.diff on disk, synthesized from base..refs/grove/*)
            with urllib.request.urlopen(
                f"{srv.url}/api/file?run_id=r-dl&task_id=t-0001&patch=1&raw=1",
                timeout=5.0,
            ) as resp:
                assert resp.status == 200
                assert resp.headers["Content-Disposition"] == 'attachment; filename="r-dl-t-0001.patch"'
                patch_dl = resp.read().decode("utf-8")
                assert "diff --git a/solver.py b/solver.py" in patch_dl
                assert "+SCALE = 16" in patch_dl

            # 5. Shared run workspace (<run_dir>/work/...) download
            with urllib.request.urlopen(
                f"{srv.url}/api/file?run_id=r-dl&source=work&path=reports%2FFINAL_REPORT.md&raw=1",
                timeout=5.0,
            ) as resp:
                assert resp.status == 200
                assert resp.headers["Content-Disposition"] == 'attachment; filename="FINAL_REPORT.md"'
                assert resp.read().decode("utf-8") == "# 最终交付总报告\n"

            # 6. Run input document raw download
            with urllib.request.urlopen(
                f"{srv.url}/api/run-doc?run_id=r-dl&doc=research&raw=1",
                timeout=5.0,
            ) as resp:
                assert resp.status == 200
                assert "filename*=UTF-8''%E9%9C%80%E6%B1%82%E8%A7%84%E6%A0%BC.md" in resp.headers["Content-Disposition"]
                assert resp.read() == doc_bytes

            # 7. Security boundaries: symlinks -> 403, path traversal -> 400, missing -> 404
            for url, expected_code in (
                (f"{srv.url}/api/file?run_id=r-dl&task_id=t-0001&path=evil_link.md&source=deliverable&raw=1", 403),
                (f"{srv.url}/api/file?run_id=r-dl&source=work&path=evil_work.md&raw=1", 403),
                (f"{srv.url}/api/file?run_id=r-dl&task_id=t-0001&path=..%2Foutside_secret.txt&raw=1", 400),
                (f"{srv.url}/api/file?run_id=r-dl&source=work&path=..%2Fgrove.db&raw=1", 400),
                (f"{srv.url}/api/file?run_id=r-dl&source=work&path=missing.md&raw=1", 404),
            ):
                with pytest.raises(urllib.error.HTTPError) as exc:
                    urllib.request.urlopen(url, timeout=5.0)
                assert exc.value.code == expected_code, f"{url} returned {exc.value.code}, expected {expected_code}"
        finally:
            srv.shutdown()
            srv.server_close()

        # 8. Offline HTML archive embeds the task deliverable README.md rather than the repo README.md
        archive_html = WebExporter().export_run_archive(run_dir).read_text(encoding="utf-8")
        assert "Task Deliverable README" in archive_html

    def test_connections_a_page_opens_at_once_all_wait_for_the_server(self) -> None:
        """A page asks for its scripts, styles and fonts over connections of their own, several at a time. One the
        server has not taken yet waits in its queue; past the queue's end it is refused on Windows, and the page
        comes up without a script and never draws itself."""
        srv = create_server(host="127.0.0.1", port=0)
        waiting: list[socket.socket] = []
        try:
            for _ in range(64):
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(5.0)
                sock.connect((srv.host, srv.port))
                waiting.append(sock)
        finally:
            for sock in waiting:
                sock.close()
            srv.server_close()


# ---------------------------------------------------------------------------
# 2. WebExporter (Offline Archive + Detached Daemon Reuse) & Headless DOM Gate
# ---------------------------------------------------------------------------


class TestWebExporterAndHeadlessUi:
    def test_export_run_archive_and_ensure_server_reuse(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        grove_home = tmp_path / "grove_home"
        monkeypatch.setenv("GROVE_HOME", str(grove_home))

        proj = tmp_path / "export_proj"
        run_dir = proj / ".grove" / "runs" / "r-exp-01"
        _init_sqlite_run_db(run_dir / "grove.db", run_id="r-exp-01", project_dir=proj, status="finished")
        (run_dir / "views.json").write_text(
            json.dumps(
                [
                    {
                        "id": "exp-steps",
                        "type": "steps",
                        "title": "流程",
                        "data": {
                            "steps": [
                                {"id": "implement", "title": "实现方案", "status": "done", "next": "evaluate"},
                                {"id": "evaluate", "title": "客观验证", "status": "failed", "next": []},
                            ]
                        },
                    },
                    {
                        "id": "exp-stats",
                        "type": "stats",
                        "data": {"items": [{"id": "best", "value": "0.965", "caption": "最优", "pin": True}]},
                    },
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        exporter = WebExporter()
        assert isinstance(exporter, WebExporterProtocol)

        html_path = exporter.export_run_archive(run_dir)
        assert html_path == run_dir / "run-page.html"
        assert html_path.is_file()
        assert (run_dir / "summary.md").is_file()
        assert (run_dir / "summary.json").is_file()

        archive_html = html_path.read_text(encoding="utf-8")
        assert "data:font/woff2;base64," in archive_html
        for tab_name in ("总览", "流程", "图表", "表格", "记录"):
            assert tab_name in archive_html
        assert "grove-archive-data" in archive_html
        assert "<svg" in archive_html
        assert "rp-track" not in archive_html

        summary_json = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
        assert summary_json["run_id"] == "r-exp-01"
        assert summary_json["metrics"]["active_seconds"] == pytest.approx(125.0)
        assert summary_json["metrics"]["resource_seconds"] == {"compute_slot": 240.0}

        summary_md = (run_dir / "summary.md").read_text(encoding="utf-8")
        assert "r-exp-01" in summary_md
        assert "0.965" in summary_md

        # Test ensure_server detached daemon spawn & second-call reuse
        url_1 = exporter.ensure_server(project_dir=proj)
        web_meta_path = grove_home / "web.json"
        assert web_meta_path.is_file()
        meta_1 = json.loads(web_meta_path.read_text(encoding="utf-8"))
        pid_1 = int(meta_1["pid"])
        try:
            assert url_1.startswith(f"http://127.0.0.1:{meta_1['port']}/#/run/r-exp-01/overview")
            health = _fetch_json(f"http://127.0.0.1:{meta_1['port']}/api/health")
            assert health["pid"] == pid_1

            # Calling ensure_server again MUST reuse the running server PID & port
            url_2 = exporter.ensure_server(project_dir=proj)
            assert url_2 == url_1
            meta_2 = json.loads(web_meta_path.read_text(encoding="utf-8"))
            assert int(meta_2["pid"]) == pid_1
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid_1, signal.SIGTERM)

    @pytest.mark.skipif(
        CHROME_EXECUTABLE is None,
        reason="Chrome not found: install it or point GROVE_TEST_CHROME at the executable",
    )
    def test_headless_chrome_dom_geometry_zero_overlaps_and_node_page_flow(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        playwright_sync = pytest.importorskip("playwright.sync_api")

        grove_home = tmp_path / "grove_home"
        monkeypatch.setenv("GROVE_HOME", str(grove_home))
        proj = tmp_path / "ui_proj"
        run_dir = proj / ".grove" / "runs" / "r-ui"
        patch_file = run_dir / "tasks" / "t-0001" / "patch.diff"
        patch_file.parent.mkdir(parents=True, exist_ok=True)
        patch_file.write_text(
            "diff --git a/solver.py b/solver.py\n--- a/solver.py\n+++ b/solver.py\n"
            "@@ -1,2 +1,2 @@\n-SCALE = 1\n+SCALE = 8\n",
            encoding="utf-8",
        )
        _init_sqlite_run_db(
            run_dir / "grove.db",
            run_id="r-ui",
            project_dir=proj,
            status="running",
            base_commit="1111111",
            head_commit="2222222",
            patch_path=patch_file,
        )
        (run_dir / "views.json").write_text(
            json.dumps(
                [
                    {
                        "id": "ui-stats",
                        "type": "stats",
                        "span": 2,
                        "data": {
                            "items": [
                                {
                                    "id": "best",
                                    "value": "0.0271",
                                    "caption": "当前最优",
                                    "compare": "基线 43.65",
                                    "pin": True,
                                },
                                {"id": "prog", "value": "4/16", "caption": "进展", "pin": True},
                            ]
                        },
                    },
                    {
                        "id": "ui-prog",
                        "type": "progress",
                        "title": "优化轨迹",
                        "span": 2,
                        "data": {
                            "x": {"label": "评估序号", "kind": "index"},
                            "y": {"label": "gap", "direction": "min", "tail": [1.2, 50.0], "tail_ticks": [43.65]},
                            "series": [
                                {
                                    "id": "best",
                                    "name": "最优",
                                    "role": "primary",
                                    "points": [[0, 43.65], [1, 0.52], [3, 0.0271]],
                                }
                            ],
                            "attempts": [[0, 43.65], [1, 0.52], [2, None], [3, 0.0271]],
                            "refs": [{"value": 43.65, "label": "基线"}],
                            "bands": [{"from": 0.5, "to": 2.5, "label": "初始阶段", "role": "lilac"}],
                            "marks": [{"x": 3, "y": 0.0271, "label": "P1", "role": "good"}],
                        },
                    },
                    {
                        "id": "ui-steps",
                        "type": "steps",
                        "title": "执行流",
                        "data": {
                            "steps": [
                                {"id": "implement", "title": "生成改动", "status": "done", "next": "evaluate"},
                                {
                                    "id": "evaluate",
                                    "title": "评测检验",
                                    "status": "running",
                                    "next": [{"to": "implement", "kind": "loop"}],
                                },
                            ]
                        },
                    },
                    {
                        "id": "ui-tbl",
                        "type": "table",
                        "title": "排行榜",
                        "data": {"columns": ["编号", "指标"], "highlight": 1, "rows": [["c1", "0.0271"]]},
                    },
                    {
                        "id": "ui-md",
                        "type": "markdown",
                        "title": "归纳",
                        "data": {"text": "- 保持低开销参数组合"},
                    },
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        archive_path = WebExporter().export_run_archive(run_dir)

        dom_check_js = (
            r"""
        () => {
          const out = {overlap: [], svg: [], trunc: []};
          const box = (el) => el.getBoundingClientRect();
          const visible = (el) => {
            const cs = getComputedStyle(el);
            return cs.display !== "none" && cs.visibility !== "hidden" && cs.opacity !== "0";
          };
          const cross = (a, b) => {
            const w = Math.min(a.right, b.right) - Math.max(a.left, b.left);
            const h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
            return w > 1.5 && h > 1.5 ? Math.round(w * h) : 0;
          };
          const hasText = (el) => [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
          const root = document.querySelector("#app") || document.body;
          const leaves = [...root.querySelectorAll("*")].filter((el) =>
"""
            '            !el.closest("svg") && visible(el) && hasText(el) && box(el).width > 0 '
            '&& ![...el.querySelectorAll("*")].some(hasText)'
            r"""
          );
          const items = leaves.map((el) => ({el, r: box(el), t: el.textContent.trim().slice(0, 24)}));
          for (let i = 0; i < items.length; i++) {
            for (let j = i + 1; j < items.length; j++) {
              const a = items[i], b = items[j];
              if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
              const area = cross(a.r, b.r);
              if (area) out.overlap.push([a.t, b.t, area]);
            }
          }
          for (const svg of root.querySelectorAll("svg")) {
            if (!visible(svg)) continue;
            const marks = [...svg.querySelectorAll("circle, rect")].filter((el) => {
              const r = box(el);
"""
            '              return r.width <= 14 && r.height <= 14 && r.width > 0 '
            '&& (el.tagName.toLowerCase() === "circle" || Number(el.getAttribute("width") || 999) <= 14);'
            r"""
            }).map((el) => ({el, r: box(el)}));
            const labels = [...svg.querySelectorAll("text")].filter((el) =>
              /^(tk|lab|ann|mini|val|big|delta|pill|note)/.test(el.getAttribute("class") || "") && box(el).width > 0
            ).map((el) => ({el, r: box(el), t: el.textContent.trim()}));
            for (let i = 0; i < labels.length; i++) {
              for (let j = i + 1; j < labels.length; j++) {
                const area = cross(labels[i].r, labels[j].r);
                if (area) out.svg.push([labels[i].t, labels[j].t, "label", area]);
              }
              for (const m of marks) {
                if (m.el.closest("text")) continue;
                const grown = {left: m.r.left - 1, right: m.r.right + 1, top: m.r.top - 1, bottom: m.r.bottom + 1};
                const area = cross(labels[i].r, grown);
                if (area) out.svg.push([labels[i].t, m.el.tagName.toLowerCase(), "marker", area]);
              }
            }
          }
          for (const el of root.querySelectorAll("*")) {
            if (el.closest("svg") || !visible(el)) continue;
            const cs = getComputedStyle(el);
"""
            '            if (el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 1 '
            '&& ["hidden", "clip"].includes(cs.overflowX) && !el.hasAttribute("title")) {\n'
            '              out.trunc.push([el.tagName.toLowerCase() + "." + (el.className || ""), '
            'el.textContent.trim().slice(0, 40)]);'
            r"""
            }
          }
          return out;
        }
        """
        )

        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(
                executable_path=str(CHROME_EXECUTABLE), args=["--no-sandbox"], env=browser_env()
            )
            try:
                for vw, vh in ((1280, 800), (1600, 1000)):
                    page = browser.new_page(viewport={"width": vw, "height": vh})
                    page.goto(archive_path.resolve().as_uri())
                    page.wait_for_function("document.readyState === 'complete' && document.fonts.status === 'loaded'")

                    # Overview must fit within 2 screens (<= 1600px) at 1280x800
                    if (vw, vh) == (1280, 800):
                        scroll_h = page.evaluate("document.querySelector('.main').scrollHeight")
                        assert scroll_h <= 1600, f"Overview exceeded 2 screens at 1280x800: {scroll_h}px"

                    for theme in ("light", "dark"):
                        page.evaluate(f"document.documentElement.setAttribute('data-theme', '{theme}')")
                        for tab_hash in (
                            "#/run/r-ui/overview", "#/run/r-ui/process", "#/run/r-ui/charts",
                            "#/run/r-ui/tables", "#/run/r-ui/records",
                        ):
                            page.evaluate(f"location.hash = '{tab_hash}'")
                            page.wait_for_timeout(40)
                            res = page.evaluate(dom_check_js)
                            assert res == {"overlap": [], "svg": [], "trunc": []}, (
                                f"DOM defects at {vw}x{vh} {theme} {tab_hash}: {res}"
                            )

                    # Clicking a step opens the slide-out overview drawer first, then entering the full node page;
                    # the page of the task it names carries the entry to the code diff
                    page.evaluate("location.hash = '#/run/r-ui/process'")
                    page.wait_for_function("() => !document.documentElement.hasAttribute('data-loading')")
                    page.locator('[data-step-id="implement"]').click()
                    page.wait_for_selector("#node-drawer:not([hidden])")
                    assert "inspect=implement" in page.evaluate("() => location.hash")
                    assert page.locator("#inspector").count() == 0
                    page.locator('#node-drawer [data-open-node="implement"]').first.click()
                    page.wait_for_selector('[data-key="page:node"] [data-key^="step:"]')
                    assert "/node/implement" in page.evaluate("() => location.hash")
                    assert "t-0001" in page.locator('[data-key="page:node"]').inner_text()
                    page.evaluate("location.hash = '#/run/r-ui/task/t-0001'")
                    page.wait_for_selector('[data-key="page:task"] [data-open-diff]')
                    assert "/task/t-0001" in page.evaluate("() => location.hash")
                    assert "t-0001" in page.locator(".pagebar").inner_text()

                    # Clicking changed file opens Code Diff view with Unified & Side-by-Side toggle
                    page.locator("[data-open-diff]").first.click()
                    page.wait_for_selector("#diff-overlay:not([hidden])")
                    res_u = page.evaluate(dom_check_js)
                    assert res_u == {"overlap": [], "svg": [], "trunc": []}

                    page.locator('[data-diff-mode="split"]').click()
                    page.wait_for_timeout(40)
                    res_s = page.evaluate(dom_check_js)
                    assert res_s == {"overlap": [], "svg": [], "trunc": []}
                    # 返回 takes the diff off and leaves the task's page as it was
                    page.locator("#diff-overlay [data-back]").click()
                    page.wait_for_function("() => document.querySelector('#diff-overlay').hidden")
                    assert "/task/t-000" in page.evaluate("() => location.hash")
                    page.close()

                # Mandatory negative self-test proving dom_check_js catches all 3 defect classes
                bad_page = browser.new_page(viewport={"width": 1280, "height": 800})
                bad_page.set_content(
                    """<!DOCTYPE html><html><body><div id="app">
                    <div style="position:relative;height:40px">
                      <span style="position:absolute;left:10px;top:10px">Overlap Text Alpha</span>
                      <span style="position:absolute;left:14px;top:12px">Overlap Text Beta</span>
                    </div>
                    <div style="width:40px;overflow-x:hidden;white-space:nowrap">Clipped"""
                    """ long text without title tooltip</div>
                    <svg viewBox="0 0 200 80" width="200" height="80">
                      <circle cx="50" cy="40" r="5" fill="red"/>
                      <text x="50" y="43" text-anchor="middle" class="lab">Collide</text>
                    </svg>
                    </div></body></html>"""
                )
                bad_res = bad_page.evaluate(dom_check_js)
                assert len(bad_res["overlap"]) >= 1
                assert len(bad_res["trunc"]) >= 1
                assert len(bad_res["svg"]) >= 1
                bad_page.close()
            finally:
                browser.close()


# ---------------------------------------------------------------------------
# CP3: Home "当前最佳" column never receives ratio / counter pins (pages.md §2.1)
# ---------------------------------------------------------------------------


def test_home_progress_and_best_come_from_the_items_that_say_so() -> None:
    from grove.web.views import summarize_pinned_for_home as _summarize_pinned_for_home

    # A round count is progress in rounds; a job count is not progress at all
    prog, best = _summarize_pinned_for_home(
        [
            {"id": "round", "value": "1/2", "caption": "当前轮次", "pin": True},
            {"id": "jobs", "value": "3/3", "caption": "后台作业", "pin": True},
        ]
    )
    assert best == "" and prog == "1 / 2 轮"

    prog2, best2 = _summarize_pinned_for_home(
        [
            {"id": "best_score", "value": "0.9512", "caption": "当前最优", "pin": True},
            {"id": "cand_prog", "value": "14", "unit": "/20", "caption": "已完成候选", "pin": True},
        ]
    )
    assert best2 == "0.9512" and prog2 == "14 / 20 个候选"

    # Nothing pinned is no progress at all, whatever the task counts were
    prog3, best3 = _summarize_pinned_for_home([])
    assert best3 == "" and prog3 == "尚无进展"
