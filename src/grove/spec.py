"""Canonical Grove v3.2 specification constants, enumerations, and duration helpers.

This module is pure, zero-dependency, and completely domain-agnostic. The host hook command
imports it first on every tool call, so nothing heavy may be imported here.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

PACKAGE_VERSION: Final[str] = "0.3.1"
SPEC_VERSION: Final[str] = "3.2"
SPEC_MAJOR_VERSION: Final[int] = 3
GROVE_HOME_ENV: Final[str] = "GROVE_HOME"
# Created in <project>/.grove while the project has an unfinished run; the host hook exits before
# starting Python when it is absent, and again before importing the rest of Grove.
GUARD_SENTINEL_NAME: Final[str] = "guard.on"

INSTALL_SCOPE_USER: Final[str] = "user"
INSTALL_SCOPE_PROJECT: Final[str] = "project"

_SPEC_VERSION_RE: Final[re.Pattern[str]] = re.compile(r"^(?P<major>[0-9]+)\.(?P<minor>[0-9]+)$")


def is_compatible_spec_version(version: str) -> bool:
    """Return True iff ``version`` is formatted as ``<major>.<minor>`` with major == 3."""
    if not isinstance(version, str):
        return False
    match = _SPEC_VERSION_RE.match(version.strip())
    if match is None:
        return False
    return int(match.group("major")) == SPEC_MAJOR_VERSION


# ---------------------------------------------------------------------------
# Core Lifecycle & Event Enumerations (grove-v3.md §3.2, §3.3, §4.1, §5.2)
# ---------------------------------------------------------------------------


class TaskKind(StrEnum):
    """Atomic execution modes supported by the Grove runtime."""

    AGENT = "agent"
    SCRIPT = "script"


class TaskStatus(StrEnum):
    """Lifecycle states of a task row in ``tasks``."""

    READY = "ready"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RunStatus(StrEnum):
    """Lifecycle states of a run row in ``runs`` (grove-v3.md & docs/web/pages.md §2.1)."""

    RUNNING = "running"
    STALLED = "stalled"
    ATTENTION = "attention"
    FINISHED = "finished"
    STOPPED = "stopped"
    FAILED = "failed"


RESUMABLE_RUN_STATUSES: Final[frozenset[RunStatus]] = frozenset(
    {RunStatus.RUNNING, RunStatus.STALLED, RunStatus.ATTENTION}
)
TERMINAL_RUN_STATUSES: Final[frozenset[RunStatus]] = frozenset(
    {RunStatus.FINISHED, RunStatus.STOPPED, RunStatus.FAILED}
)


class EventKind(StrEnum):
    """Five atomic events delivered synchronously to ``Method.on_event``."""

    STARTED = "started"
    TASK_DONE = "task_done"
    TASK_FAILED = "task_failed"
    NOTE = "note"
    RESUMED = "resumed"


class FailReason(StrEnum):
    """Canonical task failure reasons (grove-v3.md §3.2)."""

    AGENT_FAILED = "agent_failed"
    AGENT_ABORTED = "agent_aborted"
    DELIVERABLE_MISSING = "deliverable_missing"
    EXIT = "exit"
    TIMEOUT = "timeout"
    IDLE_TIMEOUT = "idle_timeout"
    MATCHED_ABORT = "matched_abort"
    KILLED = "killed"
    LOST = "lost"
    GUARD_VIOLATION = "guard_violation"


class JobStatus(StrEnum):
    """Lifecycle states of a detached background process in ``jobs``."""

    STARTING = "starting"
    RUNNING = "running"
    EXITED = "exited"
    FAILED = "failed"
    KILLED = "killed"
    LOST = "lost"


ACTIVE_JOB_STATUSES: Final[frozenset[JobStatus]] = frozenset({JobStatus.STARTING, JobStatus.RUNNING})


class DispatchStatus(StrEnum):
    """Lifecycle states of a subagent work-order claim in ``dispatches``."""

    RUNNING = "running"
    OK = "ok"
    FAILED = "failed"
    ABORTED = "aborted"
    CANCELLED = "cancelled"


class WatchEventKind(StrEnum):
    """Return events emitted by the ``grove_watch`` streaming monitor (grove-v3.md §4.1–4.2)."""

    UNTIL_MATCHED = "until_matched"
    FAIL_MATCHED = "fail_matched"
    IDLE_TIMEOUT = "idle_timeout"
    TIMEOUT = "timeout"
    WINDOW_TIMEOUT = "window_timeout"
    EXITED = "exited"
    KILLED = "killed"


class NotesPolicy(StrEnum):
    """Whether a method accepts runtime user ``grove_note`` insertions."""

    ACCEPT = "accept"
    REJECT = "reject"


class HostName(StrEnum):
    """Supported coding-agent host environments (grove-v3.md §6)."""

    CLAUDE = "claude"
    CAC = "cac"
    CODEX = "codex"
    OPENCODE = "opencode"


# ---------------------------------------------------------------------------
# Deliverable & MCP Tool Constants (grove-v3.md §3.3, §4.1)
# ---------------------------------------------------------------------------

FORBIDDEN_DELIVERABLE_PREFIXES: Final[tuple[str, ...]] = (
    "report",
    "summary",
    "findings",
    "analysis",
)

MCP_TOOL_NAMES: Final[tuple[str, ...]] = (
    "grove_prepare",
    "grove_start",
    "grove_next",
    "grove_done",
    "grove_wait",
    "grove_watch",
    "grove_note",
    "grove_status",
    "grove_control",
)

DEFAULT_WAIT_SECONDS: Final[int] = 180
MAX_WAIT_SECONDS: Final[int] = 1200
DEFAULT_WATCH_TIMEOUT_SECONDS: Final[int] = 600
DEFAULT_AGENT_IDLE_TIMEOUT_SECONDS: Final[float] = 1200.0
SPARSE_STATE_CHECKPOINT_INTERVAL: Final[int] = 200


# ---------------------------------------------------------------------------
# Web Panel & ChartKit Closed Vocabulary (docs/web/panel-contract.md & chart-style.md)
# ---------------------------------------------------------------------------


class PanelType(StrEnum):
    """All 13 closed panel types in Spec v3.2 (docs/web/panel-contract.md §4)."""

    # General (6)
    PROGRESS = "progress"
    SCATTER = "scatter"
    BARS = "bars"
    STATS = "stats"
    TABLE = "table"
    MARKDOWN = "markdown"
    # Parent-child (2)
    STEMS = "stems"
    LINEAGE = "lineage"
    # Comparative experiments (4)
    GROUPED = "grouped"
    TRADEOFF = "tradeoff"
    DEVIATION = "deviation"
    SLOPE = "slope"
    # Sequential process canvas (1)
    STEPS = "steps"
    # Atomic composable canvas & extended panels
    GRAPH = "graph"
    HEATMAP = "heatmap"
    DISTRIBUTION = "distribution"
    IMAGE = "image"
    GALLERY = "gallery"


PANEL_TYPES: Final[tuple[str, ...]] = tuple(member.value for member in PanelType)

PANEL_ENVELOPE_KEYS: Final[frozenset[str]] = frozenset(
    {"id", "type", "data", "title", "overline", "span", "height", "caption", "tools", "place", "order", "views"}
)
VALID_PANEL_PLACES: Final[tuple[str, ...]] = ("overview", "charts", "tables", "attachments")
MAX_PANEL_POINTS: Final[int] = 2000
VALID_AXIS_DIRECTIONS: Final[tuple[str, ...]] = ("min", "max")
VALID_STEP_EDGE_KINDS: Final[tuple[str, ...]] = ("exit", "loop", "on_error")
VALID_GRAPH_GROUP_KINDS: Final[tuple[str, ...]] = ("phase", "lane", "cluster")
VALID_GRAPH_LAYOUTS: Final[tuple[str, ...]] = ("flow", "generations", "lanes", "grid")
VALID_GRAPH_NODE_KINDS: Final[tuple[str, ...]] = ("step", "candidate", "gate", "start", "end", "summary")
VALID_GRAPH_EDGE_KINDS: Final[tuple[str, ...]] = ("flow", "parent", "ref", "loop", "on_error", "spawn", "merge")

DELIVERABLE_KINDS: Final[tuple[str, ...]] = ("code", "doc", "image", "data", "table", "json", "markdown")
MEDIA_IMAGE_EXTENSIONS: Final[tuple[str, ...]] = (".png", ".jpg", ".jpeg", ".webp", ".svg")
MAX_MEDIA_FILE_BYTES: Final[int] = 5 * 1024 * 1024
MAX_ARCHIVE_MEDIA_BYTES: Final[int] = 20 * 1024 * 1024


def deliverable_rel_path(entry: Any) -> str:
    """Extract the relative path string from a deliverable entry (plain string or typed mapping)."""
    if isinstance(entry, str):
        return entry
    if isinstance(entry, Mapping):
        raw = entry.get("path")
        return str(raw) if raw is not None else ""
    return ""


class ColorRole(StrEnum):
    """Closed semantic color role vocabulary (docs/web/chart-style.md §1)."""

    PRIMARY = "primary"
    NEUTRAL = "neutral"
    VIOLET = "violet"
    BLUE = "blue"
    AMBER = "amber"
    CORAL = "coral"
    GOOD = "good"
    BAD = "bad"
    INDIGO = "indigo"
    LILAC = "lilac"
    TEAL = "teal"
    DIM = "dim"
    FAINT = "faint"
    INK = "ink"
    INK2 = "ink2"
    INK3 = "ink3"
    # The baseline of a run, drawn by the base layer on every chart whose axes name one of its metrics
    BASELINE = "baseline"


COLOR_ROLES: Final[tuple[str, ...]] = tuple(member.value for member in ColorRole)
COMPARISON_SERIES_PALETTE: Final[tuple[str, ...]] = (
    "neutral",
    "violet",
    "blue",
    "amber",
    "coral",
)


class NodeState(StrEnum):
    """Four closed node states shared by ``steps`` and ``lineage`` panels."""

    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


VALID_NODE_STATES: Final[tuple[str, ...]] = tuple(member.value for member in NodeState)


# ---------------------------------------------------------------------------
# Duration Parsing Helper
# ---------------------------------------------------------------------------

_DURATION_PART_RE: Final[re.Pattern[str]] = re.compile(r"(?P<val>[0-9]+(?:\.[0-9]+)?)(?P<unit>ms|s|m|h|d)")
_UNIT_SECONDS: Final[dict[str, float]] = {
    "ms": 0.001,
    "s": 1.0,
    "m": 60.0,
    "h": 3600.0,
    "d": 86400.0,
}


def parse_duration_seconds(value: str | int | float) -> float:
    """Parse a positive duration (e.g. ``'12h'``, ``'20m'``, ``'1h30m'``, ``'500ms'``, or seconds) into seconds."""
    if isinstance(value, bool):
        raise TypeError("Duration cannot be a boolean")
    if isinstance(value, (int, float)):
        seconds = float(value)
        if not math.isfinite(seconds) or seconds <= 0.0:
            raise ValueError(f"Numeric duration must be finite and > 0, got {value!r}")
        return seconds
    if not isinstance(value, str):
        raise TypeError(f"Duration must be str, int, or float, got {type(value).__name__}")

    text = value.strip()
    if not text:
        raise ValueError("Duration string cannot be empty")

    # Plain numeric string without suffix -> seconds
    try:
        numeric = float(text)
    except ValueError:
        numeric = None

    if numeric is not None:
        if not math.isfinite(numeric) or numeric <= 0.0:
            raise ValueError(f"Duration must be finite and > 0, got {value!r}")
        return numeric

    pos = 0
    total = 0.0
    for match in _DURATION_PART_RE.finditer(text):
        if match.start() != pos:
            raise ValueError(f"Invalid duration format: {value!r}")
        amount = float(match.group("val"))
        unit = match.group("unit")
        total += amount * _UNIT_SECONDS[unit]
        pos = match.end()

    if pos != len(text) or not math.isfinite(total) or total <= 0.0:
        raise ValueError(f"Invalid or non-positive duration: {value!r}")
    return total


# ---------------------------------------------------------------------------
# Metric units (docs/status/2026-12-23-node-page-work-order.md §4.2)
# ---------------------------------------------------------------------------

# The unit a metric name may end with, written ``<name>_<unit>``: the dimension it belongs to, and how many of
# that dimension's base unit (the second, the byte, the percent) one of it is.
METRIC_UNITS: Final[dict[str, tuple[str, float]]] = {
    "ns": ("time", 1e-9),
    "us": ("time", 1e-6),
    "µs": ("time", 1e-6),
    "usec": ("time", 1e-6),
    "ms": ("time", 1e-3),
    "s": ("time", 1.0),
    "sec": ("time", 1.0),
    "b": ("bytes", 1.0),
    "kb": ("bytes", 1e3),
    "kib": ("bytes", 1024.0),
    "mb": ("bytes", 1e6),
    "mib": ("bytes", 1024.0**2),
    "gb": ("bytes", 1e9),
    "gib": ("bytes", 1024.0**3),
    "pct": ("percent", 1.0),
    "percent": ("percent", 1.0),
}

# A metric whose name carries no unit is read as a time or as a size when its last word is one of these: the
# check for a unit mix-up has to know whether values a thousand times apart are possible at all.
TIME_METRIC_WORDS: Final[frozenset[str]] = frozenset(
    {"latency", "time", "elapsed", "duration", "runtime", "wall", "etime"}
)
BYTES_METRIC_WORDS: Final[frozenset[str]] = frozenset(
    {"size", "bytes", "byte", "mem", "memory", "rss", "vram", "footprint"}
)

# Two values of one metric at least this many times apart, in a dimension whose units are a thousand apart,
# are probably not in the same unit
UNIT_SUSPECT_RATIO: Final[float] = 500.0


def split_metric_key(name: str) -> tuple[str, str | None]:
    """``("latency", "ms")`` for ``latency_ms``; ``(name, None)`` when the name ends in no known unit.

    The unit is what stands after the last underscore, lower-cased; it is one only when something stands
    before it and it is in ``METRIC_UNITS``.
    """
    text = str(name).strip()
    base, sep, tail = text.rpartition("_")
    unit = tail.lower() if (sep and base) else ""
    return (text, None) if unit not in METRIC_UNITS else (base, unit)


def metric_dimension(name: str, unit: str | None = None) -> str | None:
    """``"time"``, ``"bytes"``, ``"percent"`` or ``None``: by the unit the metric is reported in when there is
    one, else by the unit its name ends with, else by what its name says."""
    if unit is not None:
        found = METRIC_UNITS.get(str(unit).strip().lower())
        return found[0] if found else None
    base, suffix = split_metric_key(name)
    if suffix is not None:
        return METRIC_UNITS[suffix][0]
    words = re.split(r"[^a-z0-9]+", base.lower())
    word = words[-1] if words else ""
    if word in TIME_METRIC_WORDS:
        return "time"
    if word in BYTES_METRIC_WORDS:
        return "bytes"
    return None


def convert_metric_value(value: float, from_unit: str | None, to_unit: str | None) -> float | None:
    """A value from one unit of a dimension into another of the same dimension; ``None`` when it cannot be done
    (a unit is not known, or the two are of different dimensions)."""
    source = METRIC_UNITS.get(str(from_unit).strip().lower()) if from_unit else None
    target = METRIC_UNITS.get(str(to_unit).strip().lower()) if to_unit else None
    if source is None or target is None or source[0] != target[0]:
        return None
    return float(value) * source[1] / target[1]


def unit_mix_suspected(metric: str, first: float, second: float, *, unit: str | None = None) -> bool:
    """Whether two values of one metric are probably not in the same unit.

    Only in a dimension whose units are a thousand apart (time, bytes) can one quantity be written a thousand
    ways; there, two values at least ``UNIT_SUSPECT_RATIO`` times apart are probably a unit mix-up. Of any
    other metric this says nothing: two accuracies five hundred times apart differ, they are not mixed up.
    """
    if metric_dimension(metric, unit) not in ("time", "bytes"):
        return False
    a, b = abs(float(first)), abs(float(second))
    if not (math.isfinite(a) and math.isfinite(b)) or a == 0.0 or b == 0.0:
        return False
    return max(a, b) / min(a, b) >= UNIT_SUSPECT_RATIO


def resolve_grove_home(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the global Grove home directory (``$GROVE_HOME`` or ``~/.grove``)."""
    source = os.environ if env is None else env
    override = source.get(GROVE_HOME_ENV, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".grove").resolve()


