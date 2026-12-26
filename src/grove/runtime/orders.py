"""Work-order (``order.md``) generation, immutable dispatch archiving, and header parsing (Spec v3.2 §3.4 & §4.2)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from grove.runtime._contracts import JobRow, RunRow, TaskRow
from grove.runtime.store import write_text_atomic
from grove.spec import deliverable_rel_path

_HEADER_LINE_RE = re.compile(
    r"^run_id:\s*(?P<run_id>[^|\s]+)\s*\|\s*"
    r"task_id:\s*(?P<task_id>[^|\s]+)\s*\|\s*"
    r"dispatch:\s*(?P<dispatch>[0-9]+)\s*\|\s*"
    r"task_name:\s*(?P<task_name>[^|\s]+)\s*\|\s*"
    r"role:\s*(?P<role>[^|\s]+)\s*$"
)


def _rel_display(path: Path, project_dir: Path) -> str:
    resolved_p = Path(path).resolve()
    resolved_proj = Path(project_dir).resolve()
    if resolved_p.is_relative_to(resolved_proj):
        rel = resolved_p.relative_to(resolved_proj).as_posix()
        return f"{rel}/" if resolved_p.is_dir() and not rel.endswith("/") else rel
    return resolved_p.as_posix()


def _dir_display(path: Path, project_dir: Path) -> str:
    disp = _rel_display(path, project_dir)
    return disp if disp.endswith("/") else f"{disp}/"


def build_dispatch_prompt(order_rel_path: str) -> str:
    """Return the fixed 2-line minimal subagent dispatch prompt (Spec v3.2 §3.4)."""
    norm = order_rel_path.replace("\\", "/")
    return (
        f"grove-work-order: {norm}\n"
        "Read the work order file above first, execute it, and call grove_done before ending your response."
    )


def parse_order_header(text: str) -> dict[str, Any] | None:
    """Extract ``{run_id, task_id, dispatch, task_name, role}`` from an ``order.md`` header."""
    for line in text.splitlines()[:8]:
        match = _HEADER_LINE_RE.match(line.strip())
        if match is not None:
            return {
                "run_id": match.group("run_id"),
                "task_id": match.group("task_id"),
                "dispatch": int(match.group("dispatch")),
                "task_name": match.group("task_name"),
                "role": match.group("role"),
            }
    return None


def _format_inputs_env_lines(inputs: Mapping[str, Any], env: Mapping[str, str]) -> list[str]:
    if not inputs and not env:
        return ["(默认运行环境)"]
    out: list[str] = []
    for k, v in inputs.items():
        val_str = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
        out.append(f"{k}: {val_str}")
    for ek, ev in env.items():
        out.append(f"env.{ek}: {ev}")
    return out


def _format_deliverables_lines(task: TaskRow, td_disp: str, project_dir: Path) -> list[str]:
    raw_deliverables = json.loads(task.deliverables_json or "[]")
    lines: list[str] = []
    if isinstance(raw_deliverables, list):
        for entry in raw_deliverables:
            rel = deliverable_rel_path(entry).strip()
            if not rel:
                continue
            note_parts: list[str] = []
            if isinstance(entry, Mapping):
                label = str(entry.get("label") or "").strip()
                caption = str(entry.get("caption") or "").strip()
                if label:
                    note_parts.append(label)
                if caption:
                    note_parts.append(caption)
            if note_parts:
                detail = "：".join(note_parts)
                lines.append(f"- {rel}（{detail}；必须存在于 {td_disp}{rel} 且非空）")
            else:
                lines.append(f"- {rel}（必须存在于 {td_disp}{rel} 且非空）")
    if lines:
        return lines
    if task.worktree_path:
        wt_disp = _rel_display(Path(task.worktree_path), project_dir)
        return [f"- 在代码工作树 `{wt_disp}` 内直接完成文件修改（基座将在完工打卡时自动生成 Git 快照与差异补丁）"]
    return ["- 无额外指定文件（完成后直接调用 `grove_done` 汇报结果）"]


def _format_watch_recovery_lines(
    run_id: str,
    task_id: str,
    active_watch_jobs: Sequence[JobRow],
) -> list[str]:
    if not active_watch_jobs:
        return []
    out = [
        "",
        "## 在途受管子进程续接（崩溃恢复必读）",
        "检测到上一轮派发留有仍在运行的受管后台子进程，严禁重复启动新进程！"
        "请立即携带下列游标无损续接监控（或传 `kill=True` 终止）：",
    ]
    for job in active_watch_jobs:
        out.append(f"- job_id: `{job.job_id}` | last_offset: `{job.last_offset}`")
        out.append(
            f'  `grove_watch(run_id="{run_id}", task_id="{task_id}", '
            f'job_id="{job.job_id}", from_offset={job.last_offset})`'
        )
    return out


def render_work_order_markdown(
    *,
    run: RunRow,
    task: TaskRow,
    dispatch: int,
    project_dir: Path,
    run_dir: Path,
    work_dir: Path,
    task_dir: Path,
    inputs: Mapping[str, Any],
    env: Mapping[str, str],
    protected_paths: Sequence[str] = (),
    mounts: Sequence[str] = (),
    active_watch_jobs: Sequence[JobRow] = (),
) -> str:
    """Render complete Spec v3.2 §3.4 ``order.md`` content including active-watch crash recovery hints."""
    del run_dir
    writable_parts: list[str] = []
    if task.worktree_path:
        writable_parts.append(f"代码工作树 {_dir_display(Path(task.worktree_path), project_dir)}")
    td_disp = _dir_display(task_dir, project_dir)
    wd_disp = _dir_display(work_dir, project_dir)
    writable_parts.extend([f"本任务目录 {td_disp}", f"共享区 {wd_disp}"])

    readonly_parts = ["宿主项目根目录"]
    if mounts:
        readonly_parts.append(f"挂载只读目录 ({', '.join(mounts)})")
    if protected_paths:
        readonly_parts.append(f"受保护路径 ({', '.join(protected_paths)})")

    lines: list[str] = [
        # The title says what the task is for; the task's number is on the next line
        f"# 工单：{task.title or task.name}",
        (
            f"run_id: {run.run_id} | task_id: {task.task_id} | dispatch: {dispatch} | "
            f"task_name: {task.name} | role: {task.role or 'agent'}"
        ),
        f"可写目录：{' 、'.join(writable_parts)}",
        f"受保护只读：{'、'.join(readonly_parts)}",
        "",
        "## 运行输入与环境",
        *_format_inputs_env_lines(inputs, env),
        "",
        "## 要做的事",
        task.brief.strip() or "按角色职责完成本工单要求并产出交付物。",
        "",
        "## 必须交付的文件（相对本任务目录，或工作树变更）",
        *_format_deliverables_lines(task, td_disp, project_dir),
        "",
        "## 开工前先写明目的",
        f"动手之前，把你这一步打算做什么、想解决什么写成一句话（不超过 40 字），存到 `{td_disp}plan.md`，"
        "文件里只写这一句。"
        "看板上这个节点的名字就是它，所以要写得让没看过工单的人也看得懂。",
        *_format_watch_recovery_lines(run.run_id, task.task_id, active_watch_jobs),
        "",
        "## 完工打卡（强制要求）",
        "全部写完并核对无误后，在结束回复前必须调用一次 `grove_done` 工具：",
        f'`grove_done(run_id="{run.run_id}", task_id="{task.task_id}", dispatch={dispatch}, '
        f'status="ok", summary="一句话总结改动")`',
        f'若遇不可恢复阻塞无法完成交付，调用 `grove_done(run_id="{run.run_id}", task_id="{task.task_id}", '
        f'dispatch={dispatch}, status="failed", summary="失败原因")`。',
        "注意：若 `grove_done` 返回缺交付文件或存在未结束受管子进程的报错，必须当场补齐后再重新调用 `grove_done`！",
        "",
    ]
    return "\n".join(lines)


def write_work_order(
    *,
    run: RunRow,
    task: TaskRow,
    dispatch: int,
    project_dir: Path,
    run_dir: Path,
    work_dir: Path,
    task_dir: Path,
    inputs: Mapping[str, Any],
    env: Mapping[str, str],
    protected_paths: Sequence[str] = (),
    mounts: Sequence[str] = (),
    active_watch_jobs: Sequence[JobRow] = (),
) -> tuple[Path, Path]:
    """Atomically write ``tasks/<task_id>/order.md`` AND immutable archive
    ``tasks/<task_id>/orders/dispatch-<n>.md``."""
    markdown = render_work_order_markdown(
        run=run,
        task=task,
        dispatch=dispatch,
        project_dir=project_dir,
        run_dir=run_dir,
        work_dir=work_dir,
        task_dir=task_dir,
        inputs=inputs,
        env=env,
        protected_paths=protected_paths,
        mounts=mounts,
        active_watch_jobs=active_watch_jobs,
    )
    order_path = task_dir / "order.md"
    archive_path = task_dir / "orders" / f"dispatch-{dispatch}.md"
    write_text_atomic(archive_path, markdown)
    write_text_atomic(order_path, markdown)
    return order_path, archive_path


__all__ = [
    "build_dispatch_prompt",
    "parse_order_header",
    "render_work_order_markdown",
    "write_work_order",
]
