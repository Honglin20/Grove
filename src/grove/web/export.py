"""``WebExporter``: the archive of a run written into its directory, and the dashboard daemon brought up
for it."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from grove.runtime.locks import file_lock
from grove.spec import resolve_grove_home
from grove.web.archive import ARCHIVE_CHART_UNITS, ARCHIVE_HALF_UNITS, archive_html, build_archive_bundle
from grove.web.daemon import (
    is_asked_for,
    latest_run_id_in_project,
    page_url,
    probe_live_server,
    spawn_server,
    wait_for_server,
)
from grove.web.files import atomic_write_text
from grove.web.status import short_duration


def _seconds_line(label: str, key: str, seconds: Any) -> str:
    """One line of the time section of ``summary.md``: the measure, its length in words, and the number of seconds."""
    return f"- **{label} (`{key}`)**：{short_duration(float(seconds))} ({seconds:.2f}s)"


def _summary_json(run_payload: Mapping[str, Any], run_id: str) -> str:
    """``summary.json``: what a person or a script reads first about a run."""
    return (
        json.dumps(
            {
                "run_id": run_id,
                "project_name": run_payload["project_name"],
                "project_dir": run_payload["project_dir"],
                "method_name": run_payload["method_name"],
                "goal": run_payload["goal"],
                "baseline": run_payload.get("baseline"),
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
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )


def _baseline_section(baseline: Mapping[str, Any] | None) -> list[str]:
    """The baseline section of ``summary.md``: what it is, and what it measured; nothing when there is none."""
    if not baseline:
        return []
    lines = ["", f"## 基线：`{baseline.get('label')}`", ""]
    for name, metric in (baseline.get("metrics") or {}).items():
        unit = f" {metric['unit']}" if isinstance(metric, Mapping) and metric.get("unit") else ""
        lines.append(f"- **{name}**：`{metric['value']}{unit}`" if isinstance(metric, Mapping) else f"- **{name}**")
    return lines


def _summary_markdown(run_payload: Mapping[str, Any], run_id: str) -> str:
    """``summary.md``: the same, as a document a person reads."""
    metrics = run_payload["metrics"]
    resources = (metrics.get("resource_seconds") or {}).items()
    resource_lines = ", ".join(f"{key}: {short_duration(float(value))}" for key, value in resources) or "无"
    lines = [
        f"# Grove 运行归档摘要 · `{run_id}`",
        "",
        f"- **项目**：`{run_payload['project_name']}` (`{run_payload['project_dir']}`)",
        f"- **方法**：`{run_payload['method_name']}`",
        f"- **状态**：{run_payload['status_sentence']}",
    ]
    if run_payload["goal"]:
        lines.append(f"- **目标**：{run_payload['goal']}")
    lines.extend(_baseline_section(run_payload.get("baseline")))
    if run_payload.get("finish_summary"):
        lines.append(f"- **完成结论**：{run_payload['finish_summary']}")
    if run_payload.get("finish_task_id"):
        lines.append(f"- **优选任务**：`{run_payload['finish_task_id']}`")
    if run_payload.get("apply_command"):
        lines.append(f"- **一键落地命令**：`{run_payload['apply_command']}`")
    lines.extend(
        [
            "",
            "## 耗时",
            "",
            _seconds_line("总时长", "wall_seconds", metrics["wall_seconds"]),
            _seconds_line("活跃时长", "active_seconds", metrics["active_seconds"]),
            _seconds_line("子代理耗时", "agent_seconds", metrics["agent_seconds"]),
            f"- **资源卡时 (`resource_seconds`)**：{resource_lines}",
        ]
    )
    if run_payload["pinned_stats"]:
        lines.extend(["", "## 方法关键指标", ""])
        for item in run_payload["pinned_stats"]:
            unit = item.get("unit") or ""
            caption = item.get("caption") or item.get("id")
            lines.append(f"- **{caption}**：`{item.get('value')}{unit}`")

    tc = run_payload["task_counts"]
    lines.extend(
        [
            "",
            "## 任务统计",
            "",
            f"- 总任务数：{tc['total']}（已完成 {tc['done']}，失败 {tc['failed']}，已取消 {tc['cancelled']}）",
            "- 离线交互归档页面：`run-page.html`",
            "",
        ]
    )
    return "\n".join(lines)


class WebExporter:
    """Implements ``WebExporterProtocol``: a run's archive written into its directory, and the dashboard daemon
    brought up for it."""

    def export_run_archive(self, run_dir: Path) -> Path:
        """Write ``run-page.html``, ``summary.md`` and ``summary.json`` into ``run_dir``; return the page's path."""
        resolved_run_dir = Path(run_dir).resolve()
        run_payload, bundle = build_archive_bundle(
            resolved_run_dir,
            chart_width=ARCHIVE_CHART_UNITS,
            chart_half_width=ARCHIVE_HALF_UNITS,
        )
        run_id = str(run_payload["run_id"])
        atomic_write_text(resolved_run_dir / "summary.json", _summary_json(run_payload, run_id))
        atomic_write_text(resolved_run_dir / "summary.md", _summary_markdown(run_payload, run_id))
        # The page in one document: the fonts, the tokens, the drawings and the scripts
        page = resolved_run_dir / "run-page.html"
        atomic_write_text(page, archive_html(bundle))
        return page

    def ensure_server(
        self,
        *,
        project_dir: Path,
        host: str = "127.0.0.1",
        port: int = 0,
        run_id: str | None = None,
    ) -> str:
        """The address of ``run_id``'s page (of the project's latest run, else of the home page).

        The daemon that already answers for ``GROVE_HOME`` is reused; where there is none, one is started
        detached for ``project_dir``.
        """
        resolved_project = Path(project_dir).resolve()
        grove_home = resolve_grove_home()
        grove_home.mkdir(parents=True, exist_ok=True)
        target_run = run_id or latest_run_id_in_project(resolved_project)

        # Callers race here whenever two runs start at once: whoever takes the lock first starts the
        # daemon, everyone else finds it under the lock and reuses it instead of starting a second one.
        with file_lock(grove_home / "web.lock"):
            live = probe_live_server(grove_home)
            if is_asked_for(live, port):
                return page_url(live, target_run)
            process = spawn_server(grove_home, project_dir=resolved_project, host=host, port=port)
            # Waited for under the lock, so that a caller that arrives meanwhile finds the daemon and starts no
            # second one
            return page_url(wait_for_server(grove_home, process, port=port), target_run)


__all__ = [
    "WebExporter",
]
