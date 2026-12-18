"""Detached read-only HTTP Web dashboard server for Grove v0.3.1 (Spec 3.2).

Strictly opens SQLite databases via ``?mode=ro`` (`uri=True`) so dashboard queries
never lock, mutate, or interfere with active runtime transactions.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import sqlite3
import subprocess
import tempfile
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence

from grove.host.transcripts import find_transcript, read_transcript
from grove.plot.charts import (
    extract_pinned_stats,
    render_document,
    render_panel,
    render_panel_svg,
    render_stats,
    render_task_strip,
)
from grove.plot.tokens import STATIC_DIR, chart_css
from grove.plot.validator import PanelValidator
from grove.runtime._atomic import replace_file
from grove.runtime._proc import NO_WINDOW
from grove.spec import PACKAGE_VERSION, PanelType, parse_duration_seconds, resolve_grove_home

_ACTIVE_STATUS_ORDER: dict[str, int] = {
    "running": 0,
    "attention": 1,
    "stalled": 2,
    "finished": 3,
    "stopped": 4,
    "failed": 5,
}

_MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".png": "image/png",
}

_HUNK_HEADER_RE = re.compile(r"^@@ -(?P<old_start>[0-9]+)(?:,[0-9]+)? \+(?P<new_start>[0-9]+)(?:,[0-9]+)? @@")


def open_db_readonly(db_path: Path) -> sqlite3.Connection:
    """Open an existing SQLite database strictly in read-only URI mode (``?mode=ro``)."""
    resolved = Path(db_path).resolve()
    uri = f"{resolved.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def validate_safe_rel_path(raw_path: str) -> str:
    """Validate a relative repository/task file path, rejecting traversal or option injection."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("File path cannot be empty")
    cleaned = raw_path.strip().replace("\\", "/")
    if cleaned.startswith(("/", "-")) or (len(cleaned) >= 2 and cleaned[1] == ":"):
        raise ValueError(f"Unsafe file path: {raw_path!r}")
    parts = [p for p in PurePosixPath(cleaned).parts]
    if not parts or any(p in ("", ".", "..") or any(ord(c) < 32 for c in p) for p in parts):
        raise ValueError(f"Path traversal forbidden: {raw_path!r}")
    return "/".join(parts)


