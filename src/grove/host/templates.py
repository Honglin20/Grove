"""Role files as every host reads them: the YAML frontmatter of ``agents/<role>.md`` split from its
verbatim Markdown body, and Grove's own skill and waiter templates loaded from ``templates/``."""


from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    pass


FRONTMATTER_SPLIT_RE = re.compile(r"\A---[ \t]*\r?\n(.*?\r?\n)---[ \t]*(?:\r?\n|$)", re.DOTALL)


TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


@dataclass(frozen=True, slots=True)
class ParsedAgentTemplate:
    """Parsed host-neutral ``agents/<role>.md`` separating frontmatter metadata from verbatim Markdown body."""

    role_name: str
    description: str
    neutral_tools: tuple[str, ...]
    raw_frontmatter: Mapping[str, Any]
    verbatim_body: str


def split_agent_frontmatter(source_text: str, *, fallback_name: str) -> ParsedAgentTemplate:
    """Split leading YAML frontmatter while keeping ``verbatim_body`` 100% byte-for-byte untouched."""
    match = FRONTMATTER_SPLIT_RE.match(source_text)
    if match is None:
        return ParsedAgentTemplate(
            role_name=fallback_name,
            description=f"Grove subagent role {fallback_name}",
            neutral_tools=("read", "write", "edit", "bash", "glob", "grep"),
            raw_frontmatter={},
            verbatim_body=source_text,
        )

    import yaml

    try:
        fm_raw = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML frontmatter in role {fallback_name!r}: {exc}") from exc
    if not isinstance(fm_raw, Mapping):
        raise ValueError(f"Agent frontmatter for {fallback_name!r} must be a YAML mapping")
    body = source_text[match.end() :]

    role_name = str(fm_raw.get("name") or fallback_name).strip() or fallback_name
    desc = str(fm_raw.get("description") or f"Grove subagent role {role_name}").strip()
    raw_tools = fm_raw.get("tools")
    if isinstance(raw_tools, Sequence) and not isinstance(raw_tools, (str, bytes)):
        tools_tuple = tuple(str(t).strip() for t in raw_tools if str(t).strip())
    else:
        tools_tuple = ("read", "write", "edit", "bash", "glob", "grep")

    return ParsedAgentTemplate(
        role_name=role_name,
        description=desc,
        neutral_tools=tools_tuple,
        raw_frontmatter=dict(fm_raw),
        verbatim_body=body,
    )


def load_skill_template(*, bg_param: str) -> str:
    """Load ``templates/SKILL.md`` and substitute the host's background subagent parameter name."""
    raw = (TEMPLATES_DIR / "SKILL.md").read_text(encoding="utf-8")
    return raw.replace("{{BG_PARAM}}", bg_param)


def load_prepare_skill_template() -> str:
    """Load ``templates/PREPARE_SKILL.md`` for pre-method project onboarding (``/grove-prepare``)."""
    return (TEMPLATES_DIR / "PREPARE_SKILL.md").read_text(encoding="utf-8")


def load_waiter_template() -> ParsedAgentTemplate:
    """Load ``templates/grove-waiter.md`` as a ``ParsedAgentTemplate``."""
    raw = (TEMPLATES_DIR / "grove-waiter.md").read_text(encoding="utf-8")
    return split_agent_frontmatter(raw, fallback_name="grove-waiter")


__all__ = [
    "FRONTMATTER_SPLIT_RE",
    "TEMPLATES_DIR",
    "ParsedAgentTemplate",
    "load_prepare_skill_template",
    "load_skill_template",
    "load_waiter_template",
    "split_agent_frontmatter",
]
