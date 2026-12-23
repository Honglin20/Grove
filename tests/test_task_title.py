"""A task is named by what it is for, not by its role and number.

``docs/status/2026-12-23-node-page-work-order.md`` WP2. The title the method gives a task is stored with it;
what is shown is the agent's own purpose (``plan.md``) when there is one, else that title, else the role.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from grove.api import Task
from grove.runtime._contracts import RunRow, TaskRow
from grove.runtime._store_schema import _SCHEMA_DDL
from grove.runtime.orders import parse_order_header, render_work_order_markdown
from grove.runtime.plan import TITLE_LIMIT, display_title, read_task_plan, task_display_title
from grove.runtime.store import SQLiteStore
from grove.spec import RunStatus, TaskKind, TaskStatus


def _row(task_id: str = "t-0001", title: str | None = None) -> TaskRow:
    return TaskRow(
        task_id=task_id, run_id="r-1", name="coder", kind=TaskKind.AGENT, status=TaskStatus.READY, title=title
    )


def test_a_title_is_kept_on_the_task_and_refused_when_blank() -> None:
    assert Task(kind="agent", name="coder", role="coder", title=" 实现方案 1 ").title == "实现方案 1"
    untitled = Task(kind="agent", name="coder", role="coder")
    assert untitled.title is None
    assert untitled.to_dict()["title"] is None
    assert Task(kind="agent", name="coder", role="coder", title="评估基线").to_dict()["title"] == "评估基线"
    for blank in ("", "   "):
        with pytest.raises(ValueError, match=r"Task\.title"):
            Task(kind="agent", name="coder", role="coder", title=blank)


def test_a_task_round_trips_through_the_store_with_and_without_a_title(tmp_path: Path) -> None:
    with SQLiteStore(tmp_path / "grove.db") as store:
        store.insert_task(_row("t-0001", "实现方案 1（通道减半）"))
        store.insert_task(_row("t-0002"))
        titled = store.get_task("r-1", "t-0001")
        untitled = store.get_task("r-1", "t-0002")
        assert titled is not None and titled.title == "实现方案 1（通道减半）"
        assert untitled is not None and untitled.title is None


def test_a_database_from_before_titles_gets_the_column(tmp_path: Path) -> None:
    db = tmp_path / "grove.db"
    old_ddl = _SCHEMA_DDL.replace("    title TEXT,\n", "", 1)
    assert "title TEXT" not in old_ddl
    conn = sqlite3.connect(db)
    conn.executescript(old_ddl)
    conn.execute(
        "INSERT INTO tasks (task_id, run_id, name, kind, status) VALUES ('t-0001', 'r-1', 'coder', 'agent', 'done')"
    )
    conn.commit()
    conn.close()

    with SQLiteStore(db) as store:
        old = store.get_task("r-1", "t-0001")
        assert old is not None and old.title is None and old.name == "coder"
        store.insert_task(_row("t-0002", "评估方案 1"))
        assert store.get_task("r-1", "t-0002").title == "评估方案 1"


def test_what_a_task_is_called_falls_back_in_order() -> None:
    # Nothing from the agent yet: the method's title, else the role
    assert display_title("coder", "实现方案 1", "") == "实现方案 1"
    assert display_title("coder", None, "") == "coder"
    assert display_title("coder", "  ", "") == "coder"
    # The agent's own sentence outranks the method's title
    assert display_title("coder", "实现方案 1", "把通道数减半，并保持精度") == "把通道数减半，并保持精度"
    # A long one is cut, with an ellipsis where it was cut
    assert len(display_title("coder", "长" * 120, "")) == TITLE_LIMIT
    assert display_title("coder", "长" * 120, "").endswith("…")


def test_the_plan_is_read_from_the_task_directory_and_nowhere_else(tmp_path: Path) -> None:
    plan = tmp_path / "tasks" / "t-0001" / "plan.md"
    plan.parent.mkdir(parents=True)
    assert task_display_title(tmp_path, "t-0001", "coder", "实现方案 1") == "实现方案 1"
    # Agents write Markdown: the heading is not the sentence
    plan.write_text("## 目的\n把通道数减半，并保持精度\n", encoding="utf-8")
    assert read_task_plan(tmp_path, "t-0001") == "把通道数减半，并保持精度"
    assert task_display_title(tmp_path, "t-0001", "coder", "实现方案 1") == "把通道数减半，并保持精度"
    # A file of one long line, as an agent may write without a heading
    plan.write_text("长" * 120, encoding="utf-8")
    called = task_display_title(tmp_path, "t-0001", "coder", None)
    assert len(called) == TITLE_LIMIT and called.endswith("…")
    assert read_task_plan(tmp_path, "t-none") == ""


def _run(run_id: str) -> RunRow:
    return RunRow(
        run_id=run_id,
        method_name="m",
        method_dir=str(Path("m").resolve()),
        project_dir="p",
        status=RunStatus.RUNNING,
        seed=1,
    )


def _order(task: TaskRow, tmp_path: Path) -> str:
    return render_work_order_markdown(
        run=_run("r-1"),
        task=task,
        dispatch=1,
        project_dir=tmp_path,
        run_dir=tmp_path,
        work_dir=tmp_path / "work",
        task_dir=tmp_path / "tasks" / task.task_id,
        inputs={},
        env={},
    )


def test_the_work_order_names_the_task_by_its_title_and_keeps_its_header_parseable(tmp_path: Path) -> None:
    titled = TaskRow(
        task_id="t-0003",
        run_id="r-1",
        name="coder",
        kind=TaskKind.AGENT,
        status=TaskStatus.READY,
        role="coder",
        title="实现方案 1（通道减半）",
        brief="按提案改 model.py",
    )
    untitled = TaskRow(task_id="t-0004", run_id="r-1", name="probe", kind=TaskKind.SCRIPT, status=TaskStatus.READY)
    for task, first_line in ((titled, "# 工单：实现方案 1（通道减半）"), (untitled, "# 工单：probe")):
        text = _order(task, tmp_path)
        assert text.splitlines()[0] == first_line
        # The header the tools read is the second line, and says nothing of the title
        header = parse_order_header(text)
        assert header is not None
        assert (header["task_id"], header["task_name"], header["dispatch"]) == (task.task_id, task.name, 1)
