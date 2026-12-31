"""The dashboard over HTTP: a read-only, multi-threaded server that answers the page and its API.

The endpoints read through the other modules of ``grove.web`` (the registry, the payload builders, the task
detail, the archive) and write nothing but ``web.json``, which says where the daemon is. This module is the
protocol only: requests, replies and their caching headers, the content security policy, the static files of
the page, and the command line of ``python -m grove serve``."""


from __future__ import annotations

import argparse
import contextlib
import gzip
import hashlib
import json
import os
import re
import signal
import sys
import time
import traceback
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any

from grove.plot.tokens import STATIC_DIR, chart_css
from grove.spec import PACKAGE_VERSION
from grove.web.archives import FAILED, READY, ArchiveBuild, ArchiveBuilds
from grove.web.baseline import read_baseline
from grove.web.canvas import chart_widths
from grove.web.detail import (
    build_task_detail,
    locate_agent_transcript,
    read_agent_transcript,
    read_full_task_log,
    task_log_file,
)
from grove.web.diffs import read_task_file, read_task_file_bytes, read_task_patch_text, read_work_file_bytes
from grove.web.documents import read_raw_run_document, read_run_document
from grove.web.files import atomic_write_text, file_stamp
from grove.web.media import (
    MediaForbiddenError,
    MediaTooLargeError,
    read_run_structured_preview,
    resolve_run_media_bytes,
)
from grove.web.node_panels import load_node_panels, node_trial_file, safe_node_panel_file
from grove.web.payload import build_run_payload, build_run_summary, run_config
from grove.web.registry import ProjectRegistryReader

# A JSON body is gzipped from this size, for a caller that says it takes gzip
_GZIP_MIN_BYTES: int = 1024
# Level 3: a run's answer of 1 MB gzips in 7 ms instead of 13, for 64 KB on the wire instead of 57
_GZIP_LEVEL: int = 3


# How many runs the comparison page puts side by side at most
_COMPARE_MAX_RUNS: int = 6

# How long a direct request for a run's archive waits for its page to be built; the page itself asks meanwhile
# how far along the build is
_ARCHIVE_WAIT_SECONDS: float = 600.0


_MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".png": "image/png",
}


