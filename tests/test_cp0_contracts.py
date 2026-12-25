"""CP0 TDD contract test suite for grove.spec, grove.api, grove.runtime._contracts, and grove.cli."""

from __future__ import annotations

import json
import random
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

import grove
from grove import cli
from grove.api import (
    Attention,
    CommitInfo,
    CommitQueryProtocol,
    ContextProtocol,
    Finish,
    Method,
    Note,
    Resumed,
    RunPaths,
    Started,
    Task,
    TaskDone,
    TaskError,
    TaskFailed,
    TaskQueryProtocol,
    TaskView,
)
from grove.runtime._contracts import (
    BudgetTrackerProtocol,
    CommitSnapshot,
    DispatchRow,
    EventRow,
    FourDimMetrics,
    GuardProtocol,
    HostInstallReceipt,
    JobExitReceipt,
    JobHeartbeat,
    JobRow,
    LeaseRow,
    PanelValidationIssue,
    PanelValidatorProtocol,
    ProcessSupervisorProtocol,
    ResourcePoolProtocol,
    RunRow,
    TaskRow,
    WaitOutcome,
    WatchOutcome,
    WatchSpec,
    WebExporterProtocol,
    WorkdirSpec,
    WorkspaceManagerProtocol,
)
from grove.spec import (
    COLOR_ROLES,
    FORBIDDEN_DELIVERABLE_PREFIXES,
    GROVE_HOME_ENV,
    MCP_TOOL_NAMES,
    PACKAGE_VERSION,
    PANEL_TYPES,
    SPEC_VERSION,
    VALID_NODE_STATES,
    ColorRole,
    DispatchStatus,
    EventKind,
    FailReason,
    HostName,
    JobStatus,
    NodeState,
    NotesPolicy,
    PanelType,
    RunStatus,
    TaskKind,
    TaskStatus,
    WatchEventKind,
    is_compatible_spec_version,
    parse_duration_seconds,
    resolve_grove_home,
)

# ---------------------------------------------------------------------------
# 1. Spec v3.2 Constants & StrEnums
# ---------------------------------------------------------------------------


