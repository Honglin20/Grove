"""The runtime of Grove: a run's engine and the subsystems it drives (jobs, workspaces, the guard, budgets).

Other packages import the runtime from here: the rows, receipts and value specs of ``_contracts``, the
protocols each subsystem implements, and the two things every process Grove starts shares (``_proc``) with the
atomic file replacement (``_atomic``). The modules of the package itself import each other directly.
"""

from __future__ import annotations

from grove.runtime._atomic import replace_file
from grove.runtime._contracts import (
    AgentRefreshResult,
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
from grove.runtime._proc import NO_WINDOW, InterpreterLaunch, interpreter_for, interpreter_launch

__all__ = [
    "NO_WINDOW",
    "AgentRefreshResult",
    "BudgetTrackerProtocol",
    "CommitSnapshot",
    "DispatchRow",
    "EventRow",
    "FourDimMetrics",
    "GuardProtocol",
    "HostInstallReceipt",
    "InterpreterLaunch",
    "JobExitReceipt",
    "JobHeartbeat",
    "JobRow",
    "LeaseRow",
    "PanelValidationIssue",
    "PanelValidatorProtocol",
    "ProcessSupervisorProtocol",
    "ResourcePoolProtocol",
    "RunRow",
    "TaskRow",
    "WaitOutcome",
    "WatchOutcome",
    "WatchSpec",
    "WebExporterProtocol",
    "WorkdirSpec",
    "WorkspaceManagerProtocol",
    "interpreter_for",
    "interpreter_launch",
    "replace_file",
]
