"""The single-file page a run leaves behind: everything the offline page reads of one run
(``build_archive_bundle``) and the document that carries it (``archive_html``)."""


from __future__ import annotations

import html
import json
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from grove.host.transcripts import TranscriptLocation, read_transcript
from grove.plot.tokens import STATIC_DIR, chart_css
from grove.web.canvas import DEFAULT_CHART_UNITS, half_chart_width
from grove.web.detail import build_task_detail, enrich_transcript, read_full_task_log
from grove.web.diffs import read_task_file
from grove.web.documents import read_run_document
from grove.web.media import collect_archive_media
from grove.web.node_panels import load_all_node_panels
from grove.web.payload import build_run_payload, run_config

# The page's scripts, one file per part; they share one global object and load in name order
JS_DIR: Final[Path] = STATIC_DIR / "js"

# The libraries the page loads first (morphdom, highlight.js, markdown-it, DOMPurify): browser builds as published
VENDOR_DIR: Final[Path] = STATIC_DIR / "vendor"

# A drawing in the archive is laid out for this width: the page cannot ask for its own (no server behind it)
ARCHIVE_CHART_UNITS: Final[int] = DEFAULT_CHART_UNITS

# ... and a half-width card, laid out as the server lays one out
ARCHIVE_HALF_UNITS: Final[int] = half_chart_width(ARCHIVE_CHART_UNITS)

# A task's log is carried whole up to this many lines, so the reading view shows it offline
ARCHIVE_LOG_LINES: Final[int] = 2000

# A transcript or a file larger than this is left out of the archive; the page says so instead of showing nothing
ARCHIVE_TRANSCRIPT_BYTES: Final[int] = 1_500_000

ARCHIVE_FILE_CHARS: Final[int] = 120_000

ARCHIVE_FILES_PER_TASK: Final[int] = 16

# How many tasks are read at once while the page is built. Most of the time of a task is spent waiting for git
# (one process for its diff and one per file it changed), during which the interpreter is free for the next
# task: a 101-task run reads its tasks in 2 s instead of 8.
ARCHIVE_READ_WORKERS: Final[int] = 8

# What the archive's home row carries of the run: the columns of the home table
_HOME_ROW_KEYS: tuple[str, ...] = (
    "project_id",
    "project_name",
    "project_dir",
    "run_id",
    "method_name",
    "goal",
    "status",
    "status_sentence",
    "progress_text",
    "best_text",
    "updated_at",
)


def front_end_scripts() -> str:
    """The page's scripts as one text, in the order the page loads them (``index.html`` lists the same files):
    the libraries under ``vendor/`` first, then the page's own parts in name order."""
    files = [*sorted(VENDOR_DIR.glob("*.js")), *sorted(JS_DIR.glob("*.js"))]
    return "\n;\n".join(path.read_text(encoding="utf-8") for path in files)


def page_css(*, inline_fonts: bool) -> str:
    """Everything the page is styled with: fonts, tokens, the chart rules and the shell's stylesheet."""
    return chart_css(inline_fonts=inline_fonts) + "\n" + (STATIC_DIR / "styles.css").read_text(encoding="utf-8")


def _log_reading(log_info: Mapping[str, Any]) -> dict[str, Any] | None:
    """A task's log as the reading view shows it; ``None`` for one too long to carry."""
    if int(log_info["total_lines"]) > ARCHIVE_LOG_LINES:
        return None
    return {
        "log": log_info["log"],
        "start_line": int(log_info["start_line"]),
        "total_lines": int(log_info["total_lines"]),
        "truncated": bool(log_info.get("truncated")),
    }


def _transcript_entry(task_id: str, dispatch: Mapping[str, Any]) -> dict[str, Any] | None:
    """What the archive carries of one agent dispatch's conversation; ``None`` where no transcript is on file."""
    found = dispatch.get("transcript") or {}
    if not found.get("found"):
        return None
    entry: dict[str, Any] = {
        "found": True,
        "host": found.get("host"),
        "path": found.get("path"),
        "matched_by": found.get("matched_by"),
        "size_bytes": int(found.get("size_bytes") or 0),
        "messages": [],
        "task_id": task_id,
        "dispatch": int(dispatch["dispatch"]),
    }
    if entry["size_bytes"] > ARCHIVE_TRANSCRIPT_BYTES:
        entry["omitted"] = "too_large"
        return entry
    # The same reading view as live: prose as Markdown, the time each step took, tokens
    location = TranscriptLocation(
        str(found.get("host") or ""),
        Path(str(found["path"])),
        str(found.get("matched_by") or "order_path"),
    )
    return {
        **enrich_transcript(read_transcript(location, max_messages=1500)),
        "task_id": task_id,
        "dispatch": int(dispatch["dispatch"]),
    }