class TestSpecConstantsAndEnums:
    def test_versions_and_compatibility(self) -> None:
        assert PACKAGE_VERSION == "0.3.1"
        assert grove.__version__ == "0.3.1"
        assert SPEC_VERSION == "3.2"
        assert is_compatible_spec_version("3.1") is True
        assert is_compatible_spec_version("3.2") is True
        assert is_compatible_spec_version("3.0") is True
        assert is_compatible_spec_version("3.2") is True
        assert is_compatible_spec_version("2.9") is False
        assert is_compatible_spec_version("4.0") is False
        assert is_compatible_spec_version("v3.1") is False
        assert is_compatible_spec_version("3") is False
        assert is_compatible_spec_version("") is False

    def test_core_enums_match_spec_v3_1(self) -> None:
        assert set(TaskKind) == {"agent", "script"}
        assert TaskKind.AGENT == "agent"
        assert TaskKind.SCRIPT == "script"

        assert {"ready", "running", "done", "failed", "cancelled"}.issubset(set(TaskStatus))
        assert {"running", "stalled", "attention", "finished", "stopped", "failed"} == set(RunStatus)
        assert {"started", "task_done", "task_failed", "note", "resumed"} == set(EventKind)

    def test_all_ten_fail_reasons_present(self) -> None:
        expected = {
            "agent_failed",
            "agent_aborted",
            "deliverable_missing",
            "exit",
            "timeout",
            "idle_timeout",
            "matched_abort",
            "killed",
            "lost",
            "guard_violation",
        }
        assert set(FailReason) == expected
        assert FailReason.MATCHED_ABORT == "matched_abort"
        assert FailReason.IDLE_TIMEOUT == "idle_timeout"
        assert FailReason.GUARD_VIOLATION == "guard_violation"
        assert FailReason.AGENT_ABORTED == "agent_aborted"

    def test_forbidden_deliverable_prefixes(self) -> None:
        assert tuple(FORBIDDEN_DELIVERABLE_PREFIXES) == (
            "report",
            "summary",
            "findings",
            "analysis",
        )

    def test_all_13_panel_types_including_steps(self) -> None:
        expected = (
            "progress",
            "scatter",
            "bars",
            "stats",
            "table",
            "markdown",
            "stems",
            "lineage",
            "grouped",
            "tradeoff",
            "deviation",
            "slope",
            "steps",
            "graph",
            "heatmap",
            "distribution",
            "image",
            "gallery",
        )
        assert len(PANEL_TYPES) == 18
        assert set(PANEL_TYPES) == set(expected)
        assert "steps" in PANEL_TYPES
        assert "line" not in PANEL_TYPES  # merged into progress(draw="line") per panel-contract.md
        assert set(PanelType) == set(expected)

    def test_color_roles_and_valid_node_states(self) -> None:
        expected_roles = {
            "primary",
            "neutral",
            "violet",
            "blue",
            "amber",
            "coral",
            "good",
            "bad",
            "indigo",
            "lilac",
            "teal",
            "dim",
            "faint",
            "ink",
            "ink2",
            "ink3",
            # The run's baseline, drawn by the base layer alone (2026-12-23 node-page work order §4.3)
            "baseline",
        }
        assert set(COLOR_ROLES) == expected_roles
        assert set(ColorRole) == expected_roles
        assert COLOR_ROLES[-1] == "baseline"  # added at the end: the sixteen roles a method names keep their order

        assert tuple(VALID_NODE_STATES) == ("pending", "running", "done", "failed")
        assert set(NodeState) == {"pending", "running", "done", "failed"}

    def test_mcp_tool_names_and_auxiliary_enums(self) -> None:
        assert tuple(MCP_TOOL_NAMES) == (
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
        assert set(NotesPolicy) == {"accept", "reject"}
        assert set(HostName) == {"claude", "cac", "codex", "opencode"}
        assert {"starting", "running", "exited", "failed", "killed", "lost"}.issubset(set(JobStatus))
        assert {"running", "ok", "failed", "aborted", "cancelled"}.issubset(set(DispatchStatus))
        assert {
            "until_matched",
            "fail_matched",
            "idle_timeout",
            "timeout",
            "window_timeout",
            "exited",
            "killed",
        } == set(WatchEventKind)

    def test_parse_duration_seconds(self) -> None:
        assert parse_duration_seconds("500ms") == pytest.approx(0.5)
        assert parse_duration_seconds("30s") == pytest.approx(30.0)
        assert parse_duration_seconds("20m") == pytest.approx(1200.0)
        assert parse_duration_seconds("12h") == pytest.approx(43200.0)
        assert parse_duration_seconds("2d") == pytest.approx(172800.0)
        assert parse_duration_seconds("1h30m") == pytest.approx(5400.0)
        assert parse_duration_seconds("1.5m") == pytest.approx(90.0)
        assert parse_duration_seconds(45) == pytest.approx(45.0)
        assert parse_duration_seconds(2.5) == pytest.approx(2.5)

        for invalid in ("", "   ", "0s", "0", 0, -10, "-5m", True, False, "20x", "m20", float("nan"), float("inf")):
            with pytest.raises((ValueError, TypeError)):
                parse_duration_seconds(invalid)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 2. Public Method Author SDK (grove.api)
# ---------------------------------------------------------------------------


class TestPublicApiTasksAndSignals:
    def test_valid_agent_task_and_immutability(self) -> None:
        raw_meta: dict[str, Any] = {"cand": "c0007", "nested": [1, 2]}
        raw_deliverables = ["change.json", "sub/patch_notes.json"]
        raw_workdir = {"from": "task:t-0017", "parents": ["t-0017", "t-0012"]}
        raw_env = {"CUSTOM_FLAG": "1"}

        task = Task(
            kind="agent",
            name="implement",
            role="executor",
            brief="Modify architecture module",
            deliverables=raw_deliverables,
            workdir=raw_workdir,
            env=raw_env,
            timeout="30m",
            meta=raw_meta,
            tag="planned",
        )

        assert task.kind == TaskKind.AGENT
        assert task.kind == "agent"
        assert task.name == "implement"
        assert task.role == "executor"
        assert task.deliverables == ("change.json", "sub/patch_notes.json")
        assert task.workdir is not None
        assert task.workdir["from"] == "task:t-0017"
        assert tuple(task.workdir["parents"]) == ("t-0017", "t-0012")
        assert task.timeout_seconds == pytest.approx(1800.0)
        assert task.meta["cand"] == "c0007"
        assert task.tag == "planned"

        # Mutating caller inputs must not affect frozen Task
        raw_meta["cand"] = "mutated"
        raw_meta["nested"].append(99)
        raw_deliverables.append("report.md")
        raw_workdir["parents"].append("t-9999")
        raw_env["CUSTOM_FLAG"] = "2"

        assert task.meta["cand"] == "c0007"
        assert list(task.meta["nested"]) == [1, 2]
        assert task.deliverables == ("change.json", "sub/patch_notes.json")
        assert tuple(task.workdir["parents"]) == ("t-0017", "t-0012")
        assert task.env is not None and task.env["CUSTOM_FLAG"] == "1"

        with pytest.raises((TypeError, AttributeError)):
            task.name = "other"  # type: ignore[misc]
        with pytest.raises(TypeError):
            task.meta["cand"] = "other"  # type: ignore[index]

    def test_valid_script_task_with_watch_resources_and_cwd(self) -> None:
        task = Task(
            kind="script",
            name="train",
            argv=["python", "train.py", "--steps", "50"],
            cwd="task:t-0021",
            resources={"acc_pool": 2, "port": 1},
            timeout="12h",
            watch={
                "abort_regex": [r"OutOfMemoryError", r"metric[\s:=]+nan"],
                "idle_timeout": "20m",
                "output_regex": r"score[\s:=]+(?P<score>[0-9.]+)",
            },
            meta={"cand": "c0007"},
        )
        assert task.kind == TaskKind.SCRIPT
        assert task.argv == ("python", "train.py", "--steps", "50")
        assert task.cwd == "task:t-0021"
        assert task.resources is not None and dict(task.resources) == {"acc_pool": 2, "port": 1}
        assert task.timeout_seconds == pytest.approx(43200.0)
        assert task.watch is not None
        assert tuple(task.watch["abort_regex"]) == (r"OutOfMemoryError", r"metric[\s:=]+nan")
        assert task.watch["idle_timeout"] == "20m"

    def test_workdir_supported_on_both_agent_and_script(self) -> None:
        agent_t = Task(kind="agent", name="code", role="coder", workdir={})
        assert agent_t.workdir is not None
        assert agent_t.workdir["from"] == "HEAD"
        assert tuple(agent_t.workdir["parents"]) == ()

        script_t = Task(
            kind="script",
            name="bench",
            argv=["bash", "run_bench.sh"],
            workdir={"from": "task:t-0003", "parents": ["t-0003", "t-0001"]},
        )
        assert script_t.workdir is not None
        assert script_t.workdir["from"] == "task:t-0003"
        assert tuple(script_t.workdir["parents"]) == ("t-0003", "t-0001")

        # Cannot combine workdir and cwd on script task
        with pytest.raises(ValueError, match=r"workdir.*cwd|cwd.*workdir"):
            Task(
                kind="script",
                name="conflict",
                argv=["python", "run.py"],
                workdir={"from": "HEAD"},
                cwd="task:t-0001",
            )

    @pytest.mark.parametrize(
        "bad_deliverable",
        [
            "report.md",
            "REPORT.json",
            "Report_v2.txt",
            "summary.md",
            "SUMMARY_FINAL.json",
            "findings.yaml",
            "Findings-01.md",
            "analysis.py",
            "ANALYSIS",
            "nested/dir/ReportCard.json",
            "nested/summary.txt",
        ],
    )
    def test_forbidden_deliverable_prefixes_rejected_case_insensitively(self, bad_deliverable: str) -> None:
        with pytest.raises(ValueError, match=r"(?i)forbidden|deliverable|report|summary|findings|analysis"):
            Task(
                kind="agent",
                name="write_doc",
                role="writer",
                deliverables=[bad_deliverable],
            )

    def test_non_prefix_deliverable_names_allowed_and_unsafe_paths_rejected(self) -> None:
        ok_task = Task(
            kind="agent",
            name="write_ok",
            role="writer",
            deliverables=["output.json", "directions.json", "my_report.json", "pre_summary.txt"],
        )
        assert len(ok_task.deliverables) == 4

        for unsafe_path in ("", "   ", "/etc/passwd", "../escape.json", "sub/../../escape.json", ".", "..", "dir/"):
            with pytest.raises(ValueError):
                Task(kind="agent", name="bad_path", role="writer", deliverables=[unsafe_path])

    def test_cross_kind_and_malformed_field_validation(self) -> None:
        # Unknown kind or empty name
        with pytest.raises(ValueError):
            Task(kind="hybrid", name="x", role="r")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            Task(kind="agent", name="   ", role="r")

        # Agent missing role or carrying script-only fields
        with pytest.raises(ValueError, match="role"):
            Task(kind="agent", name="impl")
        with pytest.raises(ValueError, match="argv"):
            Task(kind="agent", name="impl", role="exec", argv=["echo", "hi"])
        with pytest.raises(ValueError, match="cwd"):
            Task(kind="agent", name="impl", role="exec", cwd="task:t-0001")
        with pytest.raises(ValueError, match="watch"):
            Task(kind="agent", name="impl", role="exec", watch={"idle_timeout": "5m"})
        with pytest.raises(ValueError, match="resources"):
            Task(kind="agent", name="impl", role="exec", resources={"slot": 1})

        # Script missing argv or carrying agent-only fields
        with pytest.raises(ValueError, match="argv"):
            Task(kind="script", name="eval")
        with pytest.raises(ValueError, match="argv"):
            Task(kind="script", name="eval", argv=[])
        with pytest.raises(ValueError, match="argv"):
            Task(kind="script", name="eval", argv=[""])
        with pytest.raises(ValueError, match="role"):
            Task(kind="script", name="eval", argv=["python", "e.py"], role="exec")
        with pytest.raises(ValueError, match="brief"):
            Task(kind="script", name="eval", argv=["python", "e.py"], brief="do work")
        with pytest.raises(ValueError, match="deliverables"):
            Task(kind="script", name="eval", argv=["python", "e.py"], deliverables=["out.json"])
        with pytest.raises(ValueError, match="cwd"):
            Task(kind="script", name="eval", argv=["python", "e.py"], cwd="task:")

    def test_workdir_watch_resources_and_meta_edge_cases(self) -> None:
        # Workdir invalid keys / bad task ref / bare string parents
        with pytest.raises(ValueError, match="workdir"):
            Task(kind="agent", name="a", role="r", workdir={"unknown_key": "HEAD"})
        with pytest.raises(ValueError, match="task:"):
            Task(kind="agent", name="a", role="r", workdir={"from": "task:"})
        with pytest.raises(ValueError, match="parents"):
            Task(kind="agent", name="a", role="r", workdir={"from": "HEAD", "parents": "t-0001"})  # type: ignore[dict-item]
        with pytest.raises(ValueError, match="parents"):
            Task(kind="agent", name="a", role="r", workdir={"from": "HEAD", "parents": [""]})

        # Watch validation: unknown key, invalid regex, unnamed output_regex, bad idle_timeout
        with pytest.raises(ValueError, match="watch"):
            Task(kind="script", name="s", argv=["true"], watch={"unknown": "1"})
        with pytest.raises(ValueError, match="regex"):
            Task(kind="script", name="s", argv=["true"], watch={"abort_regex": ["[unclosed"]})
        with pytest.raises(ValueError, match="named"):
            Task(kind="script", name="s", argv=["true"], watch={"output_regex": r"score=([0-9.]+)"})
        with pytest.raises(ValueError):
            Task(kind="script", name="s", argv=["true"], watch={"idle_timeout": "0s"})

        # Resources validation: 0, negative, bool, empty pool name, float
        for bad_res in ({"slot": 0}, {"slot": -1}, {"slot": True}, {"": 1}, {"slot": 1.5}):
            with pytest.raises((ValueError, TypeError)):
                Task(kind="script", name="s", argv=["true"], resources=bad_res)  # type: ignore[arg-type]

        # Empty dict resources allowed on script (e.g. method.yml default {})
        t_empty_res = Task(kind="script", name="s", argv=["true"], resources={})
        assert not t_empty_res.resources

        # Non-JSON-serializable meta rejected (including NaN)
        with pytest.raises((ValueError, TypeError)):
            Task(kind="agent", name="a", role="r", meta={"bad": float("nan")})
        with pytest.raises((ValueError, TypeError)):
            Task(kind="agent", name="a", role="r", meta={"bad": object()})

    def test_finish_and_attention_signals(self) -> None:
        fin = Finish("budget_spent", summary="50 candidates evaluated")
        assert fin.reason == "budget_spent"
        assert fin.summary == "50 candidates evaluated"

        with pytest.raises(ValueError):
            Finish("")

        att = Attention("Evaluator failed 5 times without score")
        assert att.message == "Evaluator failed 5 times without score"
        with pytest.raises(ValueError):
            Attention("   ")


class TestPublicApiEventsAndProtocols:
    def test_task_done_json_and_commit_info(self, tmp_path: Path) -> None:
        task_dir = tmp_path / "t-0001"
        task_dir.mkdir()
        (task_dir / "output.json").write_text(json.dumps({"status": "executed", "val": 42}), encoding="utf-8")
        (task_dir / "nested").mkdir()
        (task_dir / "nested" / "items.json").write_text("[1, 2, 3]", encoding="utf-8")
        (task_dir / "corrupt.json").write_text("{broken json", encoding="utf-8")

        outside = tmp_path / "outside.json"
        outside.write_text('{"secret": true}', encoding="utf-8")

        tv = TaskView(
            id="t-0001",
            name="implement",
            kind=TaskKind.AGENT,
            status=TaskStatus.DONE,
            dir=task_dir,
            role="executor",
            meta={"cand": "c0001"},
            dispatch=1,
        )
        commit = CommitInfo(
            base_commit="1111111",
            head_commit="2222222",
            patch_path=task_dir / "patch.diff",
            changed_files=("src/model.py",),
            diff_stat="1 file changed, 10 insertions(+)",
        )
        ev = TaskDone(
            task=tv,
            summary="Implemented candidate c0001",
            output_json={"score": 0.91},
            exit_code=0,
            duration=12.4,
            log_path=task_dir / "job.log",
            commit=commit,
        )

        assert ev.json("output.json") == {"status": "executed", "val": 42}
        assert ev.json("nested/items.json") == [1, 2, 3]

        # Graceful non-crashing default for missing or malformed JSON (matching methods.md usage)
        assert ev.json("missing.json") is None
        assert ev.json("missing.json", default={}) == {}
        assert ev.json("corrupt.json") is None

        # Strict mode raises underlying FileNotFoundError / JSONDecodeError
        with pytest.raises(FileNotFoundError):
            ev.json("missing.json", strict=True)
        with pytest.raises(json.JSONDecodeError):
            ev.json("corrupt.json", strict=True)

        # Path traversal / absolute path ALWAYS raises ValueError
        with pytest.raises(ValueError):
            ev.json("../outside.json")
        with pytest.raises(ValueError):
            ev.json(str(outside))
        with pytest.raises(ValueError):
            ev.json("")

        # CommitInfo supports both attribute and dict-style lookup (grove-v3.md §3.2)
        assert ev.commit is not None
        assert ev.commit.base_commit == "1111111"
        assert ev.commit["head_commit"] == "2222222"
        assert ev.commit.get("changed_files") == ("src/model.py",)
        assert "diff_stat" in ev.commit
        assert ev.commit.to_dict()["base_commit"] == "1111111"

    def test_task_failed_and_task_error_reasons(self, tmp_path: Path) -> None:
        tv = TaskView(
            id="t-0002",
            name="train",
            kind="script",
            status="failed",
            dir=tmp_path / "t-0002",
        )
        err = TaskError(
            reason="matched_abort",
            message="Aborted on stream match",
            matched_line="RuntimeError: OOM at step 14",
        )
        assert err.reason == FailReason.MATCHED_ABORT
        assert "matched_abort" in str(err)

        failed = TaskFailed(task=tv, error=err, exit_code=-9)
        assert failed.error.reason == FailReason.MATCHED_ABORT
        assert failed.error.matched_line == "RuntimeError: OOM at step 14"

        guard_err = TaskError(reason=FailReason.GUARD_VIOLATION, message="evaluator.py tampered")
        assert guard_err.reason == FailReason.GUARD_VIOLATION

        with pytest.raises(ValueError):
            TaskError(reason="not_a_valid_reason")

    def test_started_note_resumed_and_method_abc(self, tmp_path: Path) -> None:
        s = Started()
        n = Note("Try increasing depth based on c0002")
        r = Resumed(after=45.5)
        assert n.text.startswith("Try")
        assert r.after == pytest.approx(45.5)
        assert isinstance(s, Started)

        with pytest.raises(ValueError):
            Resumed(after=-1.0)
        with pytest.raises(ValueError):
            Resumed(after=float("nan"))

        # Abstract Method cannot be instantiated without on_event
        with pytest.raises(TypeError):
            Method()  # type: ignore[abstract]

        class DummyTasks:
            def get(self, task_id: str) -> TaskView | None:
                return None

            def list(
                self,
                *,
                status: TaskStatus | str | Iterable[TaskStatus | str] | None = None,
                name: str | Iterable[str] | None = None,
            ) -> list[TaskView]:
                return []

        class DummyCommits:
            def get(self, task_id: str) -> CommitInfo | None:
                return None

        class DummyCtx:
            def __init__(self) -> None:
                self.state: dict[str, Any] = {}
                self.inputs: Mapping[str, Any] = {"max_rounds": 3}
                self.env: Mapping[str, str] = {}
                self.paths = RunPaths(
                    run_dir=tmp_path / "run",
                    work_dir=tmp_path / "run" / "work",
                    method_dir=tmp_path / "method",
                    project_dir=tmp_path,
                )
                self.tasks: TaskQueryProtocol = DummyTasks()
                self.commits: CommitQueryProtocol = DummyCommits()
                self.rng = random.Random(42)
                self.wall_seconds = 0.0
                self.headlines: list[tuple[str, bool]] = []

            def publish(self, panels: Sequence[Mapping[str, Any]]) -> list[Any]:
                return []

            def headline(self, text: str, notify: bool = False) -> None:
                self.headlines.append((text, notify))

            def log(self, text: str) -> None:
                pass

        ctx = DummyCtx()
        assert isinstance(ctx.tasks, TaskQueryProtocol)
        assert isinstance(ctx.commits, CommitQueryProtocol)
        assert isinstance(ctx, ContextProtocol)

        class MinimalMethod(Method):
            def on_event(self, ctx: ContextProtocol, event: Any) -> list[Task | Finish | Attention]:
                ctx.state["seen"] = True
                return [Finish("completed", summary="ok")]

        m = MinimalMethod()
        actions = m.on_event(ctx, Started())
        assert len(actions) == 1 and isinstance(actions[0], Finish)
        assert m.on_finish(ctx, "completed") is None


# ---------------------------------------------------------------------------
# 3. Internal Runtime Contracts (grove.runtime._contracts)
# ---------------------------------------------------------------------------


class TestInternalRuntimeContracts:
    def test_four_dim_metrics_generic_resource_seconds(self) -> None:
        metrics = FourDimMetrics(
            wall_seconds=3600.0,
            active_seconds=2400.0,
            agent_seconds=320.5,
            resource_seconds={"device_pool_a": 4800.0, "port": 2400.0},
        )
        payload = metrics.to_dict()
        assert payload == {
            "wall_seconds": 3600.0,
            "active_seconds": 2400.0,
            "agent_seconds": 320.5,
            "resource_seconds": {"device_pool_a": 4800.0, "port": 2400.0},
        }
        restored = FourDimMetrics.from_dict(payload)
        assert restored == metrics

        with pytest.raises(ValueError):
            FourDimMetrics(wall_seconds=-1.0)
        with pytest.raises(ValueError):
            FourDimMetrics(resource_seconds={"pool": -5.0})
        with pytest.raises(ValueError):
            FourDimMetrics(resource_seconds={"": 10.0})

    def test_watch_spec_and_watch_outcome_inband_self_prompting(self) -> None:
        ws = WatchSpec.from_mapping(
            {
                "abort_regex": [r"OOM", r"NaN"],
                "idle_timeout": "15m",
                "output_regex": r"metric=(?P<metric>[0-9.]+)",
            }
        )
        assert ws.abort_regex == ("OOM", "NaN")
        assert ws.idle_timeout_seconds == pytest.approx(900.0)
        assert ws.output_regex == (r"metric=(?P<metric>[0-9.]+)",)

        # Non-terminal WatchOutcome MUST enforce must_continue=True and populate instruction
        non_term = WatchOutcome(
            job_id="j-0009",
            event=WatchEventKind.WINDOW_TIMEOUT,
            terminal=False,
            next_offset=4096,
            log_tail="step 100...\n",
        )
        assert non_term.must_continue is True
        assert non_term.instruction is not None
        assert "j-0009" in non_term.instruction
        assert "4096" in non_term.instruction
        payload = non_term.to_payload()
        assert list(payload.keys())[-2:] == ["must_continue", "instruction"]

        # Terminal WatchOutcome MUST have must_continue=False
        term = WatchOutcome(
            job_id="j-0009",
            event=WatchEventKind.EXITED,
            terminal=True,
            next_offset=8192,
            exit_code=0,
        )
        assert term.must_continue is False
        assert term.instruction is None

    def test_workdir_spec_commit_snapshot_and_rows(self, tmp_path: Path) -> None:
        wd = WorkdirSpec.from_mapping({"from": "task:t-0004", "parents": ["t-0004", "t-0002"]})
        assert wd.is_from_task is True
        assert wd.source_task_id == "t-0004"
        assert wd.to_dict() == {"from": "task:t-0004", "parents": ["t-0004", "t-0002"]}

        snap = CommitSnapshot(
            run_id="r-001",
            task_id="t-0005",
            ref_name="refs/grove/r-001/t-0005",
            base_commit="aaa111",
            head_commit="bbb222",
            parent_task_id="t-0004",
            ref_task_ids=("t-0004", "t-0002"),
            changed_files=("model.py",),
            diff_stat="1 file changed",
            patch_path=tmp_path / "patch.diff",
        )
        ci = snap.to_commit_info()
        assert isinstance(ci, CommitInfo)
        assert ci.head_commit == "bbb222"
        assert ci.changed_files == ("model.py",)

        run_row = RunRow(
            run_id="r-001",
            method_name="custom_method",
            method_dir=str(tmp_path / "methods" / "custom_method"),
            project_dir=str(tmp_path),
            status=RunStatus.RUNNING,
            seed=12345,
            config_json="{}",
            state_json="{}",
            resource_seconds_json='{"slot": 12.5}',
        )
        assert run_row.metrics().resource_seconds == {"slot": 12.5}

        ev_row = EventRow(seq=1, run_id="r-001", kind=EventKind.STARTED, payload_json="{}")
        task_row = TaskRow(
            task_id="t-0001",
            run_id="r-001",
            name="step1",
            kind=TaskKind.AGENT,
            status=TaskStatus.READY,
            role="worker",
        )
        disp_row = DispatchRow(
            run_id="r-001",
            task_id="t-0001",
            dispatch=1,
            status=DispatchStatus.RUNNING,
            order_path=str(tmp_path / "order.md"),
        )
        job_row = JobRow(
            job_id="j-0001",
            run_id="r-001",
            task_id="t-0002",
            status=JobStatus.STARTING,
            argv_json='["python", "eval.py"]',
            cwd=str(tmp_path),
        )
        lease_row = LeaseRow(
            lease_id="l-0001",
            run_id="r-001",
            pool_name="slot",
            token="0",
            holder_kind="job",
            holder_id="j-0001",
        )
        issue = PanelValidationIssue(
            panel_index=0,
            panel_id="p1",
            panel_type="progress",
            field="data.y.direction",
            reason="direction must be 'min' or 'max'",
        )
        receipt = HostInstallReceipt(
            host=HostName.CLAUDE,
            project_dir=tmp_path,
            method_names=("demo",),
            written_files=(".mcp.json",),
            backup_files=(),
            git_exclude_entries=("/.grove/", "/grove.yml"),
            installed_at=100.0,
        )

        assert ev_row.seq == 1
        assert task_row.status == TaskStatus.READY
        assert disp_row.dispatch == 1
        assert job_row.last_offset == 0
        assert lease_row.token == "0"
        assert issue.to_dict()["panel_id"] == "p1"
        assert receipt.to_dict()["host"] == "claude"

        # Verify all Wave 1 subsystem Protocols are runtime_checkable
        for proto in (
            ProcessSupervisorProtocol,
            ResourcePoolProtocol,
            BudgetTrackerProtocol,
            WorkspaceManagerProtocol,
            GuardProtocol,
            PanelValidatorProtocol,
            WebExporterProtocol,
        ):
            assert getattr(proto, "_is_runtime_protocol", False) is True

    def test_security_and_sqlite_row_enum_coercion(
        self, tmp_path: Path, require_symlink_privilege: None
    ) -> None:
        # 1. Git flag injection and whitespace in workdir['from'] rejected
        for bad_ref in ("--upload-pack=evil", "-f", "HEAD ~1", "main\nbranch"):
            with pytest.raises(ValueError):
                Task(kind="agent", name="impl", role="exec", workdir={"from": bad_ref})

        # 2. Task.to_dict() produces plain json.dumps-compatible payload
        task = Task(
            kind="script",
            name="eval",
            argv=["python", "eval.py"],
            workdir={"from": "task:t-0001", "parents": ["t-0001"]},
            resources={"slot": 2},
            watch={"abort_regex": ["ERR"], "idle_timeout": "5m", "output_regex": r"v=(?P<v>[0-9]+)"},
            meta={"nested": {"items": [1, 2, 3]}},
        )
        encoded = json.dumps(task.to_dict())
        decoded = json.loads(encoded)
        assert decoded["kind"] == "script"
        assert decoded["meta"]["nested"]["items"] == [1, 2, 3]

        # 3. Symlink inside task.dir pointing outside task.dir rejected by TaskDone.json()
        task_dir = tmp_path / "t-sym"
        task_dir.mkdir()
        secret = tmp_path / "secret.json"
        secret.write_text('{"leak": 1}', encoding="utf-8")
        (task_dir / "link.json").symlink_to(secret)
        tv = TaskView(id="t-sym", name="impl", kind="agent", status="done", dir=task_dir)
        done_ev = TaskDone(task=tv)
        with pytest.raises(ValueError, match="escapes"):
            done_ev.json("link.json")

        # 4. SQLite raw string columns automatically coerce to canonical StrEnums
        t_row = TaskRow(
            task_id="t-01",
            run_id="r-01",
            name="eval",
            kind="script",  # type: ignore[arg-type]
            status="failed",  # type: ignore[arg-type]
            error_reason="guard_violation",  # type: ignore[arg-type]
        )
        assert isinstance(t_row.kind, TaskKind) and t_row.kind is TaskKind.SCRIPT
        assert isinstance(t_row.status, TaskStatus) and t_row.status is TaskStatus.FAILED
        assert isinstance(t_row.error_reason, FailReason) and t_row.error_reason is FailReason.GUARD_VIOLATION

        with pytest.raises(ValueError):
            EventRow(seq=0, run_id="r-01", kind=EventKind.STARTED)
        with pytest.raises(ValueError):
            TaskRow(task_id="t-01", run_id="r-01", name="eval", kind="bad", status="ready")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 4. CLI Skeleton & Entry Point
# ---------------------------------------------------------------------------


class TestCliSkeleton:
    def test_cli_version_and_help(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit) as exc_ver:
            cli.main(["--version"])
        assert exc_ver.value.code == 0
        out_ver = capsys.readouterr().out
        assert "0.3.1" in out_ver

        with pytest.raises(SystemExit) as exc_help:
            cli.main(["--help"])
        assert exc_help.value.code == 0
        out_help = capsys.readouterr().out
        for subcmd in (
            "install",
            "start",
            "next",
            "done",
            "wait",
            "watch",
            "note",
            "status",
            "control",
            "serve",
            "apply",
            "doctor",
        ):
            assert subcmd in out_help

    def test_cli_subcommand_parsing_and_pluggable_handler_registry(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        parser = cli.build_parser()
        ns_done = parser.parse_args(
            ["done", "--run-id", "r-1", "--task-id", "t-1", "--dispatch", "2", "--status", "ok", "--summary", "done"]
        )
        assert ns_done.command == "done"
        assert ns_done.run_id == "r-1"
        assert ns_done.task_id == "t-1"
        assert ns_done.dispatch == 2
        assert ns_done.status == "ok"

        called: dict[str, Any] = {}

        def fake_doctor_handler(args: Any) -> int:
            called["json"] = args.json
            return 0

        registry = cli.create_default_registry()
        registry.bind("doctor", fake_doctor_handler)
        rc = cli.main(["doctor", "--json"], registry=registry)
        assert rc == 0
        assert called["json"] is True

        # Empty invocation prints help and exits cleanly with 0
        rc_empty = cli.main([])
        assert rc_empty == 0
        assert "grove" in capsys.readouterr().out.lower()

    def test_python_m_grove_entrypoint(self) -> None:
        repo_src = Path(__file__).resolve().parents[1] / "src"
        env = {"PYTHONPATH": str(repo_src)}
        proc = subprocess.run(
            [sys.executable, "-m", "grove", "--version"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0
        assert "0.3.1" in proc.stdout

    def test_cli_watch_env_resources_and_double_dash_stripping(self) -> None:
        parser = cli.build_parser()

        # Repeatable KEY=VALUE & POOL=COUNT + leading '--' stripped while preserving inner '--flag'
        ns = parser.parse_args(
            [
                "watch",
                "--run-id",
                "r-01",
                "--task-id",
                "t-01",
                "--env",
                "ALPHA=1",
                "--env",
                "BETA=two=2",
                "--resources",
                "slot=2",
                "--resources",
                "port=1",
                "--",
                "python",
                "worker.py",
                "--flag",
                "val",
            ]
        )
        assert ns.env == {"ALPHA": "1", "BETA": "two=2"}
        assert ns.resources == {"slot": 2, "port": 1}
        assert ns.argv == ["python", "worker.py", "--flag", "val"]

        # JSON object syntax for --env and --resources + direct argv without '--'
        ns_json = parser.parse_args(
            [
                "watch",
                "--run-id",
                "r-01",
                "--task-id",
                "t-01",
                "--env",
                '{"GAMMA": "3"}',
                "--resources",
                '{"acc": 4}',
                "bash",
                "probe.sh",
            ]
        )
        assert ns_json.env == {"GAMMA": "3"}
        assert ns_json.resources == {"acc": 4}
        assert ns_json.argv == ["bash", "probe.sh"]

        # Invalid --env and --resources rejected by parser
        for bad_args in (
            ["watch", "--run-id", "r", "--task-id", "t", "--env", "NO_EQUALS"],
            ["watch", "--run-id", "r", "--task-id", "t", "--resources", "slot=0"],
            ["watch", "--run-id", "r", "--task-id", "t", "--resources", '{"slot": true}'],
        ):
            with pytest.raises(SystemExit):
                parser.parse_args(bad_args)


# ---------------------------------------------------------------------------
# 5. CP0 Review Regression Tests
# ---------------------------------------------------------------------------


class TestCp0ReviewRegressions:
    def test_deliverable_segment_whitespace_rejected(self) -> None:
        for sneaky_path in ("sub/ report.md", "sub/ SUMMARY.json", "sub /out.json", "sub/out.json\t"):
            with pytest.raises(ValueError):
                Task(kind="agent", name="a", role="r", deliverables=[sneaky_path])

    def test_strict_cross_kind_field_rejection_parity(self) -> None:
        # Agent rejects ANY non-None resources (even falsy {}, [], "", 0)
        for bad_agent_res in ({}, [], "", 0):
            with pytest.raises(ValueError, match="resources"):
                Task(kind="agent", name="a", role="r", resources=bad_agent_res)  # type: ignore[arg-type]

        # Script validates brief type first and rejects non-sequence or non-empty deliverables
        with pytest.raises(TypeError, match="brief"):
            Task(kind="script", name="s", argv=["true"], brief=123)  # type: ignore[arg-type]
        for bad_script_deliv in (0, "", "out.json", ["out.json"]):
            with pytest.raises(ValueError, match="deliverables"):
                Task(kind="script", name="s", argv=["true"], deliverables=bad_script_deliv)  # type: ignore[arg-type]

    def test_task_done_and_task_failed_field_and_oserror_validation(self, tmp_path: Path) -> None:
        task_dir = tmp_path / "t-err"
        task_dir.mkdir()
        plain_file = task_dir / "existing_file.txt"
        plain_file.write_text("hello", encoding="utf-8")

        tv = TaskView(id="t-err", name="step", kind="agent", status="done", dir=task_dir)
        err = TaskError(reason=FailReason.EXIT, message="non-zero")

        # Parent-path-is-a-file read error: handled gracefully when strict=False, raised when strict=True.
        # strict=True re-raises the OS error, so the concrete class is platform-specific
        # (NotADirectoryError on POSIX, FileNotFoundError on Windows) — both are OSError.
        done_ev = TaskDone(task=tv)
        assert done_ev.json("existing_file.txt/sub.json") is None
        assert done_ev.json("existing_file.txt/sub.json", default={"fallback": 1}) == {"fallback": 1}
        with pytest.raises(OSError):
            done_ev.json("existing_file.txt/sub.json", strict=True)

        # TaskDone commit type validation
        with pytest.raises(TypeError, match="commit"):
            TaskDone(task=tv, commit="bad_commit")  # type: ignore[arg-type]

        # TaskFailed exit_code, duration, and commit validation
        with pytest.raises(TypeError, match="exit_code"):
            TaskFailed(task=tv, error=err, exit_code=True)
        with pytest.raises(TypeError, match="duration"):
            TaskFailed(task=tv, error=err, duration=True)
        with pytest.raises(ValueError, match="duration"):
            TaskFailed(task=tv, error=err, duration=-99.0)
        with pytest.raises(ValueError, match="duration"):
            TaskFailed(task=tv, error=err, duration=float("nan"))
        with pytest.raises(TypeError, match="commit"):
            TaskFailed(task=tv, error=err, commit="bad_commit")  # type: ignore[arg-type]

    def test_four_dim_metrics_immutability_and_workdir_spec_parity(self) -> None:
        m = FourDimMetrics(wall_seconds=10.0, resource_seconds={"pool_a": 5.0})
        with pytest.raises(TypeError):
            m.resource_seconds["pool_a"] = -999.0  # type: ignore[index]
        assert isinstance(m.to_dict()["resource_seconds"], dict)

        # WorkdirSpec enforces git-ref safety and normalizes optional 'task:' prefix in parents
        wd = WorkdirSpec(from_ref="task:t-0004", parents=["task:t-0004", "t-0002", "t-0004"])
        assert wd.parents == ("t-0004", "t-0002")

        task_wd = Task(
            kind="agent",
            name="impl",
            role="exec",
            workdir={"from": "task:t-0004", "parents": ["task:t-0004", "t-0002"]},
        )
        assert task_wd.workdir is not None
        assert tuple(task_wd.workdir["parents"]) == ("t-0004", "t-0002")

        for bad_ref in ("--upload-pack=evil", "-f", "HEAD ~1", "ref\nname", "task:"):
            with pytest.raises(ValueError):
                WorkdirSpec(from_ref=bad_ref)
        for bad_parents in ("t-0001", ["--bad"], ["task:"], ["a b"]):
            with pytest.raises(ValueError):
                WorkdirSpec(from_ref="HEAD", parents=bad_parents)  # type: ignore[arg-type]

    def test_wait_outcome_heartbeat_exit_receipt_and_grove_home(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # WaitOutcome in-band self-prompting contract
        wait_cont = WaitOutcome(changed=False, terminal=False)
        assert wait_cont.must_continue is True
        assert wait_cont.instruction is not None and "grove_wait" in wait_cont.instruction
        assert list(wait_cont.to_payload().keys())[-2:] == ["must_continue", "instruction"]

        wait_done = WaitOutcome(changed=True, terminal=True)
        assert wait_done.must_continue is False
        assert wait_done.instruction is None
        assert wait_done.to_payload() == {"changed": True, "terminal": True, "must_continue": False}

        # JobHeartbeat (.hb) roundtrip & validation
        hb = JobHeartbeat(job_id="j-01", pid=1234, pgid=1234, create_time=100.5, updated_at=105.0)
        assert JobHeartbeat.from_dict(hb.to_dict()) == hb
        with pytest.raises(ValueError):
            JobHeartbeat(job_id="j-01", pid=0, pgid=1234, create_time=1.0, updated_at=1.0)

        # JobExitReceipt (.exit.json) roundtrip & immutability
        rec = JobExitReceipt(
            job_id="j-01",
            exit_code=1,
            finished_at=200.0,
            term_reason="matched_abort",  # type: ignore[arg-type]
            matched_line="OOM",
            output_json={"step": 10},
            final_offset=512,
        )
        assert rec.term_reason is FailReason.MATCHED_ABORT
        with pytest.raises(TypeError):
            rec.output_json["step"] = 99  # type: ignore[index]
        assert JobExitReceipt.from_dict(rec.to_dict()) == rec

        # WorkspaceManagerProtocol.apply_snapshot & GuardProtocol mounts signature check
        assert hasattr(WorkspaceManagerProtocol, "apply_snapshot")
        assert "mounts" in GuardProtocol.check_tool_access.__code__.co_varnames
        assert "run-page.html" in (WebExporterProtocol.export_run_archive.__doc__ or "")

        # GROVE_HOME resolution
        assert GROVE_HOME_ENV == "GROVE_HOME"
        custom_home = tmp_path / "isolated_grove_home"
        monkeypatch.setenv("GROVE_HOME", str(custom_home))
        assert resolve_grove_home() == custom_home.resolve()
        assert resolve_grove_home(env={}) == (Path.home() / ".grove").resolve()