PROJECT_DIR_ENV: Final[str] = "CLAUDE_PROJECT_DIR"


def resolve_session_project_dir(explicit: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Project directory of the session that invoked Grove.

    An explicit argument wins. Codex uses its session cwd. Other hosts check
    ``CLAUDE_PROJECT_DIR`` before falling back to the working directory.
    Claude Code exports that variable to the processes it spawns for a session (hooks, MCP servers),
    which is what lets one user-level installation serve every project without naming any of them.
    """
    if explicit is not None and str(explicit).strip():
        return Path(explicit).expanduser().resolve()
    source = os.environ if env is None else env
    if source.get("GROVE_CODEX_HOST") == "1":
        return resolve_codex_project_dir(Path.cwd())
    from_host = source.get(PROJECT_DIR_ENV, "").strip()
    if from_host:
        return Path(from_host).expanduser().resolve()
    return Path.cwd().resolve()


def resolve_codex_project_dir(cwd: Path) -> Path:
    """Locate the session's Grove project without crossing a repository boundary."""
    here = cwd.resolve()
    for parent in (here, *here.parents):
        if (parent / "grove.yml").is_file() or (parent / ".git").exists() or (parent / ".grove/runs").is_dir():
            return parent
    return here


def parse_hook_stdin(stdin_text: str) -> dict[str, Any]:
    """Return the JSON object a host wrote to a hook's stdin (``{}`` for anything else)."""
    if not stdin_text or not stdin_text.strip():
        return {}
    try:
        parsed = json.loads(stdin_text)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def guard_is_on(project_dir: Path) -> bool:
    """Return True while ``project_dir`` has an unfinished run, i.e. while there is a subagent to guard."""
    return (Path(project_dir) / ".grove" / GUARD_SENTINEL_NAME).is_file()


def resolve_hook_project_dir(
    explicit: Path | None, payload: Mapping[str, Any], *, host: HostName | str | None = None
) -> Path:
    """Project directory of a host hook call.

    ``resolve_session_project_dir`` first; when that directory holds no ``.grove``, the nearest
    ancestor of the session's current directory (``payload['cwd']``) that does.
    """
    if host == HostName.CODEX:
        if explicit is not None:
            return Path(explicit).resolve()
        return resolve_codex_project_dir(Path(payload.get("cwd") or Path.cwd()))
    resolved = resolve_session_project_dir(explicit)
    if (resolved / ".grove").exists():
        return resolved
    raw_cwd = payload.get("cwd")
    if isinstance(raw_cwd, str) and raw_cwd.strip():
        for parent in (Path(raw_cwd.strip()).resolve(), *Path(raw_cwd.strip()).resolve().parents):
            if (parent / ".grove").is_dir() or (parent / "grove.yml").is_file():
                return parent
    return resolved


class ArtifactKind(StrEnum):
    """Typed artifact slot validator kinds for schema-driven dataset collection."""

    TEXT = "text"
    JSON = "json"
    JSONL = "jsonl"
    BINARY = "binary"
    DIRECTORY = "directory"


class CodeCaptureMode(StrEnum):
    """How source code snapshots are extracted from Git refs into a dataset record."""

    CHANGED_AND_PATCH = "changed_and_patch"
    INCLUDE_GLOBS = "include_globs"
    PATCH_ONLY = "patch_only"
    FULL_TREE = "full_tree"
    NONE = "none"


class InvalidRecordPolicy(StrEnum):
    """Behavior when a collected dataset record fails schema or artifact slot checks."""

    WARN_AND_SKIP = "warn_and_skip"
    QUARANTINE = "quarantine"


class DedupPolicy(StrEnum):
    """How records sharing identical normalized source trees are stored across runs."""

    KEEP_ALL_INDEX_HASH = "keep_all_index_hash"
    SKIP_SAME_CODE = "skip_same_code"


__all__ = [
    "ACTIVE_JOB_STATUSES",
    "COLOR_ROLES",
    "COMPARISON_SERIES_PALETTE",
    "DEFAULT_AGENT_IDLE_TIMEOUT_SECONDS",
    "DEFAULT_WAIT_SECONDS",
    "DEFAULT_WATCH_TIMEOUT_SECONDS",
    "DELIVERABLE_KINDS",
    "FORBIDDEN_DELIVERABLE_PREFIXES",
    "GROVE_HOME_ENV",
    "GUARD_SENTINEL_NAME",
    "INSTALL_SCOPE_PROJECT",
    "INSTALL_SCOPE_USER",
    "MAX_ARCHIVE_MEDIA_BYTES",
    "MAX_MEDIA_FILE_BYTES",
    "MAX_PANEL_POINTS",
    "MAX_WAIT_SECONDS",
    "MCP_TOOL_NAMES",
    "MEDIA_IMAGE_EXTENSIONS",
    "PACKAGE_VERSION",
    "PANEL_ENVELOPE_KEYS",
    "PANEL_TYPES",
    "PROJECT_DIR_ENV",
    "RESUMABLE_RUN_STATUSES",
    "SPARSE_STATE_CHECKPOINT_INTERVAL",
    "SPEC_MAJOR_VERSION",
    "SPEC_VERSION",
    "TERMINAL_RUN_STATUSES",
    "VALID_AXIS_DIRECTIONS",
    "VALID_GRAPH_EDGE_KINDS",
    "VALID_GRAPH_GROUP_KINDS",
    "VALID_GRAPH_LAYOUTS",
    "VALID_GRAPH_NODE_KINDS",
    "VALID_NODE_STATES",
    "VALID_PANEL_PLACES",
    "VALID_STEP_EDGE_KINDS",
    "ArtifactKind",
    "CodeCaptureMode",
    "ColorRole",
    "DedupPolicy",
    "DispatchStatus",
    "EventKind",
    "FailReason",
    "HostName",
    "InvalidRecordPolicy",
    "JobStatus",
    "NodeState",
    "NotesPolicy",
    "PanelType",
    "RunStatus",
    "TaskKind",
    "TaskStatus",
    "WatchEventKind",
    "deliverable_rel_path",
    "guard_is_on",
    "is_compatible_spec_version",
    "parse_duration_seconds",
    "parse_hook_stdin",
    "resolve_grove_home",
    "resolve_hook_project_dir",
    "resolve_session_project_dir",
]