def _etag_of(stamp: Any) -> str:
    """A strong ETag for anything that can be written as JSON."""
    return '"' + hashlib.sha1(json.dumps(stamp, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:20] + '"'


class GroveWebServer(ThreadingHTTPServer):
    """Multi-threaded read-only HTTP server exposing ``.host``, ``.port``, and ``.url``."""

    daemon_threads = True
    allow_reuse_address = True
    # A page asks for its scripts, styles and fonts over connections of their own, several at a time, while the
    # server may be busy reading a run for another request. The standard queue of five pending connections is
    # too small for that: a connection beyond it is refused, and the page comes up without what it was asking
    # for (``ERR_CONNECTION_REFUSED`` on a script, then a page that never draws itself).
    request_queue_size = 128

    def __init__(
        self,
        server_address: tuple[str, int],
        registry: ProjectRegistryReader,
    ) -> None:
        self.registry = registry
        # The archive pages built for the downloads, one build per run at a time, kept while the run does not change
        self.archive_builds = ArchiveBuilds()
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


# The live page loads its scripts from this origin only; inline ``style`` attributes are how the drawings carry
# their colours, so styles may be inline and scripts may not
_CONTENT_SECURITY_POLICY: str = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
    "connect-src 'self'; font-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


_ARCHIVE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


# What the page gets when the cause is not one it can act on; the cause itself goes to the daemon's output
_INTERNAL_ERROR: str = (
    "The server could not read this request. The cause is in the output of the Grove process that serves this page."
)


class _Request:
    """One GET as the endpoints read it: its path, its parameters and whether it already has an answer."""

    def __init__(self, target: str, if_none_match: str | None) -> None:
        parsed = urllib.parse.urlsplit(target)
        self.path = urllib.parse.unquote(parsed.path)
        self._params = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
        self._if_none_match = if_none_match or ""

    def param(self, key: str) -> str | None:
        """The first value given for ``key``, or ``None`` where it was not given."""
        values = self._params.get(key)
        return values[0] if values else None

    def require(self, *keys: str) -> tuple[str, ...]:
        """The values of parameters an endpoint cannot do without; names the missing ones otherwise."""
        values = [self.param(key) for key in keys]
        missing = [key for key, value in zip(keys, values, strict=True) if not value]
        if missing:
            raise ValueError(f"Missing {' or '.join(missing)}")
        return tuple(values)

    def has(self, etag: str) -> bool:
        """Whether the caller already holds what this ``etag`` stands for (``If-None-Match``)."""
        return any(part.strip() in (etag, f"W/{etag}", "*") for part in self._if_none_match.split(","))


@dataclass(frozen=True)
class _Reply:
    """What an endpoint answers; ``_GroveRequestHandler`` writes it out."""

    body: bytes
    content_type: str
    status: int = HTTPStatus.OK
    etag: str | None = None
    cache: str = "no-cache"
    download: str | None = None
    document: bool = False
    compressible: bool = False  # JSON large enough to be worth gzipping for a caller that takes it
    extra_headers: tuple[tuple[str, str], ...] = ()

    @classmethod
    def json(cls, payload: Any, *, status: int = HTTPStatus.OK, etag: str | None = None) -> _Reply:
        """A JSON body, with Chinese text as it is and not as escapes."""
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return cls(body, "application/json; charset=utf-8", status, etag, compressible=True)

    @classmethod
    def unchanged(cls, etag: str) -> _Reply:
        """``304``: the caller holds this representation already, so there is nothing to send again."""
        return cls(b"", "text/plain", HTTPStatus.NOT_MODIFIED, etag)


def _index_reply() -> _Reply:
    return _Reply((STATIC_DIR / "index.html").read_bytes(), "text/html; charset=utf-8", document=True)


def _tokens_css_reply() -> _Reply:
    css = chart_css(inline_fonts=False, font_url_prefix="/static/fonts").encode("utf-8")
    return _Reply(css, "text/css; charset=utf-8")


def _static_reply(path: str) -> _Reply:
    """A file of the page's own directory, named by its path below ``/static/``; nothing from outside it."""
    rel = path[len("/static/") :].replace("\\", "/")
    root = STATIC_DIR.resolve()
    # Immediate segment check against ../ before path normalization
    if not rel or ".." in rel.split("/"):
        return _Reply.json({"error": "Forbidden path"}, status=HTTPStatus.FORBIDDEN)
    target = (root / rel).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        return _Reply.json({"error": "Asset not found"}, status=HTTPStatus.NOT_FOUND)
    suffix = target.suffix.lower()
    cache = "public, max-age=86400" if suffix == ".woff2" else "no-cache"
    return _Reply(target.read_bytes(), _MIME_TYPES.get(suffix, "application/octet-stream"), cache=cache)


def _locate(reg: ProjectRegistryReader, request: _Request, run_id: str) -> tuple[Path, Path, str, str]:
    """``(run dir, project dir, project name, project id)`` of the run named by ``run_id``."""
    if not run_id:
        raise ValueError("Missing run_id")
    return reg.locate_run_dir(run_id, project_filter=request.param("project"))


_DOWNLOAD_MIME_TYPES: dict[str, str] = {
    ".md": "text/markdown; charset=utf-8",
    ".markdown": "text/markdown; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".jsonl": "application/x-ndjson; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".tsv": "text/tab-separated-values; charset=utf-8",
    ".diff": "text/x-diff; charset=utf-8",
    ".patch": "text/x-diff; charset=utf-8",
    ".py": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
    ".yml": "text/plain; charset=utf-8",
    ".yaml": "text/plain; charset=utf-8",
    ".toml": "text/plain; charset=utf-8",
    ".ini": "text/plain; charset=utf-8",
    ".cfg": "text/plain; charset=utf-8",
    ".sh": "text/plain; charset=utf-8",
    ".js": "text/plain; charset=utf-8",
    ".ts": "text/plain; charset=utf-8",
    ".c": "text/plain; charset=utf-8",
    ".h": "text/plain; charset=utf-8",
    ".cc": "text/plain; charset=utf-8",
    ".cpp": "text/plain; charset=utf-8",
    ".hpp": "text/plain; charset=utf-8",
    ".rs": "text/plain; charset=utf-8",
    ".go": "text/plain; charset=utf-8",
    ".sql": "text/plain; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".pdf": "application/pdf",
}

_DOWNLOAD_HEADERS: tuple[tuple[str, str], ...] = (
    ("Content-Security-Policy", "default-src 'none'"),
    ("X-Content-Type-Options", "nosniff"),
)


def _download_name(stem: str, suffix: str) -> str:
    return f"grove-{_ARCHIVE_NAME_RE.sub('-', stem)}.{suffix}"


def _content_disposition(raw_name: str) -> str:
    """Format an ASCII-safe RFC 5987 ``Content-Disposition: attachment`` header value."""
    leaf = PurePosixPath(str(raw_name or "download").replace("\\", "/")).name or "download"
    cleaned = "".join(ch for ch in leaf if ord(ch) >= 32 and ord(ch) != 127).strip() or "download"
    suffix = PurePosixPath(cleaned).suffix
    stem = cleaned[: len(cleaned) - len(suffix)] if suffix else cleaned
    ascii_stem = _ARCHIVE_NAME_RE.sub("_", stem).strip("._-") or "file"
    ascii_suffix = _ARCHIVE_NAME_RE.sub("", suffix) if suffix else ""
    ascii_name = f"{ascii_stem}{ascii_suffix}"
    if ascii_name == cleaned:
        return f'attachment; filename="{ascii_name}"'
    encoded = urllib.parse.quote(cleaned, safe="")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"


def _download_reply(data: bytes, filename: str) -> _Reply:
    suffix = PurePosixPath(filename).suffix.lower()
    mime = _DOWNLOAD_MIME_TYPES.get(suffix, "application/octet-stream")
    return _Reply(data, mime, download=filename, extra_headers=_DOWNLOAD_HEADERS)


def _api_health(reg: ProjectRegistryReader, _request: _Request) -> _Reply:
    return _Reply.json(
        {"ok": True, "pid": os.getpid(), "version": PACKAGE_VERSION, "grove_home": str(reg.grove_home.resolve())}
    )


def _api_projects(reg: ProjectRegistryReader, request: _Request) -> _Reply:
    etag = _etag_of(reg.list_stamp())
    if request.has(etag):
        return _Reply.unchanged(etag)
    projects, runs = reg.list_runs()
    return _Reply.json({"projects": projects, "runs": runs}, etag=etag)


def _api_compare(reg: ProjectRegistryReader, request: _Request) -> _Reply:
    specs = [part for part in str(request.param("runs") or "").split(",") if part.strip()][:_COMPARE_MAX_RUNS]
    if not specs:
        raise ValueError("Missing runs")
    rows: list[dict[str, Any]] = []
    for spec in specs:
        run_id, _, project_id = spec.partition("@")
        run_dir, _, project_name, pid = reg.locate_run_dir(run_id.strip(), project_filter=(project_id.strip() or None))
        rows.append(build_run_summary(run_dir, project_name=project_name, project_id=pid))
    return _Reply.json({"runs": rows})


def _api_run(reg: ProjectRegistryReader, request: _Request) -> _Reply:
    (run_id,) = request.require("run_id")
    run_dir, _, project_name, pid = _locate(reg, request, run_id)
    full_width, half_width = chart_widths(request.param("w"), request.param("hw"))
    have_canvas = str(request.param("have_canvas") or "").strip()
    stamp = reg.run_stamp(run_dir)
    etag = _etag_of((stamp, full_width, half_width, have_canvas))
    if request.has(etag):
        return _Reply.unchanged(etag)
    # The logs of the running jobs say how far along they are; the registry watches them from now on
    job_logs: list[str] = []
    payload = build_run_payload(
        run_dir,
        project_name=project_name,
        project_id=pid,
        chart_width=full_width,
        chart_half_width=half_width,
        job_logs=job_logs,
        plans_stamp=stamp[1],
    )
    reg.note_status(run_dir, str(payload.get("status") or ""))
    reg.note_job_logs(run_dir, job_logs)
    canvas = payload.get("process_canvas")
    if have_canvas and isinstance(canvas, dict) and canvas.get("canvas_sig") == have_canvas:
        payload = {**payload, "process_canvas": {**canvas, "svg_html": None, "lane_views": None, "unchanged": True}}
    # The stamp now holds the logs just read: it is what the next unchanged answer is known by. The plans
    # were looked at a moment ago in this same answer and are not walked again
    etag = _etag_of((reg.run_stamp(run_dir, plans=stamp[1]), full_width, half_width, have_canvas))
    return _Reply.json(payload, etag=etag)


def _api_run_doc(reg: ProjectRegistryReader, request: _Request) -> _Reply:
    # One of the documents a run was started from: what it is for, its research note, spec, evaluator, config
    (run_id, doc_id) = request.require("run_id", "doc")
    run_dir, proj_dir, _, _ = _locate(reg, request, run_id)
    cfg = run_config(run_dir)
    if request.param("raw") is not None:
        raw_doc = read_raw_run_document(cfg, proj_dir, doc_id)
        if raw_doc is None:
            raise KeyError(f"Run {run_id} has no document {doc_id!r}")
        data, name = raw_doc
        dl_name = f"{_ARCHIVE_NAME_RE.sub('-', run_id)}-goal.md" if doc_id == "goal" else name
        return _download_reply(data, dl_name)
    document = read_run_document(cfg, proj_dir, doc_id)
    if document is None:
        raise KeyError(f"Run {run_id} has no document {doc_id!r}")
    return _Reply.json(document)


def _ask_archive(server: GroveWebServer, request: _Request, run_id: str, *, retry: bool) -> tuple[ArchiveBuild, str]:
    """``(the build to wait for, the download's name)`` of a run's archive.

    The build is the one under way for the run whoever started it, the page already built while the run looked
    as it does now, or a new one; with ``retry``, a build that failed is made anew.
    """
    run_dir, _, project_name, pid = _locate(server.registry, request, run_id)
    build = server.archive_builds.ask(
        run_id,
        run_dir=run_dir,
        # The build itself opens the database to read it: an empty write-ahead log it leaves behind is not the
        # run having changed since the page was built
        stamp=server.registry.run_stamp(run_dir, empty_wal_is_none=True),
        project_name=project_name,
        project_id=pid,
        retry=retry,
    )
    return build, _download_name(run_id, "html")


def _archive_without_page(build: ArchiveBuild) -> _Reply:
    """What a caller that waited for the page gets when there is none: the build failed, or has not ended."""
    if build.state == FAILED:
        return _Reply.json({"error": _INTERNAL_ERROR, **build.status()}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
    return _Reply.json(
        {"error": "The archive of this run is still being built. Ask again in a moment.", **build.status()},
        status=HTTPStatus.SERVICE_UNAVAILABLE,
    )


def _api_archive(server: GroveWebServer, request: _Request) -> _Reply:
    # The single-file page of a run, the same one a finished run writes beside its database. Whoever asks while
    # it is being built waits for the same page; the page asked for again while the run has not changed is the
    # one built before
    (run_id,) = request.require("run_id")
    build, name = _ask_archive(server, request, run_id, retry=True)
    build.wait(_ARCHIVE_WAIT_SECONDS)
    if build.state == READY and build.body is not None:
        return _Reply(build.body, "text/html; charset=utf-8", download=name)
    return _archive_without_page(build)


def _api_archive_build(server: GroveWebServer, request: _Request) -> _Reply:
    # How far along the run's page is. The build is started by the first who asks; the page keeps asking until
    # the page is built, then asks for the download itself. A build that failed is said to be failed until the
    # page asks with ``retry`` (the person clicked the control again)
    (run_id,) = request.require("run_id")
    build, _ = _ask_archive(server, request, run_id, retry=request.param("retry") is not None)
    return _Reply.json(build.status())


def _api_task(reg: ProjectRegistryReader, request: _Request) -> _Reply:
    run_id, task_id = request.require("run_id", "task_id")
    run_dir, proj_dir, _, _ = _locate(reg, request, run_id)
    width, _ = chart_widths(request.param("w"), None)
    # The job's log is among the files the answer is read from, whoever asks first: the run page notes the logs
    # of the running jobs, a task page opened on its own does not
    log_file = task_log_file(run_dir, task_id)
    etag = _etag_of(
        ("task", task_id, width, reg.task_stamp(run_dir, task_id), file_stamp(log_file) if log_file else (0, 0))
    )
    if request.has(etag):
        return _Reply.unchanged(etag)
    return _Reply.json(build_task_detail(run_dir, proj_dir, run_id, task_id, chart_width=width), etag=etag)


def _api_job_log(reg: ProjectRegistryReader, request: _Request) -> _Reply:
    run_id, task_id = request.require("run_id", "task_id")
    job_id = request.param("job_id")
    run_dir, _, _, _ = _locate(reg, request, run_id)
    log_file = task_log_file(run_dir, task_id, job_id=job_id)
    if request.param("raw") is not None:
        # The whole file as it is, for keeping
        if log_file is None or not log_file.is_file():
            raise FileNotFoundError(f"No log file for task {task_id!r}")
        return _Reply(log_file.read_bytes(), "text/plain; charset=utf-8", download=_download_name(task_id, "log"))
    etag = _etag_of(("log", task_id, job_id, file_stamp(log_file) if log_file is not None else (0, 0)))
    if request.has(etag):
        return _Reply.unchanged(etag)
    return _Reply.json(read_full_task_log(run_dir, task_id, job_id=job_id), etag=etag)


def _api_agent_transcript(reg: ProjectRegistryReader, request: _Request) -> _Reply:
    run_id, task_id, dispatch = request.require("run_id", "task_id", "dispatch")
    run_dir, proj_dir, _, _ = _locate(reg, request, run_id)
    location = locate_agent_transcript(run_dir, proj_dir, run_id, task_id, int(dispatch))
    etag = _etag_of(("transcript", task_id, dispatch, file_stamp(location.path) if location is not None else (0, 0)))
    if request.has(etag):
        return _Reply.unchanged(etag)
    return _Reply.json(read_agent_transcript(run_dir, proj_dir, run_id, task_id, int(dispatch)), etag=etag)


def _api_file(reg: ProjectRegistryReader, request: _Request) -> _Reply:
    (run_id,) = request.require("run_id")
    run_dir, proj_dir, _, _ = _locate(reg, request, run_id)
    source = (request.param("source") or "").strip().lower()
    is_raw = request.param("raw") is not None

    if request.param("patch") is not None:
        (task_id,) = request.require("task_id")
        patch_text = read_task_patch_text(run_dir, proj_dir, run_id, task_id)
        if is_raw:
            safe_run = _ARCHIVE_NAME_RE.sub("-", run_id)
            safe_tid = _ARCHIVE_NAME_RE.sub("-", task_id)
            return _download_reply(patch_text.encode("utf-8"), f"{safe_run}-{safe_tid}.patch")
        return _Reply.json({"task_id": task_id, "patch": patch_text})

    if source == "work":
        (rel_file,) = request.require("path")
        data, norm_path = read_work_file_bytes(run_dir, rel_file)
        if is_raw:
            return _download_reply(data, PurePosixPath(norm_path).name)
        return _Reply.json({"path": norm_path, "content": data.decode("utf-8", errors="replace"), "source": "work"})

    task_id, rel_file = request.require("task_id", "path")
    prefer_task = source in ("deliverable", "task", "task_dir")
    if is_raw:
        data, norm_path, _ = read_task_file_bytes(
            run_dir,
            proj_dir,
            run_id,
            task_id,
            rel_file,
            prefer_task_dir=prefer_task,
        )
        return _download_reply(data, PurePosixPath(norm_path).name)
    return _Reply.json(read_task_file(run_dir, proj_dir, run_id, task_id, rel_file, prefer_task_dir=prefer_task))


_SAFE_PREVIEW_TID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _api_task_media(reg: ProjectRegistryReader, request: _Request) -> _Reply:
    run_id, task_id, rel_path = request.require("run_id", "task_id", "path")
    run_dir, _, _, _ = _locate(reg, request, run_id)
    data, mime, headers = resolve_run_media_bytes(run_dir, task_id, rel_path)
    return _Reply(data, mime, extra_headers=tuple(headers.items()))


def _api_node_panels(reg: ProjectRegistryReader, request: _Request) -> _Reply:
    run_id, node_id = request.require("run_id", "node_id")
    run_dir, _, _, _ = _locate(reg, request, run_id)
    full_width, half_width = chart_widths(request.param("w"), request.param("hw"))
    panel_file = safe_node_panel_file(run_dir, node_id)
    if panel_file is None:
        return _Reply.json({"node_id": node_id, "found": False, "panels": [], "issues": []})
    trial_file = node_trial_file(run_dir, node_id)
    etag = _etag_of(
        (
            "node-panels",
            node_id,
            full_width,
            half_width,
            file_stamp(panel_file),
            file_stamp(trial_file) if trial_file else (0, 0),
            file_stamp(run_dir / "baseline.json"),
        )
    )
    if request.has(etag):
        return _Reply.unchanged(etag)
    payload = load_node_panels(
        run_dir,
        node_id,
        baseline=read_baseline(run_dir),
        full_units=full_width,
        half_units=half_width,
    )
    return _Reply.json(payload, etag=etag)


def _api_structured_preview(reg: ProjectRegistryReader, request: _Request) -> _Reply:
    run_id, task_id, rel_path = request.require("run_id", "task_id", "path")
    if _SAFE_PREVIEW_TID_RE.fullmatch(task_id) is None or ".." in task_id:
        raise MediaForbiddenError(f"Unsafe task_id: {task_id!r}")
    run_dir, _, _, _ = _locate(reg, request, run_id)
    return _Reply.json(read_run_structured_preview(run_dir, task_id, rel_path))


# The API: what answers each path. An endpoint reads, and answers with a ``_Reply``; it raises ``ValueError`` for
# a request it cannot read (400) and ``KeyError`` or ``FileNotFoundError`` for something that is not there (404).
# Two answers come from the server itself as well as from the registry: the archive of a run, whose builds the
# server keeps between requests
_SERVER_ENDPOINTS: dict[str, Callable[[GroveWebServer, _Request], _Reply]] = {
    "/api/archive": _api_archive,
    "/api/archive-build": _api_archive_build,
}

_ENDPOINTS: dict[str, Callable[[ProjectRegistryReader, _Request], _Reply]] = {
    "/api/health": _api_health,
    "/api/projects": _api_projects,
    "/api/compare": _api_compare,
    "/api/run": _api_run,
    "/api/task": _api_task,
    "/api/task-media": _api_task_media,
    "/api/task-preview": _api_structured_preview,
    "/api/node-panels": _api_node_panels,
    "/api/run-doc": _api_run_doc,
    "/api/job-log": _api_job_log,
    "/api/agent-transcript": _api_agent_transcript,
    "/api/file": _api_file,
}


class _GroveRequestHandler(BaseHTTPRequestHandler):
    server: GroveWebServer  # type: ignore[assignment]
    # Headers and body go out as they are written: waiting for the other side's acknowledgement of the
    # headers (Nagle's algorithm) held every small answer back by tens of milliseconds
    disable_nagle_algorithm = True

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _base_headers(self, *, document: bool = False, skip: frozenset[str] = frozenset()) -> None:
        if "x-content-type-options" not in skip:
            self.send_header("X-Content-Type-Options", "nosniff")
        if "referrer-policy" not in skip:
            self.send_header("Referrer-Policy", "no-referrer")
        if document and "content-security-policy" not in skip:
            self.send_header("Content-Security-Policy", _CONTENT_SECURITY_POLICY)

    def _route(self, request: _Request) -> _Reply:
        if request.path in ("/", "/index.html"):
            return _index_reply()
        if request.path == "/static/tokens.css":
            return _tokens_css_reply()
        if request.path.startswith("/static/"):
            return _static_reply(request.path)
        of_server = _SERVER_ENDPOINTS.get(request.path)
        if of_server is not None:
            return of_server(self.server, request)
        endpoint = _ENDPOINTS.get(request.path)
        if endpoint is None:
            return _Reply.json({"error": f"Unknown route {request.path!r}"}, status=HTTPStatus.NOT_FOUND)
        return endpoint(self.server.registry, request)

    def _send(self, reply: _Reply) -> None:
        body, encoding = reply.body, None
        accepts_gzip = "gzip" in str(self.headers.get("Accept-Encoding") or "").lower()
        if reply.compressible and len(body) > _GZIP_MIN_BYTES and accepts_gzip:
            body, encoding = gzip.compress(body, _GZIP_LEVEL), "gzip"
        self.send_response(reply.status)
        extra_keys = frozenset(k.lower() for k, _ in reply.extra_headers)
        self._base_headers(document=reply.document, skip=extra_keys)
        for header_name, header_val in reply.extra_headers:
            self.send_header(header_name, header_val)
        if reply.status != HTTPStatus.NOT_MODIFIED:
            self.send_header("Content-Type", reply.content_type)
            self.send_header("Content-Length", str(len(body)))
        if encoding:
            self.send_header("Content-Encoding", encoding)
            self.send_header("Vary", "Accept-Encoding")
        if reply.etag:
            self.send_header("ETag", reply.etag)
        self.send_header("Cache-Control", reply.cache)
        if reply.download:
            self.send_header("Content-Disposition", _content_disposition(reply.download))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self) -> None:
        try:
            reply = self._route(_Request(self.path, self.headers.get("If-None-Match")))
        except MediaForbiddenError as exc:
            reply = _Reply.json({"error": str(exc)}, status=HTTPStatus.FORBIDDEN)
        except MediaTooLargeError as exc:
            reply = _Reply.json({"error": str(exc)}, status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        except ValueError as exc:
            reply = _Reply.json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        except (KeyError, FileNotFoundError) as exc:
            reply = _Reply.json({"error": str(exc).strip("'")}, status=HTTPStatus.NOT_FOUND)
        except Exception:
            # The cause goes to the daemon's output, where the person who started it can read it; the page
            # gets a sentence and a state of its own
            traceback.print_exc(file=sys.stderr)
            reply = _Reply.json({"error": _INTERNAL_ERROR}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
        # The page went away or asked again while the answer was on its way: nothing left to answer
        with contextlib.suppress(ConnectionError):
            self._send(reply)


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
    """Record ``<grove_home>/web.json``, where the daemon is looked for (``grove.web.daemon``)."""
    home = (Path(grove_home) if grove_home is not None else srv.registry.grove_home).resolve()
    home.mkdir(parents=True, exist_ok=True)
    meta_path = home / "web.json"
    atomic_write_text(
        meta_path,
        json.dumps(
            {
                "host": "127.0.0.1" if srv.host in ("0.0.0.0", "::") else srv.host,
                "port": srv.port,
                "url": srv.url,
                "pid": os.getpid(),
                "grove_home": str(home),
                "started_at": time.time(),
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    return meta_path


def run_server(
    *,
    project_dir: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 0,
    grove_home: Path | None = None,
) -> int:
    """Run the blocking read-only Grove Web server until SIGINT/SIGTERM."""
    from grove.spec import resolve_grove_home
    from grove.web.daemon import probe_live_server

    resolved_gh = Path(grove_home).resolve() if grove_home is not None else resolve_grove_home()
    live = probe_live_server(resolved_gh)
    if live is not None and (port == 0 or live[1] == port):
        print(f"Grove Web Dashboard already running at http://{live[0]}:{live[1]}/", flush=True)
        return 0

    srv = create_server(project_dir=project_dir, host=host, port=port, grove_home=resolved_gh)
    wrote_meta = False
    meta_path = resolved_gh / "web.json"
    if live is None:
        meta_path = write_web_metadata(srv, grove_home=resolved_gh)
        wrote_meta = True
    display_host = "127.0.0.1" if srv.host in ("0.0.0.0", "::", "") else srv.host
    print(f"Grove Web Dashboard listening on http://{display_host}:{srv.port}/", flush=True)

    def _handle_stop(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _handle_stop)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        if wrote_meta and meta_path.is_file():
            with contextlib.suppress(OSError, ValueError):
                cur = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(cur, dict) and cur.get("pid") == os.getpid():
                    meta_path.unlink()
    return 0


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


__all__ = [
    "GroveWebServer",
    "create_server",
    "main",
    "run_server",
    "write_web_metadata",
]
