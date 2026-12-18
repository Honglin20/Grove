"""Offline single-file run archive exporter and detached Web server launcher (``WebExporter``)."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from grove import cli as grove_cli
from grove.host.transcripts import TranscriptLocation, read_transcript
from grove.plot.tokens import STATIC_DIR, chart_css
from grove.runtime._atomic import replace_file
from grove.runtime._proc import interpreter_launch
from grove.runtime.locks import file_lock
from grove.spec import resolve_grove_home
from grove.web.server import (
    build_run_payload,
    build_task_detail,
    open_db_readonly,
    read_full_task_log,
    read_task_diff,
    read_task_file,
)

# How long ``WebExporter.ensure_server`` waits for the daemon it spawned to answer. It is an upper
# bound: the wait ends at the first successful probe, and a daemon that exits ends it at once.
# Under a venv on Windows the daemon is two process starts (the launcher's, then the interpreter's),
# which has taken longer than the 6 s this used to be, and ``grove_start`` then came back without a
# dashboard link.
_SERVER_START_TIMEOUT_SECONDS = 30.0


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        replace_file(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _fmt_duration(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{(s % 3600) // 60:02d}m"


def _probe_live_server(grove_home: Path) -> tuple[str, int] | None:
    meta_path = grove_home / "web.json"
    if not meta_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        host = str(meta["host"])
        port = int(meta["port"])
        if port <= 0:
            return None
        with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=0.6) as resp:
            if resp.status != 200:
                return None
            health = json.loads(resp.read().decode("utf-8"))
        if health.get("ok") is True and str(health.get("grove_home")) == str(grove_home.resolve()):
            return (host, port)
    except (OSError, ValueError, KeyError, json.JSONDecodeError, urllib.error.URLError):
        return None
    return None


def _latest_run_id_in_project(project_dir: Path) -> str | None:
    runs_root = project_dir / ".grove" / "runs"
    if not runs_root.is_dir():
        return None
    best_id: str | None = None
    best_ts = -1.0
    for rdir in sorted(runs_root.iterdir()):
        db_path = rdir / "grove.db"
        if not rdir.is_dir() or not db_path.is_file():
            continue
        try:
            conn = open_db_readonly(db_path)
            try:
                row = conn.execute("SELECT run_id, updated_at FROM runs ORDER BY updated_at DESC LIMIT 1").fetchone()
            finally:
                conn.close()
            if row is not None:
                ts = float(row["updated_at"] or 0.0)
                if ts >= best_ts:
                    best_ts = ts
                    best_id = str(row["run_id"])
        except sqlite3.Error:  # type: ignore[name-defined]
            continue
    return best_id


class WebExporter:
    """Implements ``WebExporterProtocol`` for standalone archive generation and server reuse."""

    def export_run_archive(self, run_dir: Path) -> Path:
        """Write self-contained ``run-page.html``, ``summary.md``, and ``summary.json`` into ``run_dir``."""
        resolved_run_dir = Path(run_dir).resolve()
        run_payload = build_run_payload(resolved_run_dir)
        project_dir = Path(run_payload["project_dir"])
        run_id = str(run_payload["run_id"])

        # Collect per-task inspector details, diffs, and modified file snapshots for 100% offline inspection
        tasks_detail: dict[str, Any] = {}
        diffs_by_task: dict[str, Any] = {}
        files_by_task: dict[str, dict[str, str]] = {}
        # The conversation of every agent dispatch whose transcript can be found, so the archive shows it offline
        transcripts_by_task: dict[str, dict[str, Any]] = {}

        for t in run_payload["all_tasks"]:
            tid = str(t["task_id"])
            detail = build_task_detail(resolved_run_dir, project_dir, run_id, tid)
            full_log_info = read_full_task_log(resolved_run_dir, tid)
            if len(full_log_info["log"].encode("utf-8", errors="replace")) <= 256_000:
                detail["full_log"] = full_log_info["log"]
            tasks_detail[tid] = detail
            if detail.get("kind") == "agent":
                for disp in detail.get("dispatches") or []:
                    info = disp.get("transcript") or {}
                    if not info.get("found"):
                        continue
                    entry: dict[str, Any] = {
                        "found": True,
                        "host": info.get("host"),
                        "path": info.get("path"),
                        "matched_by": info.get("matched_by"),
                        "size_bytes": int(info.get("size_bytes") or 0),
                        "messages": [],
                    }
                    if entry["size_bytes"] <= 1_500_000:
                        entry.update(
                            read_transcript(
                                TranscriptLocation(
                                    str(info.get("host") or ""),
                                    Path(str(info["path"])),
                                    str(info.get("matched_by") or "order_path"),
                                ),
                                max_messages=1500,
                            )
                        )
                    else:
                        entry["omitted"] = "too_large"
                    transcripts_by_task.setdefault(tid, {})[str(disp["dispatch"])] = entry

            diff_info = read_task_diff(resolved_run_dir, project_dir, run_id, tid)
            diffs_by_task[tid] = diff_info
            task_files: dict[str, str] = {}
            for f_entry in diff_info["files"][:16]:
                rel_p = str(f_entry["path"])
                try:
                    snap = read_task_file(resolved_run_dir, project_dir, run_id, tid, rel_p)
                    if len(snap["content"]) <= 120_000:
                        task_files[rel_p] = snap["content"]
                except (OSError, ValueError, KeyError):
                    continue
            for d_entry in detail["deliverables"][:16]:
                rel_p = str(d_entry["path"])
                if rel_p in task_files:
                    continue
                try:
                    snap = read_task_file(resolved_run_dir, project_dir, run_id, tid, rel_p)
                    if len(snap["content"]) <= 120_000:
                        task_files[rel_p] = snap["content"]
                except (OSError, ValueError, KeyError):
                    continue
            if task_files:
                files_by_task[tid] = task_files

        # 1. Write summary.json
        summary_data = {
            "run_id": run_id,
            "project_name": run_payload["project_name"],
            "project_dir": run_payload["project_dir"],
            "method_name": run_payload["method_name"],
            "goal": run_payload["goal"],
            "status": run_payload["status"],
            "status_sentence": run_payload["status_sentence"],
            "finish_reason": run_payload["finish_reason"],
            "finish_summary": run_payload["finish_summary"],
            "finish_task_id": run_payload.get("finish_task_id"),
            "apply_command": run_payload.get("apply_command"),
            "headline": run_payload["headline"],
            "created_at": run_payload["created_at"],
            "updated_at": run_payload["updated_at"],
            "finished_at": run_payload["finished_at"],
            "metrics": run_payload["metrics"],
            "task_counts": run_payload["task_counts"],
            "pinned_stats": run_payload["pinned_stats"],
            "dropped_panel_issues": run_payload["dropped_panel_issues"],
            "tasks": [
                {
                    "task_id": t["task_id"],
                    "name": t["name"],
                    "kind": t["kind"],
                    "role": t["role"],
                    "status": t["status"],
                    "duration": t["duration"],
                    "summary": t["summary"],
                }
                for t in run_payload["all_tasks"]
            ],
        }
        _atomic_write_text(
            resolved_run_dir / "summary.json",
            json.dumps(summary_data, ensure_ascii=False, indent=2) + "\n",
        )

        # 2. Write summary.md
        m = run_payload["metrics"]
        res_lines = ", ".join(f"{k}: {_fmt_duration(float(v))}" for k, v in (m.get("resource_seconds") or {}).items()) or "无"
        md_lines = [
            f"# Grove 运行归档摘要 · `{run_id}`",
            "",
            f"- **项目**：`{run_payload['project_name']}` (`{run_payload['project_dir']}`)",
            f"- **方法**：`{run_payload['method_name']}`",
            f"- **状态**：{run_payload['status_sentence']}",
        ]
        if run_payload["goal"]:
            md_lines.append(f"- **目标**：{run_payload['goal']}")
        if run_payload.get("finish_summary"):
            md_lines.append(f"- **完成结论**：{run_payload['finish_summary']}")
        if run_payload.get("finish_task_id"):
            md_lines.append(f"- **优选任务**：`{run_payload['finish_task_id']}`")
        if run_payload.get("apply_command"):
            md_lines.append(f"- **一键落地命令**：`{run_payload['apply_command']}`")
        md_lines.extend(
            [
                "",
                "## 四维耗时与资源计量",
                "",
                f"- **墙钟耗时 (`wall_seconds`)**：{_fmt_duration(float(m['wall_seconds']))} ({m['wall_seconds']:.2f}s)",
                f"- **有效活跃耗时 (`active_seconds`)**：{_fmt_duration(float(m['active_seconds']))} ({m['active_seconds']:.2f}s)",
                f"- **子代理耗时 (`agent_seconds`)**：{_fmt_duration(float(m['agent_seconds']))} ({m['agent_seconds']:.2f}s)",
                f"- **资源卡时 (`resource_seconds`)**：{res_lines}",
            ]
        )
        if run_payload["pinned_stats"]:
            md_lines.extend(["", "## 方法关键指标", ""])
            for item in run_payload["pinned_stats"]:
                unit = item.get("unit") or ""
                cap = item.get("caption") or item.get("id")
                md_lines.append(f"- **{cap}**：`{item.get('value')}{unit}`")

        tc = run_payload["task_counts"]
        md_lines.extend(
            [
                "",
                "## 任务统计",
                "",
                f"- 总任务数：{tc['total']}（已完成 {tc['done']}，失败 {tc['failed']}，已取消 {tc['cancelled']}）",
                "- 离线交互归档页面：`run-page.html`",
                "",
            ]
        )
        _atomic_write_text(resolved_run_dir / "summary.md", "\n".join(md_lines))

        # 3. Write self-contained offline run-page.html (base64 SIL OFL fonts + tokens + pre-rendered SVGs + app.js)
        inline_css = chart_css(inline_fonts=True) + "\n" + (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
        app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")

        archive_bundle = {
            "home_row": {
                "project_id": run_payload["project_id"],
                "project_name": run_payload["project_name"],
                "project_dir": run_payload["project_dir"],
                "run_id": run_id,
                "method_name": run_payload["method_name"],
                "goal": run_payload["goal"],
                "status": run_payload["status"],
                "status_sentence": run_payload["status_sentence"],
                "progress_text": run_payload["progress_text"],
                "best_text": run_payload["best_text"],
                "updated_at": run_payload["updated_at"],
            },
            "run": run_payload,
            "tasks_detail": tasks_detail,
            "diffs": diffs_by_task,
            "files": files_by_task,
            "transcripts": transcripts_by_task,
        }
        # Escape '</' inside JSON script block so embedded code/markdown can never close <script> prematurely
        safe_json_blob = json.dumps(archive_bundle, ensure_ascii=False).replace("</", "<\\/")

        initial_svg_preview = run_payload["process_canvas"].get("svg_html", "")
        html_doc = (
            "<!DOCTYPE html>\n"
            '<html lang="zh-CN">\n'
            "<head>\n"
            '  <meta charset="utf-8">\n'
            '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f"  <title>Grove · {run_payload['project_name']} · {run_id}</title>\n"
            f"  <style>{inline_css}</style>\n"
            "</head>\n"
            "<body>\n"
            '  <div id="app" class="app">\n'
            '    <!-- Static fallback summary & tabs before script hydration -->\n'
            f'    <div style="display:none">{initial_svg_preview}<span>总览 流程 图表 表格 记录</span></div>\n'
            "  </div>\n"
            f'  <script id="grove-archive-data" type="application/json">{safe_json_blob}</script>\n'
            f"  <script>{app_js}</script>\n"
            "</body>\n"
            "</html>\n"
        )
        html_target = resolved_run_dir / "run-page.html"
        _atomic_write_text(html_target, html_doc)
        return html_target

    def ensure_server(
        self,
        *,
        project_dir: Path,
        host: str = "127.0.0.1",
        port: int = 0,
        run_id: str | None = None,
    ) -> str:
        """Reuse an active read-only Web server for ``GROVE_HOME`` or spawn a detached background daemon."""
        resolved_proj = Path(project_dir).resolve()
        grove_home = resolve_grove_home()
        grove_home.mkdir(parents=True, exist_ok=True)

        target_run = run_id or _latest_run_id_in_project(resolved_proj)

        def _format_url(bound_host: str, bound_port: int) -> str:
            if target_run:
                return f"http://{bound_host}:{bound_port}/#/run/{target_run}/overview"
            return f"http://{bound_host}:{bound_port}/"

        meta_path = grove_home / "web.json"

        # Callers race here whenever two runs start at once: whoever takes the lock first spawns the
        # server, everyone else re-probes under the lock and reuses it instead of spawning a second daemon.
        with file_lock(grove_home / "web.lock"):
            live = _probe_live_server(grove_home)
            if live is not None and (port == 0 or live[1] == port):
                return _format_url(live[0], live[1])

            # Remove any stale web.json before spawning so wait loop never reads a previous port
            if meta_path.exists() and (live is None or (port != 0 and live[1] != port)):
                try:
                    meta_path.unlink()
                except OSError:
                    pass

            # Prefer `python -m grove serve` when CLI subcommand is bound; fall back to `python -m grove.web.server`
            # Without a venv's launcher, which would keep a console of its own open for as long as
            # the daemon runs (grove.runtime._proc).
            launch = interpreter_launch()
            serve_entry = grove_cli.DEFAULT_REGISTRY.get("serve")
            if serve_entry.handler is not None:
                cmd = [
                    launch.executable,
                    "-m",
                    "grove",
                    "serve",
                    "--project-dir",
                    str(resolved_proj),
                    "--host",
                    host,
                    "--port",
                    str(port),
                ]
            else:
                cmd = [
                    launch.executable,
                    "-m",
                    "grove.web.server",
                    "--project-dir",
                    str(resolved_proj),
                    "--host",
                    host,
                    "--port",
                    str(port),
                ]

            env = dict(os.environ)
            env["GROVE_HOME"] = str(grove_home)
            src_root = str(Path(__file__).resolve().parents[2])
            existing_py = env.get("PYTHONPATH", "")
            py_parts = [p for p in existing_py.split(os.pathsep) if p]
            if src_root not in py_parts:
                env["PYTHONPATH"] = os.pathsep.join([src_root, *py_parts])
            env.update(launch.env)

            popen_kwargs: dict[str, Any] = {
                "cwd": str(resolved_proj if resolved_proj.is_dir() else grove_home),
                "env": env,
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if os.name == "nt":
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
                    subprocess, "DETACHED_PROCESS", 0
                )
            else:
                popen_kwargs["start_new_session"] = True

            proc = subprocess.Popen(cmd, **popen_kwargs)

            deadline = time.monotonic() + _SERVER_START_TIMEOUT_SECONDS
            while time.monotonic() < deadline:
                live = _probe_live_server(grove_home)
                if live is not None and (port == 0 or live[1] == port):
                    return _format_url(live[0], live[1])
                if proc.poll() is not None:
                    break
                time.sleep(0.05)

        raise RuntimeError("Failed to start detached Grove read-only Web server")


__all__ = ["WebExporter"]