def _safe_json_loads(raw: Any, default: Any) -> Any:
    if not isinstance(raw, str) or not raw.strip():
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def _fmt_short_duration(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{(s % 3600) // 60:02d}m"


def build_status_sentence(
    status: str,
    *,
    running_tasks: int,
    ready_tasks: int,
    headline: str = "",
    finish_reason: str | None = None,
    finish_summary: str | None = None,
    attention_message: str | None = None,
) -> str:
    """Assemble natural-language run status sentence per ``docs/web/pages.md`` §4."""
    if status == "running":
        parts: list[str] = []
        if running_tasks > 0:
            parts.append(f"{running_tasks} 个任务在跑")
        if ready_tasks > 0:
            parts.append(f"{ready_tasks} 个等认领")
        if parts:
            return "运行中：" + "，".join(parts)
        return f"运行中：{headline}" if headline else "运行中：等待下一步调度"
    if status == "attention":
        detail = attention_message or headline or "需要人工确认"
        return f"等你看一下：{detail}"
    if status == "stalled":
        detail = headline or "暂无可推进任务，等待退避重试"
        return f"停滞：{detail}"
    if status == "finished":
        reason_map = {"completed": "已完成", "budget_spent": "预算用尽"}
        detail = finish_summary or reason_map.get(finish_reason or "", finish_reason or "已完成")
        return f"已结束：{detail}"
    if status == "stopped":
        detail = finish_summary or finish_reason or "人工停止"
        return f"已叫停：{detail}"
    if status == "failed":
        detail = finish_summary or attention_message or "执行出错"
        return f"已失败：{detail}"
    return status


def _load_views_and_validate(run_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    views_path = run_dir / "views.json"
    if not views_path.is_file():
        return [], []
    try:
        raw_payload = json.loads(views_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [], [
            {
                "panel_index": 0,
                "panel_id": None,
                "panel_type": None,
                "field": "views.json",
                "reason": "views.json is not valid JSON",
            }
        ]

    pre_issues: list[dict[str, Any]] = []
    if isinstance(raw_payload, Mapping):
        raw_panels = raw_payload.get("panels")
        if raw_panels is None:
            raw_panels = raw_payload.get("views", [])
        for iss in (raw_payload.get("issues") or raw_payload.get("dropped") or ()):
            if isinstance(iss, Mapping):
                pre_issues.append(dict(iss))
    elif isinstance(raw_payload, list):
        raw_panels = raw_payload
    else:
        return [], [
            {
                "panel_index": 0,
                "panel_id": None,
                "panel_type": None,
                "field": "views.json",
                "reason": "views.json root must be list or mapping",
            }
        ]

    valid, issues = PanelValidator().validate_panels(raw_panels)
    combined_issues = pre_issues + [iss.to_dict() for iss in issues]
    return valid, combined_issues


_PIN_BEST_ID_TOKENS: frozenset[str] = frozenset({"best", "top", "opt", "optimum", "optimal", "leader", "champion"})
_PIN_BEST_CAPTION_CUES: tuple[str, ...] = ("最优", "最佳", "最好")
_PIN_COUNT_ID_TOKENS: frozenset[str] = frozenset(
    {
        "prog", "progress", "round", "rounds", "step", "steps", "count", "counts", "task", "tasks",
        "job", "jobs", "worker", "workers", "num", "total", "done", "queue", "queued", "flight",
        "inflight", "retry", "retries", "repair", "repairs", "attempt", "attempts", "phase", "stage",
        "budget", "iter", "iters", "iteration", "iterations", "minted",
    }
)
_PIN_COUNT_CAPTION_CUES: tuple[str, ...] = ("进度", "进展", "轮", "步", "任务", "次数", "在飞", "在途", "后台", "阶段", "累计")


def _pin_id_tokens(raw_id: str) -> set[str]:
    return {tok for tok in re.split(r"[^a-z0-9]+", raw_id.lower()) if tok}


def _summarize_pinned_for_home(
    pinned: Sequence[Mapping[str, Any]],
    *,
    done_tasks: int,
    total_tasks: int,
) -> tuple[str, str]:
    """Derive ``(progress_text, best_text)`` for Home table (`docs/web/pages.md` §2.1).

    Purely structural and domain-agnostic: ``best_text`` is only filled from an item that declares
    itself the best (id/caption cue such as ``best`` / ``最优``) or, failing that, from a plain scalar
    that is neither a ratio (``"3/3"``, ``unit="/20"``) nor a counter/progress item. When no best is
    pinned it stays empty ("没钉时留空"); ratio and counter items may only feed ``progress_text``.
    """
    prog_text = ""
    best_text = ""
    scalar_candidates: list[str] = []
    extra_progress: list[str] = []

    for item in pinned:
        toks = _pin_id_tokens(str(item.get("id") or ""))
        cap = str(item.get("caption") or "")
        raw_val = item.get("value")
        val = str(raw_val if raw_val is not None else "")
        unit = str(item.get("unit") or "")
        disp = f"{val}{unit}".strip()
        if not disp:
            continue

        is_ratio = "/" in val or unit.strip().startswith("/")
        is_count = bool(toks & _PIN_COUNT_ID_TOKENS) or any(k in cap for k in _PIN_COUNT_CAPTION_CUES)
        is_best = (
            item.get("best") is True
            or str(item.get("role") or "") == "best"
            or bool(toks & _PIN_BEST_ID_TOKENS)
            or any(k in cap for k in _PIN_BEST_CAPTION_CUES)
        )
        labelled = f"{cap} {disp}".strip() if cap else disp

        if is_best and not is_ratio:
            if not best_text:
                best_text = disp
        elif is_count or is_ratio:
            if not prog_text:
                prog_text = labelled
            else:
                extra_progress.append(labelled)
        else:
            scalar_candidates.append(disp)

    if not best_text:
        for cand in scalar_candidates:
            best_text = cand
            break

    if not prog_text:
        prog_text = f"已完成 {done_tasks} / {total_tasks} 个任务" if total_tasks > 0 else "已完成 0 个任务"
    return prog_text, best_text


def _fallback_goal_from_inputs(inputs: Mapping[str, Any], *, limit: int = 3) -> str:
    """Concise ``key=value`` summary of scalar, non-path inputs when a run declares no goal."""
    parts: list[str] = []
    for key, val in inputs.items():
        if isinstance(val, bool) or val is None:
            continue
        if isinstance(val, (int, float)):
            txt = f"{val:g}" if isinstance(val, float) else str(val)
        elif isinstance(val, str):
            txt = val.strip()
            if not txt or len(txt) > 32 or "/" in txt or "\\" in txt or "$" in txt:
                continue
        else:
            continue
        parts.append(f"{key}={txt}")
        if len(parts) >= limit:
            break
    return " · ".join(parts)


def match_tasks_by_ref(tasks: Sequence[Mapping[str, Any]], ref_obj: Any) -> list[Mapping[str, Any]]:
    """Tasks a ``ref`` filter points at (``docs/web/panel-contract.md`` §6): by task ``name`` and by ``meta`` keys."""
    if not isinstance(ref_obj, Mapping):
        return []
    name = ref_obj.get("name")
    meta = ref_obj.get("meta")
    if not (isinstance(name, str) and name) and not isinstance(meta, Mapping):
        return []
    matched: list[Mapping[str, Any]] = []
    for task in tasks:
        if isinstance(name, str) and name and task.get("name") != name:
            continue
        if isinstance(meta, Mapping):
            task_meta = task.get("meta") if isinstance(task.get("meta"), Mapping) else {}
            if any(str(task_meta.get(key)) != str(value) for key, value in meta.items()):
                continue
        matched.append(task)
    return matched


_PLAN_MARKUP_RE: re.Pattern[str] = re.compile(r"[`*_]{1,3}")


def _clip_plan(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def read_task_plan(run_dir: Path, task_id: str, *, limit: int = 80) -> str:
    """The sentence an agent wrote to ``tasks/<task_id>/plan.md`` before starting, or ``""``.

    Agents write Markdown: a heading such as ``## 目的`` on the first line and the sentence under it. The first
    line that is not a heading is the plan; a file of headings only gives its first heading.
    """
    path = run_dir / "tasks" / task_id / "plan.md"
    try:
        if not path.is_file():
            return ""
        headings: list[str] = []
        for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = raw_line.strip()
            text = _PLAN_MARKUP_RE.sub("", stripped.lstrip("#>*+- ").strip())
            text = " ".join(text.split())
            if not text:
                continue
            if stripped.startswith("#"):
                headings.append(text)
                continue
            return _clip_plan(text, limit)
        return _clip_plan(headings[0], limit) if headings else ""
    except OSError:
        return ""
    return ""


def name_nodes_after_their_plans(process_panel: dict[str, Any], run_dir: Path, tasks: Sequence[Mapping[str, Any]]) -> int:
    """Rename tree nodes whose agent stated a purpose in ``plan.md``: the agent's own words outrank the method's label.

    A node's ``ref`` names its tasks. Primary code/artifact tasks are tried before JSON-only auxiliary tasks, and an
    existing explicit node name is never overwritten by a JSON-only auxiliary task's ``plan.md``.
    """
    if process_panel.get("type") != PanelType.LINEAGE:
        return 0
    data = process_panel.get("data")
    if not isinstance(data, dict):
        return 0
    nodes = data.get("nodes")
    if not isinstance(nodes, list):
        return 0
    agent_tasks = [t for t in tasks if t.get("kind") == "agent"]
    agent_tasks.sort(key=lambda t: float(t.get("created_at") or 0.0))
    renamed = 0
    for node in nodes:
        if not isinstance(node, dict):
            continue
        matched = match_tasks_by_ref(agent_tasks, node.get("ref"))
        primary = [t for t in matched if t.get("has_artifact", True)]
        auxiliary = [t for t in matched if not t.get("has_artifact", True)]
        existing_name = str(node.get("name") or "").strip()
        search_order = primary if existing_name else [*primary, *auxiliary]
        for task in search_order:
            plan = read_task_plan(run_dir, str(task.get("task_id") or ""))
            if plan:
                node["name"] = plan
                renamed += 1
                break
    return renamed


def parse_unified_diff(raw_diff: str) -> list[dict[str, Any]]:
    """Parse a unified Git patch into structured per-file hunks for Unified & Side-by-Side views."""
    if not raw_diff or not raw_diff.strip():
        return []

    files: list[dict[str, Any]] = []
    cur_file: dict[str, Any] | None = None
    cur_hunk: dict[str, Any] | None = None
    old_ln = 0
    new_ln = 0

    for line in raw_diff.splitlines():
        if line.startswith("diff --git "):
            parts = line.split()
            b_path = parts[-1][2:] if (len(parts) >= 4 and parts[-1].startswith("b/")) else parts[-1]
            cur_file = {"path": b_path, "additions": 0, "deletions": 0, "hunks": []}
            files.append(cur_file)
            cur_hunk = None
            continue

        if line.startswith("+++ "):
            target = line[4:].strip()
            if target != "/dev/null":
                clean_p = target[2:] if target.startswith("b/") else target
                if cur_file is None:
                    cur_file = {"path": clean_p, "additions": 0, "deletions": 0, "hunks": []}
                    files.append(cur_file)
                else:
                    cur_file["path"] = clean_p
            continue

        if line.startswith("--- "):
            continue

        m = _HUNK_HEADER_RE.match(line)
        if m:
            if cur_file is None:
                cur_file = {"path": "patch", "additions": 0, "deletions": 0, "hunks": []}
                files.append(cur_file)
            old_ln = int(m.group("old_start"))
            new_ln = int(m.group("new_start"))
            cur_hunk = {"header": line, "lines": []}
            cur_file["hunks"].append(cur_hunk)
            continue

        if cur_hunk is not None and cur_file is not None:
            if line.startswith("+"):
                cur_file["additions"] += 1
                cur_hunk["lines"].append({"kind": "add", "old_no": None, "new_no": new_ln, "text": line[1:]})
                new_ln += 1
            elif line.startswith("-"):
                cur_file["deletions"] += 1
                cur_hunk["lines"].append({"kind": "del", "old_no": old_ln, "new_no": None, "text": line[1:]})
                old_ln += 1
            elif line.startswith("\\"):
                continue
            else:
                txt = line[1:] if line.startswith(" ") else line
                cur_hunk["lines"].append({"kind": "ctx", "old_no": old_ln, "new_no": new_ln, "text": txt})
                old_ln += 1
                new_ln += 1

    return files


def _read_raw_diff_for_task(
    run_dir: Path,
    project_dir: Path,
    run_id: str,
    task_id: str,
    *,
    patch_path_str: str | None = None,
    base_commit: str | None = None,
    head_commit: str | None = None,
) -> str:
    candidates: list[Path] = []
    if patch_path_str:
        candidates.append(Path(patch_path_str))
    candidates.append(run_dir / "tasks" / task_id / "patch.diff")

    for p in candidates:
        if p.is_file():
            try:
                return p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass

    if (project_dir / ".git").exists():
        ref_name = f"refs/grove/{run_id}/{task_id}"
        target_ref = head_commit or ref_name
        cmd = (
            ["git", "-C", str(project_dir), "diff", base_commit, target_ref]
            if base_commit
            else ["git", "-C", str(project_dir), "show", "--format=", target_ref]
        )
        try:
            res = subprocess.run(
                cmd,
                creationflags=NO_WINDOW,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5.0,
                check=False,
            )
            if res.returncode == 0 and res.stdout:
                return res.stdout
        except (OSError, subprocess.SubprocessError):
            pass
    return ""


def read_task_diff(run_dir: Path, project_dir: Path, run_id: str, task_id: str) -> dict[str, Any]:
    """Read and parse a task's code diff from ``patch.diff`` or ``refs/grove/<run_id>/<task_id>``."""
    base_commit: str | None = None
    head_commit: str | None = None
    parent_task_id: str | None = None
    patch_path_str: str | None = None

    db_path = run_dir / "grove.db"
    if db_path.is_file():
        conn = open_db_readonly(db_path)
        try:
            row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            if row is not None:
                d = dict(row)
                base_commit = d.get("base_commit")
                head_commit = d.get("head_commit")
                parent_task_id = d.get("parent_task_id")
                patch_path_str = d.get("patch_path")
        finally:
            conn.close()

    raw_diff = _read_raw_diff_for_task(
        run_dir,
        project_dir,
        run_id,
        task_id,
        patch_path_str=patch_path_str,
        base_commit=base_commit,
        head_commit=head_commit,
    )
    return {
        "task_id": task_id,
        "base_commit": base_commit,
        "head_commit": head_commit,
        "parent_task_id": parent_task_id,
        "raw_diff": raw_diff,
        "files": parse_unified_diff(raw_diff),
    }


def read_task_file(run_dir: Path, project_dir: Path, run_id: str, task_id: str, rel_path: str) -> dict[str, Any]:
    """Read a full file snapshot from ``refs/grove/<run_id>/<task_id>`` (surviving worktree pruning)."""
    norm_path = validate_safe_rel_path(rel_path)

    head_commit: str | None = None
    db_path = run_dir / "grove.db"
    if db_path.is_file():
        conn = open_db_readonly(db_path)
        try:
            row = conn.execute("SELECT head_commit FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            if row is not None:
                head_commit = dict(row).get("head_commit")
        finally:
            conn.close()

    if (project_dir / ".git").exists():
        refs_to_try = [f"refs/grove/{run_id}/{task_id}"]
        if head_commit:
            refs_to_try.append(head_commit)
        for git_ref in refs_to_try:
            try:
                res = subprocess.run(
                    ["git", "-C", str(project_dir), "show", f"{git_ref}:{norm_path}"],
                    creationflags=NO_WINDOW,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5.0,
                    check=False,
                )
                if res.returncode == 0:
                    return {"task_id": task_id, "path": norm_path, "content": res.stdout, "source": "git_ref"}
            except (OSError, subprocess.SubprocessError):
                continue

    # Fallback to task directory deliverable
    task_dir = (run_dir / "tasks" / task_id).resolve()
    candidate = (task_dir / norm_path).resolve()
    if candidate.is_relative_to(task_dir) and candidate.is_file():
        return {
            "task_id": task_id,
            "path": norm_path,
            "content": candidate.read_text(encoding="utf-8", errors="replace"),
            "source": "task_dir",
        }

    raise FileNotFoundError(f"Snapshot file {norm_path!r} not found for task {task_id!r}")


def _resolve_task_log_path(conn: sqlite3.Connection, run_dir: Path, task_dict: Mapping[str, Any], job_id: str | None = None) -> Path | None:
    if job_id:
        j_row = conn.execute("SELECT log_path FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if j_row and j_row["log_path"] and Path(j_row["log_path"]).is_file():
            return Path(j_row["log_path"])

    lp = task_dict.get("log_path")
    if isinstance(lp, str) and lp and Path(lp).is_file():
        return Path(lp)

    j_rows = conn.execute(
        "SELECT log_path FROM jobs WHERE task_id = ? ORDER BY started_at DESC",
        (task_dict["task_id"],),
    ).fetchall()
    for jr in j_rows:
        if jr["log_path"] and Path(jr["log_path"]).is_file():
            return Path(jr["log_path"])

    fallback = run_dir / "tasks" / str(task_dict["task_id"]) / "job.log"
    return fallback if fallback.is_file() else None


def read_full_task_log(run_dir: Path, task_id: str, *, job_id: str | None = None) -> dict[str, Any]:
    db_path = run_dir / "grove.db"
    if not db_path.is_file():
        raise FileNotFoundError("grove.db not found")

    conn = open_db_readonly(db_path)
    try:
        row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(f"Unknown task_id {task_id!r}")
        log_file = _resolve_task_log_path(conn, run_dir, dict(row), job_id=job_id)
    finally:
        conn.close()

    if log_file is None or not log_file.is_file():
        return {"task_id": task_id, "log": "", "total_lines": 0}

    text = log_file.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    return {"task_id": task_id, "log": text, "total_lines": len(lines)}


def transcript_summary(
    project_dir: Path,
    run_id: str,
    task_id: str,
    *,
    agent_id: str | None = None,
    exclude_agent_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """Where the conversation of the subagent behind one dispatch is, without reading it."""
    location = find_transcript(
        project_dir,
        run_id,
        task_id,
        agent_id=agent_id,
        exclude_agent_ids=exclude_agent_ids,
    )
    if location is None:
        return {"found": False}
    try:
        size_bytes = location.path.stat().st_size
    except OSError:
        size_bytes = 0
    return {
        "found": True,
        "host": location.host,
        "path": str(location.path),
        "matched_by": location.matched_by,
        "size_bytes": size_bytes,
    }


def read_agent_transcript(run_dir: Path, project_dir: Path, run_id: str, task_id: str, dispatch: int) -> dict[str, Any]:
    """The conversation of the subagent that served ``dispatch`` of ``task_id`` (`docs/web/pages.md` §5)."""
    db_path = run_dir / "grove.db"
    conn = open_db_readonly(db_path)
    try:
        rows = conn.execute(
            "SELECT dispatch, agent_session_id FROM dispatches WHERE run_id = ? AND task_id = ?",
            (run_id, task_id),
        ).fetchall()
    finally:
        conn.close()
    target_row = next((dict(r) for r in rows if int(r["dispatch"]) == int(dispatch)), None)
    if target_row is None:
        raise KeyError(f"No dispatch {dispatch} for task {task_id!r} in run {run_id!r}")
    sibling_agent_ids = [
        str(r["agent_session_id"])
        for r in rows
        if int(r["dispatch"]) != int(dispatch) and r["agent_session_id"]
    ]

    location = find_transcript(
        project_dir,
        run_id,
        task_id,
        agent_id=target_row.get("agent_session_id"),
        exclude_agent_ids=sibling_agent_ids,
    )
    payload: dict[str, Any] = {"task_id": task_id, "dispatch": int(dispatch), "found": False, "messages": []}
    if location is not None:
        payload = {**read_transcript(location), "task_id": task_id, "dispatch": int(dispatch)}
    return payload


def build_task_detail(run_dir: Path, project_dir: Path, run_id: str, task_id: str) -> dict[str, Any]:
    """Assemble full Task Inspector payload (`docs/web/pages.md` §4)."""
    db_path = run_dir / "grove.db"
    conn = open_db_readonly(db_path)
    try:
        row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(f"Unknown task_id {task_id!r}")
        td = dict(row)
        disp_rows = conn.execute(
            "SELECT * FROM dispatches WHERE run_id = ? AND task_id = ? ORDER BY dispatch ASC",
            (run_id, task_id),
        ).fetchall()
        log_file = _resolve_task_log_path(conn, run_dir, td)
    finally:
        conn.close()

    task_dir = run_dir / "tasks" / task_id
    latest_order_path = task_dir / "order.md"
    latest_order_md = (
        latest_order_path.read_text(encoding="utf-8", errors="replace") if latest_order_path.is_file() else ""
    )

    disp_dicts = [dict(dr) for dr in disp_rows]
    dispatches: list[dict[str, Any]] = []
    for dd in disp_dicts:
        d_num = int(dd["dispatch"])
        op = Path(dd["order_path"]) if dd.get("order_path") else (task_dir / "orders" / f"dispatch-{d_num}.md")
        arch_op = task_dir / "orders" / f"dispatch-{d_num}.md"
        order_txt = ""
        if arch_op.is_file():
            order_txt = arch_op.read_text(encoding="utf-8", errors="replace")
        elif op.is_file():
            order_txt = op.read_text(encoding="utf-8", errors="replace")
        dispatch_info: dict[str, Any] = {
            "dispatch": d_num,
            "status": dd.get("status"),
            "summary": dd.get("summary") or "",
            "error_reason": dd.get("error_reason"),
            "error_message": dd.get("error_message"),
            "started_at": dd.get("started_at"),
            "finished_at": dd.get("finished_at"),
            "duration_seconds": dd.get("duration_seconds"),
            "agent_session_id": dd.get("agent_session_id"),
            "order_md": order_txt,
            # The same text set out for the reading view; empty when there is no order
            "order_html": render_document(order_txt) if order_txt else "",
        }
        if str(td.get("kind")) == "agent":
            sib_ids = [
                str(other["agent_session_id"])
                for other in disp_dicts
                if int(other["dispatch"]) != d_num and other.get("agent_session_id")
            ]
            dispatch_info["transcript"] = transcript_summary(
                project_dir,
                run_id,
                task_id,
                agent_id=dd.get("agent_session_id"),
                exclude_agent_ids=sib_ids,
            )
        dispatches.append(dispatch_info)

    deliv_names = _safe_json_loads(td.get("deliverables_json"), [])
    deliverables: list[dict[str, Any]] = []
    if isinstance(deliv_names, list):
        for rel in deliv_names:
            if not isinstance(rel, str):
                continue
            fp = task_dir / rel
            exists = fp.is_file()
            deliverables.append(
                {
                    "path": rel,
                    "exists": exists,
                    "size_bytes": fp.stat().st_size if exists else 0,
                }
            )

    raw_diff = _read_raw_diff_for_task(
        run_dir,
        project_dir,
        run_id,
        task_id,
        patch_path_str=td.get("patch_path"),
        base_commit=td.get("base_commit"),
        head_commit=td.get("head_commit"),
    )
    parsed_files = parse_unified_diff(raw_diff)
    changed_files = [
        {"path": f["path"], "additions": f["additions"], "deletions": f["deletions"]}
        for f in parsed_files
    ]

    log_tail = ""
    log_total = 0
    if log_file is not None and log_file.is_file():
        all_lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        log_total = len(all_lines)
        log_tail = "\n".join(all_lines[-40:])

    started_at = td.get("started_at")
    finished_at = td.get("finished_at")
    duration = (
        max(0.0, float(finished_at) - float(started_at))
        if (isinstance(started_at, (int, float)) and isinstance(finished_at, (int, float)))
        else None
    )

    has_apply_target = str(td.get("kind")) == "agent" and str(td.get("status")) == "done" and (
        bool(td.get("head_commit"))
        or bool(changed_files)
        or any(d["exists"] and not str(d["path"]).lower().endswith(".json") for d in deliverables)
    )

    return {
        "task_id": td["task_id"],
        "name": td["name"],
        "kind": td["kind"],
        "role": td.get("role"),
        "status": td["status"],
        "dispatch_count": td.get("dispatch_count", 0),
        "started_at": started_at,
        "finished_at": finished_at,
        "duration": duration,
        "summary": td.get("summary") or "",
        "error_reason": td.get("error_reason"),
        "error_message": td.get("error_message"),
        "matched_line": td.get("matched_line"),
        "meta": _safe_json_loads(td.get("meta_json"), {}),
        "order_md": latest_order_md,
        "dispatches": dispatches,
        "deliverables": deliverables,
        "changed_files": changed_files,
        "diff_stat": td.get("diff_stat") or "",
        "apply_command": f"grove apply {run_id} {task_id} --in-place" if has_apply_target else None,
        "log_tail": log_tail,
        "log_total_lines": log_total,
        "has_more_log": log_total > 40,
    }


def build_run_payload(
    run_dir: Path,
    *,
    project_name: str | None = None,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Read ``grove.db`` (`mode=ro`) and ``views.json`` into the complete 5-tab UI payload."""
    db_path = run_dir / "grove.db"
    conn = open_db_readonly(db_path)
    try:
        run_row = conn.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT 1").fetchone()
        if run_row is None:
            raise KeyError(f"No run row found in {db_path}")
        rd = dict(run_row)
        run_id = str(rd["run_id"])
        task_rows = [dict(r) for r in conn.execute("SELECT * FROM tasks WHERE run_id = ? ORDER BY created_at ASC, task_id ASC", (run_id,)).fetchall()]
        event_rows = [dict(r) for r in conn.execute("SELECT * FROM events WHERE run_id = ? ORDER BY seq DESC", (run_id,)).fetchall()]
    finally:
        conn.close()

    proj_dir = Path(rd.get("project_dir") or run_dir.parents[2])
    resolved_proj_name = project_name or proj_dir.name
    config = _safe_json_loads(rd.get("config_json"), {})
    inputs = config.get("inputs") if isinstance(config.get("inputs"), Mapping) else {}
    goal = str(inputs.get("goal") or config.get("goal") or "")
    if not goal.strip():
        goal = _fallback_goal_from_inputs(inputs)

    # Task counts & normalized task records
    counts = {"total": len(task_rows), "done": 0, "running": 0, "ready": 0, "failed": 0, "cancelled": 0, "in_flight": 0}
    all_tasks: list[dict[str, Any]] = []
    for t in task_rows:
        st = str(t.get("status") or "ready")
        if st in counts:
            counts[st] += 1
        started_at = t.get("started_at")
        finished_at = t.get("finished_at")
        dur = (
            max(0.0, float(finished_at) - float(started_at))
            if (isinstance(started_at, (int, float)) and isinstance(finished_at, (int, float)))
            else None
        )
        t_delivs = _safe_json_loads(t.get("deliverables_json"), [])
        has_artifact = bool(t.get("head_commit")) or any(
            isinstance(x, str) and not x.lower().endswith(".json") for x in (t_delivs if isinstance(t_delivs, list) else ())
        )
        all_tasks.append(
            {
                "task_id": t["task_id"],
                "name": t["name"],
                "kind": t["kind"],
                "role": t.get("role"),
                "status": st,
                "dispatch_count": int(t.get("dispatch_count") or 0),
                "summary": t.get("summary") or "",
                "error_reason": t.get("error_reason"),
                "error_message": t.get("error_message"),
                "matched_line": t.get("matched_line"),
                "created_at": t.get("created_at"),
                "started_at": started_at,
                "finished_at": finished_at,
                "duration": dur,
                "has_artifact": has_artifact,
                "meta": _safe_json_loads(t.get("meta_json"), {}),
            }
        )
    counts["in_flight"] = counts["running"] + counts["ready"]

    status = str(rd.get("status") or "running")
    status_sentence = build_status_sentence(
        status,
        running_tasks=counts["running"],
        ready_tasks=counts["ready"],
        headline=str(rd.get("headline") or ""),
        finish_reason=rd.get("finish_reason"),
        finish_summary=rd.get("finish_summary"),
        attention_message=rd.get("attention_message"),
    )

    wall_s = float(rd.get("wall_seconds") or 0.0)
    active_s = float(rd.get("active_seconds") or 0.0)
    agent_s = float(rd.get("agent_seconds") or 0.0)
    res_secs = _safe_json_loads(rd.get("resource_seconds_json"), {})
    if not isinstance(res_secs, dict):
        res_secs = {}

    # Budget evaluation ("不限" with no bar when unset!)
    run_cfg = config.get("run") if isinstance(config.get("run"), Mapping) else {}
    budget_cfg = run_cfg.get("budget") if isinstance(run_cfg.get("budget"), Mapping) else (config.get("budget") if isinstance(config.get("budget"), Mapping) else {})
    budget_items: list[dict[str, Any]] = []
    if isinstance(budget_cfg, Mapping):
        if budget_cfg.get("walltime"):
            try:
                lim = parse_duration_seconds(budget_cfg["walltime"])
                budget_items.append(
                    {
                        "label": "墙钟",
                        "percent": (wall_s / lim) * 100.0,
                        "exceeded": wall_s > lim,
                        "display": f"{_fmt_short_duration(wall_s)} / {_fmt_short_duration(lim)}",
                    }
                )
            except (ValueError, TypeError):
                pass
        if budget_cfg.get("active_time"):
            try:
                lim = parse_duration_seconds(budget_cfg["active_time"])
                budget_items.append(
                    {
                        "label": "活跃",
                        "percent": (active_s / lim) * 100.0,
                        "exceeded": active_s > lim,
                        "display": f"{_fmt_short_duration(active_s)} / {_fmt_short_duration(lim)}",
                    }
                )
            except (ValueError, TypeError):
                pass
        if isinstance(budget_cfg.get("tasks"), int) and budget_cfg["tasks"] > 0:
            lim_t = int(budget_cfg["tasks"])
            budget_items.append(
                {
                    "label": "任务",
                    "percent": (counts["total"] / lim_t) * 100.0,
                    "exceeded": counts["total"] > lim_t,
                    "display": f"{counts['total']} / {lim_t}",
                }
            )

    # Panels validation & 2-layer destination routing (`docs/web/pages.md` §3)
    valid_panels, dropped_issues = _load_views_and_validate(run_dir)
    pinned_stats = extract_pinned_stats(valid_panels)
    pinned_stats_html = render_stats({"items": pinned_stats}, span=2) if pinned_stats else ""
    prog_text, best_text = _summarize_pinned_for_home(
        pinned_stats, done_tasks=counts["done"], total_tasks=counts["total"]
    )

    overview_markdown: list[str] = []
    table_panels: list[str] = []
    chart_panels: list[str] = []
    process_panel: dict[str, Any] | None = None

    for p in valid_panels:
        pt = p["type"]
        if pt == PanelType.MARKDOWN:
            overview_markdown.append(render_panel(p))
        elif pt == PanelType.TABLE:
            table_panels.append(render_panel(p))
        elif pt in (PanelType.STEPS, PanelType.LINEAGE):
            if process_panel is None:
                process_panel = p
        else:
            chart_panels.append(render_panel(p))

    if process_panel is not None:
        name_nodes_after_their_plans(process_panel, run_dir, all_tasks)

    # Build Process Canvas & Overview compact Process Strip
    process_strip: list[dict[str, str]] = []
    if process_panel is not None and process_panel["type"] == PanelType.STEPS:
        svg_html, legend_html = render_panel_svg(process_panel, width=820)
        steps_list = process_panel["data"].get("steps") or []
        running_steps = [str(s.get("title") or s["id"]) for s in steps_list if s.get("status") == "running"]
        failed_steps = [str(s.get("title") or s["id"]) for s in steps_list if s.get("status") == "failed"]
        now_label = (
            f"正在执行 {', '.join(running_steps)}"
            if running_steps
            else (f"出错于 {', '.join(failed_steps)}" if failed_steps else ("全部完成" if status == "finished" else status_sentence))
        )
        for idx, s in enumerate(steps_list):
            process_strip.append(
                {
                    "label": f"{idx + 1}. {s.get('title') or s['id']}",
                    "status": str(s.get("status") or "pending"),
                }
            )
        process_canvas = {
            "kind": "steps",
            "title": str(process_panel.get("title") or "步骤流程"),
            "now_label": now_label,
            "svg_html": svg_html,
            "legend_html": legend_html,
        }
    elif process_panel is not None and process_panel["type"] == PanelType.LINEAGE:
        svg_html, legend_html = render_panel_svg(process_panel, width=880)
        nodes_list = process_panel["data"].get("nodes") or []
        # A node a method marks ``clickable: false`` is no candidate (the start node of a tree): not counted
        counted = [n for n in nodes_list if n.get("clickable") is not False]
        best_nid = process_panel["data"].get("best")
        running_n = sum(1 for n in counted if n.get("state") == "running")
        done_n = sum(1 for n in counted if n.get("state") == "done")
        now_parts = [f"已完成 {done_n} 个节点"]
        if running_n > 0:
            now_parts.append(f"{running_n} 个进行中")
        if best_nid:
            now_parts.append(f"当前最优 {best_nid}")
        for n in counted[-8:]:
            full_label = str(n.get("name") or n.get("label") or n["id"])
            process_strip.append(
                {
                    # A node's name says what it set out to do; the bare id is only the fallback
                    "label": full_label if len(full_label) <= 22 else f"{full_label[:21]}…",
                    "title": full_label,
                    "status": str(n.get("state") or "done"),
                }
            )
        process_canvas = {
            "kind": "lineage",
            "title": str(process_panel.get("title") or "候选树"),
            "now_label": " · ".join(now_parts),
            "svg_html": svg_html,
            "legend_html": legend_html,
        }
    else:
        groups_map: dict[str, dict[str, Any]] = {}
        for t in all_tasks:
            g = groups_map.setdefault(
                t["name"],
                {"name": t["name"], "done": 0, "running": 0, "ready": 0, "failed": 0, "cancelled": 0},
            )
            if t["status"] in g:
                g[t["status"]] += 1
        groups = list(groups_map.values())
        svg_html, legend_html = render_task_strip(groups, width=820)
        for g in groups:
            st = "running" if (g["running"] + g["ready"]) > 0 else ("failed" if g["failed"] > 0 and g["done"] == 0 else "done")
            process_strip.append({"label": f"{g['name']} ({g['done']}/{g['done'] + g['running'] + g['ready'] + g['failed']})", "status": st})
        process_canvas = {
            "kind": "task_strip",
            "title": "任务分组带",
            "now_label": status_sentence,
            "svg_html": svg_html,
            "legend_html": legend_html,
        }

    done_tasks_sorted = sorted(
        (t for t in all_tasks if t["status"] == "done"),
        key=lambda item: float(item.get("finished_at") or item.get("created_at") or 0.0),
        reverse=True,
    )
    active_tasks = [t for t in all_tasks if t["status"] in ("running", "ready")]
    failed_tasks = sorted(
        (t for t in all_tasks if t["status"] == "failed"),
        key=lambda item: float(item.get("finished_at") or item.get("created_at") or 0.0),
        reverse=True,
    )
    latest_error = (
        {
            "task_id": failed_tasks[0]["task_id"],
            "reason": failed_tasks[0].get("error_reason") or "failed",
            "message": failed_tasks[0].get("error_message") or failed_tasks[0].get("matched_line") or "任务失败",
        }
        if failed_tasks
        else None
    )

    events_out: list[dict[str, Any]] = []
    unused_notes: list[dict[str, Any]] = []
    for ev in event_rows:
        payload = _safe_json_loads(ev.get("payload_json"), {})
        summary = ""
        if isinstance(payload, Mapping):
            summary = str(
                payload.get("summary")
                or payload.get("text")
                or payload.get("message")
                or payload.get("reason")
                or ""
            )
        events_out.append(
            {
                "seq": ev["seq"],
                "kind": ev["kind"],
                "task_id": ev.get("task_id"),
                "delivered": bool(ev.get("delivered")),
                "created_at": ev.get("created_at"),
                "summary": summary,
            }
        )
        if ev["kind"] == "note" and not bool(ev.get("delivered")):
            unused_notes.append({"seq": ev["seq"], "text": summary, "created_at": ev.get("created_at")})

    return {
        "project_id": project_id or hashlib.sha1(str(proj_dir).encode("utf-8")).hexdigest()[:12],
        "project_name": resolved_proj_name,
        "project_dir": str(proj_dir),
        "run_id": run_id,
        "method_name": rd["method_name"],
        "status": status,
        "status_sentence": status_sentence,
        "headline": rd.get("headline") or "",
        "goal": goal,
        "created_at": rd.get("created_at"),
        "updated_at": rd.get("updated_at"),
        "finished_at": rd.get("finished_at"),
        "finish_reason": rd.get("finish_reason"),
        "finish_summary": rd.get("finish_summary"),
        "finish_task_id": rd.get("finish_task_id"),
        "apply_command": (
            f"grove apply {run_id} {str(rd['finish_task_id']).strip()} --in-place"
            if rd.get("finish_task_id") and str(rd.get("finish_task_id")).strip()
            else None
        ),
        "metrics": {
            "wall_seconds": wall_s,
            "active_seconds": active_s,
            "agent_seconds": agent_s,
            "resource_seconds": res_secs,
        },
        "budget": {"unset": len(budget_items) == 0, "items": budget_items},
        "task_counts": counts,
        "progress_text": prog_text,
        "best_text": best_text,
        "pinned_stats": pinned_stats,
        "pinned_stats_html": pinned_stats_html,
        "overview_markdown": overview_markdown,
        "process_canvas": process_canvas,
        "process_strip": process_strip,
        "chart_panels": chart_panels,
        "table_panels": table_panels,
        "dropped_panel_issues": dropped_issues,
        "recent_done_tasks": done_tasks_sorted[:8],
        "active_tasks": active_tasks,
        "latest_error": latest_error,
        "all_tasks": all_tasks,
        "events": events_out,
        "unused_notes": list(reversed(unused_notes)),
        "config_snapshot": config,
    }


class ProjectRegistryReader:
    """Read-only multi-project discovery over ``<GROVE_HOME>/projects/*.json``."""

    def __init__(self, *, grove_home: Path | None = None, default_project_dir: Path | None = None) -> None:
        self._explicit_home = Path(grove_home).resolve() if grove_home is not None else None
        self._default_project_dir = Path(default_project_dir).resolve() if default_project_dir is not None else None

    @property
    def grove_home(self) -> Path:
        return self._explicit_home if self._explicit_home is not None else resolve_grove_home()

    def discover_projects(self) -> list[dict[str, Any]]:
        projects_by_dir: dict[str, dict[str, Any]] = {}
        reg_dir = self.grove_home / "projects"
        if reg_dir.is_dir():
            for jf in sorted(reg_dir.glob("*.json")):
                try:
                    data = json.loads(jf.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if not isinstance(data, Mapping):
                    continue
                raw_pdir = data.get("project_dir") or data.get("dir") or data.get("path")
                if not isinstance(raw_pdir, str) or not raw_pdir.strip():
                    continue
                pdir = Path(raw_pdir).resolve()
                key = str(pdir)
                pid = jf.stem
                projects_by_dir[key] = {
                    "project_id": pid,
                    "project_name": str(data.get("project_name") or data.get("name") or pdir.name),
                    "project_dir": key,
                    "updated_at": float(data.get("updated_at") or 0.0),
                    "latest_run_id": data.get("latest_run_id"),
                }

        if self._default_project_dir is not None:
            key = str(self._default_project_dir)
            if key not in projects_by_dir and (self._default_project_dir / ".grove" / "runs").is_dir():
                pid = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
                projects_by_dir[key] = {
                    "project_id": pid,
                    "project_name": self._default_project_dir.name,
                    "project_dir": key,
                    "updated_at": 0.0,
                    "latest_run_id": None,
                }

        return list(projects_by_dir.values())

    def list_runs(self, *, project_filter: str | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        projects = self.discover_projects()
        runs_summary: list[dict[str, Any]] = []

        for proj in projects:
            if project_filter and project_filter not in (proj["project_id"], proj["project_dir"], proj["project_name"]):
                continue
            runs_root = Path(proj["project_dir"]) / ".grove" / "runs"
            if not runs_root.is_dir():
                continue
            for rdir in sorted(runs_root.iterdir()):
                db_path = rdir / "grove.db"
                if not rdir.is_dir() or not db_path.is_file():
                    continue
                try:
                    snap = build_run_payload(
                        rdir,
                        project_name=proj["project_name"],
                        project_id=proj["project_id"],
                    )
                except (sqlite3.Error, KeyError, OSError):
                    continue
                runs_summary.append(
                    {
                        "project_id": snap["project_id"],
                        "project_name": snap["project_name"],
                        "project_dir": snap["project_dir"],
                        "run_id": snap["run_id"],
                        "method_name": snap["method_name"],
                        "goal": snap["goal"],
                        "status": snap["status"],
                        "status_sentence": snap["status_sentence"],
                        "progress_text": snap["progress_text"],
                        "best_text": snap["best_text"],
                        "updated_at": float(snap.get("updated_at") or 0.0),
                    }
                )

        # Sort active/running runs FIRST, then by updated_at descending (`docs/web/pages.md` §2.1)
        runs_summary.sort(
            key=lambda r: (_ACTIVE_STATUS_ORDER.get(str(r["status"]), 9), -float(r.get("updated_at") or 0.0))
        )
        return projects, runs_summary

    def locate_run_dir(self, run_id: str, *, project_filter: str | None = None) -> tuple[Path, Path, str, str]:
        """Return ``(run_dir, project_dir, project_name, project_id)`` for ``run_id``."""
        if not run_id or "/" in run_id or "\\" in run_id or ".." in run_id:
            raise KeyError(f"Invalid run_id {run_id!r}")
        for proj in self.discover_projects():
            if project_filter and project_filter not in (proj["project_id"], proj["project_dir"], proj["project_name"]):
                continue
            pdir = Path(proj["project_dir"])
            candidate = pdir / ".grove" / "runs" / run_id
            if (candidate / "grove.db").is_file():
                return candidate, pdir, proj["project_name"], proj["project_id"]
        raise KeyError(f"Run {run_id!r} not found")


class GroveWebServer(ThreadingHTTPServer):
    """Multi-threaded read-only HTTP server exposing ``.host``, ``.port``, and ``.url``."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        registry: ProjectRegistryReader,
    ) -> None:
        self.registry = registry
        super().__init__(server_address, _GroveRequestHandler)

    @property
    def host(self) -> str:
        addr = self.server_address[0]
        return addr.decode("utf-8") if isinstance(addr, bytes) else str(addr)

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    @property
    def url(self) -> str:
        connect_host = "127.0.0.1" if self.host in ("0.0.0.0", "::") else self.host
        return f"http://{connect_host}:{self.port}"


class _GroveRequestHandler(BaseHTTPRequestHandler):
    server: GroveWebServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, body: bytes, content_type: str, status: int = HTTPStatus.OK, *, cache: str = "no-cache") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        raw_path = urllib.parse.unquote(parsed.path)
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)

        def q1(key: str) -> str | None:
            vals = query.get(key)
            return vals[0] if vals else None

        try:
            if raw_path in ("/", "/index.html"):
                index_bytes = (STATIC_DIR / "index.html").read_bytes()
                self._send_bytes(index_bytes, "text/html; charset=utf-8")
                return

            if raw_path == "/static/tokens.css":
                css_bytes = chart_css(inline_fonts=False, font_url_prefix="/static/fonts").encode("utf-8")
                self._send_bytes(css_bytes, "text/css; charset=utf-8")
                return

            if raw_path.startswith("/static/"):
                rel_raw = raw_path[len("/static/") :]
                # Immediate segment check against ../ before path normalization
                if not rel_raw or ".." in rel_raw.replace("\\", "/").split("/"):
                    self._send_json({"error": "Forbidden path"}, status=HTTPStatus.FORBIDDEN)
                    return
                static_root = STATIC_DIR.resolve()
                target = (static_root / rel_raw).resolve()
                if not target.is_relative_to(static_root) or not target.is_file():
                    self._send_json({"error": "Asset not found"}, status=HTTPStatus.NOT_FOUND)
                    return
                mime = _MIME_TYPES.get(target.suffix.lower(), "application/octet-stream")
                cache_hdr = "public, max-age=86400" if target.suffix.lower() == ".woff2" else "no-cache"
                self._send_bytes(target.read_bytes(), mime, cache=cache_hdr)
                return

            reg = self.server.registry

            if raw_path == "/api/health":
                self._send_json(
                    {
                        "ok": True,
                        "pid": os.getpid(),
                        "version": PACKAGE_VERSION,
                        "grove_home": str(reg.grove_home.resolve()),
                    }
                )
                return

            if raw_path == "/api/projects":
                projects, runs = reg.list_runs()
                self._send_json({"projects": projects, "runs": runs})
                return

            if raw_path == "/api/runs":
                _, runs = reg.list_runs(project_filter=q1("project"))
                self._send_json({"runs": runs})
                return

            if raw_path == "/api/run":
                run_id = q1("run_id")
                if not run_id:
                    self._send_json({"error": "Missing run_id"}, status=HTTPStatus.BAD_REQUEST)
                    return
                run_dir, _, proj_name, proj_id = reg.locate_run_dir(run_id, project_filter=q1("project"))
                self._send_json(build_run_payload(run_dir, project_name=proj_name, project_id=proj_id))
                return

            if raw_path == "/api/task":
                run_id, task_id = q1("run_id"), q1("task_id")
                if not run_id or not task_id:
                    self._send_json({"error": "Missing run_id or task_id"}, status=HTTPStatus.BAD_REQUEST)
                    return
                run_dir, proj_dir, _, _ = reg.locate_run_dir(run_id, project_filter=q1("project"))
                self._send_json(build_task_detail(run_dir, proj_dir, run_id, task_id))
                return

            if raw_path == "/api/job-log":
                run_id, task_id = q1("run_id"), q1("task_id")
                if not run_id or not task_id:
                    self._send_json({"error": "Missing run_id or task_id"}, status=HTTPStatus.BAD_REQUEST)
                    return
                run_dir, _, _, _ = reg.locate_run_dir(run_id, project_filter=q1("project"))
                self._send_json(read_full_task_log(run_dir, task_id, job_id=q1("job_id")))
                return

            if raw_path == "/api/agent-transcript":
                run_id, task_id, raw_dispatch = q1("run_id"), q1("task_id"), q1("dispatch")
                if not run_id or not task_id or raw_dispatch is None:
                    self._send_json({"error": "Missing run_id, task_id or dispatch"}, status=HTTPStatus.BAD_REQUEST)
                    return
                dispatch_num = int(raw_dispatch)
                run_dir, proj_dir, _, _ = reg.locate_run_dir(run_id, project_filter=q1("project"))
                self._send_json(read_agent_transcript(run_dir, proj_dir, run_id, task_id, dispatch_num))
                return

            if raw_path == "/api/diff":
                run_id, task_id = q1("run_id"), q1("task_id")
                if not run_id or not task_id:
                    self._send_json({"error": "Missing run_id or task_id"}, status=HTTPStatus.BAD_REQUEST)
                    return
                run_dir, proj_dir, _, _ = reg.locate_run_dir(run_id, project_filter=q1("project"))
                self._send_json(read_task_diff(run_dir, proj_dir, run_id, task_id))
                return

            if raw_path == "/api/file":
                run_id, task_id, rel_file = q1("run_id"), q1("task_id"), q1("path")
                if not run_id or not task_id or not rel_file:
                    self._send_json({"error": "Missing run_id, task_id, or path"}, status=HTTPStatus.BAD_REQUEST)
                    return
                run_dir, proj_dir, _, _ = reg.locate_run_dir(run_id, project_filter=q1("project"))
                self._send_json(read_task_file(run_dir, proj_dir, run_id, task_id, rel_file))
                return

            self._send_json({"error": f"Unknown route {raw_path!r}"}, status=HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        except (KeyError, FileNotFoundError) as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self._send_json({"error": f"Internal read error: {exc}"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)


def create_server(
    *,
    project_dir: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 0,
    grove_home: Path | None = None,
) -> GroveWebServer:
    """Create and bind a ``GroveWebServer`` instance without blocking the calling thread."""
    registry = ProjectRegistryReader(grove_home=grove_home, default_project_dir=project_dir)
    return GroveWebServer((host, port), registry)


def write_web_metadata(srv: GroveWebServer, *, grove_home: Path | None = None) -> Path:
    """Atomically record ``<grove_home>/web.json`` for ``WebExporter.ensure_server`` discovery."""
    home = (Path(grove_home) if grove_home is not None else srv.registry.grove_home).resolve()
    home.mkdir(parents=True, exist_ok=True)
    meta_path = home / "web.json"
    payload = {
        "host": "127.0.0.1" if srv.host in ("0.0.0.0", "::") else srv.host,
        "port": srv.port,
        "url": srv.url,
        "pid": os.getpid(),
        "grove_home": str(home),
        "started_at": time.time(),
    }
    fd, tmp_name = tempfile.mkstemp(prefix=".web-", suffix=".json", dir=str(home))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        replace_file(tmp_name, meta_path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return meta_path


def run_server(
    *,
    project_dir: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 0,
    grove_home: Path | None = None,
) -> int:
    """Run the blocking read-only Grove Web server until SIGINT/SIGTERM."""
    from grove.plot.export import _probe_live_server

    resolved_gh = Path(grove_home).resolve() if grove_home is not None else resolve_grove_home()
    live = _probe_live_server(resolved_gh)
    if live is not None and (port == 0 or live[1] == port):
        print(f"Grove Web Dashboard already running at http://{live[0]}:{live[1]}/", flush=True)
        return 0

    srv = create_server(project_dir=project_dir, host=host, port=port, grove_home=resolved_gh)
    wrote_meta = False
    meta_path = resolved_gh / "web.json"
    if live is None:
        meta_path = write_web_metadata(srv, grove_home=resolved_gh)
        wrote_meta = True
    bound_host, bound_port = srv.server_address[0], int(srv.server_address[1])
    display_host = "127.0.0.1" if bound_host in ("0.0.0.0", "::", "") else bound_host
    print(f"Grove Web Dashboard listening on http://{display_host}:{bound_port}/", flush=True)

    def _handle_stop(signum: int, frame: Any) -> None:  # noqa: ARG001
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _handle_stop)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        if wrote_meta and meta_path.is_file():
            try:
                cur = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(cur, dict) and cur.get("pid") == os.getpid():
                    meta_path.unlink()
            except (OSError, ValueError):
                pass
    return 0


# Convenient alias for CLI wiring
serve = run_server


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m grove.web.server")
    parser.add_argument("--project-dir", type=Path, default=None)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--grove-home", type=Path, default=None)
    args = parser.parse_args(list(argv) if argv is not None else None)
    return run_server(
        project_dir=args.project_dir,
        host=args.host,
        port=args.port,
        grove_home=args.grove_home,
    )


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "GroveWebServer",
    "ProjectRegistryReader",
    "build_run_payload",
    "build_status_sentence",
    "build_task_detail",
    "create_server",
    "main",
    "open_db_readonly",
    "parse_unified_diff",
    "read_agent_transcript",
    "read_full_task_log",
    "read_task_diff",
    "read_task_file",
    "run_server",
    "serve",
    "transcript_summary",
    "validate_safe_rel_path",
    "write_web_metadata",
]