def _task_transcripts(task_id: str, detail: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The conversation of every agent dispatch of a task whose transcript can be found, by dispatch number."""
    if detail.get("kind") != "agent":
        return {}
    out: dict[str, dict[str, Any]] = {}
    for dispatch in detail.get("dispatches") or []:
        entry = _transcript_entry(task_id, dispatch)
        if entry is not None:
            out[str(dispatch["dispatch"])] = entry
    return out


def _read_files(
    run_dir: Path,
    project_dir: Path,
    run_id: str,
    task_id: str,
    paths: Iterable[str],
    *,
    deliverable_paths: frozenset[str] = frozenset(),
) -> dict[str, str]:
    """The text of these files as a task left them: at most ``ARCHIVE_FILES_PER_TASK``, none too long."""
    out: dict[str, str] = {}
    for rel in list(paths)[:ARCHIVE_FILES_PER_TASK]:
        try:
            snapshot = read_task_file(
                run_dir,
                project_dir,
                run_id,
                task_id,
                rel,
                prefer_task_dir=rel in deliverable_paths,
            )
        except (OSError, ValueError, KeyError):
            continue
        if len(snapshot["content"]) <= ARCHIVE_FILE_CHARS:
            out[rel] = snapshot["content"]
    return out


@dataclass(frozen=True)
class _TaskReading:
    """What one task gave the archive, in the order the page reads it back."""

    task_id: str
    detail: dict[str, Any]
    transcripts: dict[str, dict[str, Any]]
    files: dict[str, str]


def _task_reading(run_dir: Path, project_dir: Path, run_id: str, task: Mapping[str, Any]) -> _TaskReading:
    """Everything the archive reads of one task: its detail with its whole log, the conversation of its agent
    dispatches, and the files it changed or delivered."""
    tid = str(task["task_id"])
    detail = build_task_detail(run_dir, project_dir, run_id, tid)
    log = _log_reading(read_full_task_log(run_dir, tid))
    if log is not None:
        detail["log_full"] = log
    # Both Git-changed files and task deliverables (deduplicated) stay readable offline
    deliv_set = frozenset(str(entry["path"]) for entry in detail["deliverables"] if entry.get("exists"))
    changed = list(
        dict.fromkeys(str(entry["path"]) for entry in [*detail["parsed_diff"], *detail["deliverables"]])
    )
    return _TaskReading(
        tid,
        detail,
        _task_transcripts(tid, detail),
        _read_files(run_dir, project_dir, run_id, tid, changed, deliverable_paths=deliv_set),
    )


def build_archive_bundle(
    run_dir: Path,
    *,
    project_name: str | None = None,
    project_id: str | None = None,
    chart_width: int = ARCHIVE_CHART_UNITS,
    chart_half_width: int = ARCHIVE_HALF_UNITS,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(run payload, everything the offline page reads)`` for one run.

    Reads each task's detail, its diff and the files it changed or delivered, the conversation of every agent
    dispatch whose transcript is on file, and the documents the run was started from, so the offline page
    answers what the live one does. The tasks are read ``ARCHIVE_READ_WORKERS`` at a time, all of them alike;
    ``progress(done, total)`` is told as each one is read. Whatever the order they finish in, the bundle is the
    one the tasks give in their own order.
    """
    run_dir = Path(run_dir).resolve()
    run_payload = build_run_payload(
        run_dir,
        project_name=project_name,
        project_id=project_id,
        chart_width=chart_width,
        chart_half_width=chart_half_width,
    )
    project_dir, run_id = Path(run_payload["project_dir"]), str(run_payload["run_id"])

    tasks = run_payload["all_tasks"]
    if progress is not None:
        progress(0, len(tasks))
    readings: list[_TaskReading | None] = [None] * len(tasks)
    with ThreadPoolExecutor(max_workers=min(ARCHIVE_READ_WORKERS, max(len(tasks), 1))) as pool:
        futures = [pool.submit(_task_reading, run_dir, project_dir, run_id, task) for task in tasks]
        place_of = {future: index for index, future in enumerate(futures)}
        try:
            for done, future in enumerate(as_completed(futures), 1):
                readings[place_of[future]] = future.result()
                if progress is not None:
                    progress(done, len(futures))
        except BaseException:
            # One task that cannot be read fails the page, as it would one read at a time; the rest is not started
            for other in futures:
                other.cancel()
            raise

    tasks_detail: dict[str, Any] = {}
    files_by_task: dict[str, dict[str, str]] = {}
    # The conversation of every agent dispatch whose transcript can be found, so the archive shows it offline
    transcripts_by_task: dict[str, dict[str, Any]] = {}
    for reading in readings:
        assert reading is not None  # every future was waited for above
        tasks_detail[reading.task_id] = reading.detail
        if reading.transcripts:
            transcripts_by_task[reading.task_id] = reading.transcripts
        if reading.files:
            files_by_task[reading.task_id] = reading.files

    # What the run was started from, as the goal view reads it (``/api/run-doc`` live): the page cannot ask
    # for it while it is offline
    config = run_config(run_dir)
    run_docs = {str(doc["id"]): read_run_document(config, project_dir, str(doc["id"])) for doc in run_payload["docs"]}

    media_data = collect_archive_media(run_dir, run_payload["all_tasks"])
    node_panels = load_all_node_panels(
        run_dir,
        baseline=run_payload.get("baseline"),
        full_units=chart_width,
        half_units=chart_half_width,
    )

    bundle = {
        "generated_at": time.time(),
        "home_row": {key: run_payload[key] for key in _HOME_ROW_KEYS},
        "run": run_payload,
        "tasks_detail": tasks_detail,
        "files": files_by_task,
        "transcripts": transcripts_by_task,
        "run_docs": {doc_id: doc for doc_id, doc in run_docs.items() if doc is not None},
        "media_data": media_data,
        "node_panels": node_panels,
    }
    return run_payload, bundle


def archive_html(bundle: Mapping[str, Any]) -> str:
    """The single-file page of one run: fonts, styles, scripts and the data, in one document."""
    run_payload = bundle["run"]
    run_id = str(run_payload["run_id"])
    inline_css = page_css(inline_fonts=True)
    scripts = front_end_scripts()
    if "</script" in scripts.lower():
        # A library that grew this text would end the page's script block where it stands
        raise ValueError("A script of the page contains the text </script; it cannot be inlined")

    # Escape '</' inside JSON script block so embedded code/markdown can never close <script> prematurely
    safe_json_blob = json.dumps(bundle, ensure_ascii=False).replace("</", "<\\/")
    title = html.escape(f"Grove · {run_payload['project_name']} · {run_id}")
    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"  <title>{title}</title>\n"
        f"  <style>{inline_css}</style>\n"
        "</head>\n"
        "<body>\n"
        '  <div id="app" class="app"></div>\n'
        f'  <script id="grove-archive-data" type="application/json">{safe_json_blob}</script>\n'
        f"  <script>{scripts}</script>\n"
        "</body>\n"
        "</html>\n"
    )


def render_archive_html(run_dir: Path, *, project_name: str | None = None, project_id: str | None = None) -> str:
    """The single-file page of a run as text, for the live page's download (the document a run leaves behind)."""
    _, bundle = build_archive_bundle(run_dir, project_name=project_name, project_id=project_id)
    return archive_html(bundle)


__all__ = [
    "ARCHIVE_CHART_UNITS",
    "ARCHIVE_FILES_PER_TASK",
    "ARCHIVE_FILE_CHARS",
    "ARCHIVE_HALF_UNITS",
    "ARCHIVE_LOG_LINES",
    "ARCHIVE_READ_WORKERS",
    "ARCHIVE_TRANSCRIPT_BYTES",
    "JS_DIR",
    "VENDOR_DIR",
    "archive_html",
    "build_archive_bundle",
    "front_end_scripts",
    "page_css",
    "render_archive_html",
]
