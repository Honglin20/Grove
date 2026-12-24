"""The documents a run was started from, as the goal view reads them
(``docs/status/2026-12-23-node-page-work-order.md`` §4.5): what the run is for, the research note, the metric
spec, the evaluator script and the configuration.

Only files inside the run's project are read, only those the configuration names (or the names every method
gives them), and no more than ``RUN_DOC_LIMIT`` bytes of one.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from grove.web.files import mapping

# One document is served up to this many bytes; a longer one is cut and says so
RUN_DOC_LIMIT: Final[int] = 256 * 1024

# How much of its goal a page's heading carries
GOAL_SHORT_LIMIT: Final[int] = 120

# What a run's research note and spec are called when it does not name them (``grove.runtime._experiment_runner``)
DEFAULT_RESEARCH: Final[str] = "research.md"
DEFAULT_SPEC: Final[str] = "research_spec.json"

_LANG_BY_SUFFIX: Final[dict[str, str]] = {
    ".md": "markdown",
    ".json": "json",
    ".py": "python",
    ".sh": "bash",
    ".ps1": "powershell",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".toml": "toml",
    ".txt": "text",
}

_SCRIPT_SUFFIXES: Final[tuple[str, ...]] = (".py", ".sh", ".ps1", ".bat", ".cmd")

# Where a sentence ends
_SENTENCE_END_RE: Final[re.Pattern[str]] = re.compile(r"[^。！？!?\n]+[。！？!?]?")

# A sentence that says itself what the run is for outranks the first sentence, which often only names the project
_GOAL_OPENINGS: Final[str] = "目标|目的|希望|想要|旨在|要求|goal|aim|purpose|objective|we want|i want"


@dataclass(frozen=True)
class _Document:
    """One document of a run: a file in its project, or the goal the run was started for."""

    doc_id: str
    label: str
    name: str
    lang: str
    path: Path | None = None
    text: str | None = None

    def content(self) -> bytes:
        if self.text is not None:
            return self.text.encode("utf-8")
        return self.path.read_bytes() if self.path is not None else b""


def goal_text(config: Mapping[str, Any]) -> str:
    """The goal a person or a method wrote for a run (``inputs.goal``, else ``goal``); ``""`` where there is none."""
    inputs = mapping(config.get("inputs"))
    return str(inputs.get("goal") or config.get("goal") or "").strip()


def _inside_project(project_dir: Path, raw: Any) -> Path | None:
    """A file the configuration names, when it is a file inside the project; ``None`` for anything else."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip().strip("\"'").strip()
    if "$" in text or "{" in text:  # a placeholder the runtime substitutes, not a name
        return None
    root = project_dir.resolve()
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = root / text
    try:
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root) or not resolved.is_file():
            return None
    except OSError:
        return None
    return resolved


def _script_of(project_dir: Path, argv: Any) -> Path | None:
    """The script a command line runs, when it is one inside the project (``probe.py`` of ``python probe.py``)."""
    if not isinstance(argv, Sequence) or isinstance(argv, (str, bytes)):
        return None
    for arg in argv:
        if isinstance(arg, str) and arg.lower().endswith(_SCRIPT_SUFFIXES):
            found = _inside_project(project_dir, arg)
            if found is not None:
                return found
    return None


def goal_short(goal: Any) -> str:
    """The sentence of a goal that says what the run is for, as a page's heading carries it.

    The sentence that calls itself the goal (「目标：…」, ``Goal: …``) is taken before the first one, which often
    only names the project. At most ``GOAL_SHORT_LIMIT`` characters.
    """
    text = " ".join(str(goal or "").split())
    if not text:
        return ""
    sentences = [part.strip() for part in _SENTENCE_END_RE.findall(text) if part.strip()]
    chosen = next((part for part in sentences if re.match(_GOAL_OPENINGS, part, re.IGNORECASE)), sentences[0])
    return chosen[:GOAL_SHORT_LIMIT] + ("…" if len(chosen) > GOAL_SHORT_LIMIT else "")


def _documents(config: Mapping[str, Any], project_dir: Path) -> list[_Document]:
    """The documents a run has, in reading order; one that is not there is left out."""
    inputs = mapping(config.get("inputs"))
    out: list[_Document] = []
    goal = goal_text(config)
    if goal:
        out.append(_Document("goal", "目标", "inputs.goal", "markdown", text=goal))
    named = (
        ("research", "研究说明", inputs.get("research") or DEFAULT_RESEARCH),
        ("spec", "指标契约", inputs.get("spec") or DEFAULT_SPEC),
        (
            "evaluator",
            "评测脚本",
            _script_of(project_dir, inputs.get("evaluator")) or _script_of(project_dir, inputs.get("probe_cmd")),
        ),
        ("config", "运行配置", "grove.yml"),
    )
    for doc_id, label, raw in named:
        path = raw if isinstance(raw, Path) else _inside_project(project_dir, raw)
        if path is None:
            continue
        out.append(_Document(doc_id, label, path.name, _LANG_BY_SUFFIX.get(path.suffix.lower(), "text"), path=path))
    return out


def _listed(doc: _Document) -> dict[str, Any]:
    try:
        size = len(doc.content())
    except OSError:
        size = 0
    return {"id": doc.doc_id, "label": doc.label, "name": doc.name, "lang": doc.lang, "size": size}


def run_documents(config: Mapping[str, Any], project_dir: Path) -> list[dict[str, Any]]:
    """``[{id, label, name, lang, size}]`` of the documents a run has: what it is for, and the files it was
    started from that are still in its project."""
    return [_listed(doc) for doc in _documents(config, project_dir)]


def read_run_document(config: Mapping[str, Any], project_dir: Path, doc_id: str) -> dict[str, Any] | None:
    """One of ``run_documents`` with its ``content``; ``None`` when the run has no such document.

    A document longer than ``RUN_DOC_LIMIT`` is cut there and comes back with ``truncated`` true and its full
    ``size``.
    """
    doc = next((item for item in _documents(config, project_dir) if item.doc_id == doc_id), None)
    if doc is None:
        return None
    try:
        data = doc.content()
    except OSError:
        return None
    return {
        **_listed(doc),
        "size": len(data),
        "content": data[:RUN_DOC_LIMIT].decode("utf-8", errors="ignore"),
        "truncated": len(data) > RUN_DOC_LIMIT,
    }


__all__ = [
    "GOAL_SHORT_LIMIT",
    "RUN_DOC_LIMIT",
    "goal_short",
    "goal_text",
    "read_run_document",
    "run_documents",
]
