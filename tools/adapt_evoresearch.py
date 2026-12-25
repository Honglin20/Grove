"""Render Grove agent files from the archived Pi prompts and explicit interface substitutions."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "methods" / "evoresearch"
ROLES = {
    "researcher": "Direct asynchronous population research and choose the final recommendation.",
    "worker": "Implement, measure and explain a single proposal across isolated tasks.",
    "reviewer": "Independently inspect one proposed implementation at the assigned Git commit.",
    "research-explorer": "Investigate a bounded research question and cite the evidence.",
}


def original(name):
    lines = (ROOT / "upstream" / f"{name}.md").read_text(encoding="utf-8").splitlines()

    def excerpt(first, last=None):
        return "\n".join(lines[first - 1 : last or first])

    return excerpt


def summary_instructions(line):
    source = (ROOT / "upstream" / "context.ts.md").read_text(encoding="utf-8")
    return json.loads(source.splitlines()[line - 1].strip().removesuffix(";"))


def researcher(src):
    yield src(1, 13).replace("the Research directory and ", "and ").split(" A pause holds")[0]
    yield """## Grove actions

Inspect code with git show <commit>:<path> or git diff <parent> <commit> in the repository.
Use only the supplied Worker records, assignment_path (the originating decision), report_path,
archive and run paths. Never edit project files. Write decision.json with dispatch and one mode:

- propose: include a nonempty actions array. Each entry is either
  {"action":"launch_worker","parent_worker_id":null,"description":"...","assignment":"..."}
  (null means baseline, otherwise use a completed ID such as "W0001"), or
  {"action":"explore","question":"..."} for a bounded read-only investigation.
- wait: yield until a Worker, investigator or user sends new evidence. No actions.
- refresh: request a fresh decision with your updated handoff. Avoid polling.
- attention: include message describing a blocking conflict for the user.
- finish: after all work settles, include recommend (a completed ID or "baseline") and
  summary with comparative evidence, limitations and a recommendation. Do not include actions.

Use free_slots and admission_closed for launches. Submit independent proposals together.
A null slot count means unlimited capacity. Inspect new_messages for accepted and rejected requests."""
    yield src(17)
    yield "For each run, inspect execution.json in dir and the logs and measurements under dir/run-<number>/."
    yield src(67, 73).split(" Take the best")[0] + " Compare the primary_frontier with nearby alternatives."
    yield src(82, 90).replace("with paths from `get_worker`", "using the supplied paths")
    yield src(92, 97).replace(", cancellations", "") + "\n- `failed`: it did not close normally. Read the reason."
    yield src(101).split(" A problem notice")[0].replace("last four", "last two")
    yield src(103).split(" A run’s")[0].replace("on its final branch", "at its final checkpoint")
    yield src(105, 113)
    yield """## Handoff

Every turn starts fresh. Carry user guidance and open questions in your grove_done summary.
Worker loops continue independently."""
    yield summary_instructions(34)
    yield "For each launch_worker you may include reviewer_background. " + summary_instructions(36)


def worker(src):
    yield (
        src(1, 13)
        .replace("worktree, branch, parent commit, experiment directory", "parent commit")
        .replace("specification in your worktree", "specification")
        .replace(
            "your conversation starts with a summary of that Worker's session; "
            "its code and committed records are in your worktree.",
            "parent_summary contains its report and your initial implementation starts at its delivered commit.",
        )
    )
    yield """## Grove actions

Each order is one phase for your Worker ID. Read your handoff, assignment, previous_review,
last_error and runs. Write decision.json with dispatch and a single action.

- implement: edit only the assigned worktree within scope. Do not stage, commit, reset or switch.
  Grove snapshots the changes. Return action "request_review" when ready (you may include optional
  profile, report, and follow_up:true if you need a post-evaluation decide turn for repetitions).
  Upon approval Grove queues evaluation directly, and auto-completes single-pass runs unless
  follow_up is true, profiles require selection, or evaluation fails.
- decide: inspect the assigned commit with git show and git diff, never change code here.
  Return "revise" to edit in a fresh worktree at this version, "evaluate" to measure the
  approved commit (include profile if profiles are configured), or "rollback" with integer run
  to restore a successful checkpoint. After an inconclusive review, "request_review" retries it.
  Only Grove launches formal evaluations.
- To deliver in decide, return "complete_worker" with status "completed" and a Markdown report.
  Either phase can return "complete_worker" with status "abandoned" and a reasoned report.

Preserve the hypothesis, implementation choices, open issues, findings and next step in your
summary for your next turn. Another Worker cannot see your handoff."""
    yield src(69)
    yield (
        src(75)
        + "\n\n"
        + src(79, 81)
        + "\n- `changes_requested`: Grove returns you directly to `implement`; "
        + "address the findings and request review again."
    )
    yield """After approval, run experiments on that reviewed version. Any revision requires review again.
Repeat measurements and restoration of a successful checkpoint keep approval. Resolve outstanding
review findings before completing. If blocked, explain the problem in an abandonment report."""
    yield src(87)
    yield """Grove queues and launches each measurement using the task's evaluator and fixed conditions.
Inspect execution.json under the recorded dir to confirm what ran. Each run has its own
dir/run-<number>/ for execution.log, metrics.json and evaluator outputs."""
    yield src(95).replace("command string", "command line")
    yield src(99).split(" If the runtime")[0] + " " + src(99).split("before measuring the repaired implementation. ")[1]
    yield src(101, 107)
    yield (
        src(109).split(" The runtime")[0]
        + """ Grove saves each attempt under its task directory.
A rollback restores the approved implementation and retained successes as of the requested run.
Historical runs stay visible and numbering continues forward."""
    )
    yield (
        "Completion uses successful retained runs of the currently approved commit. "
        + "A failed repetition"
        + src(113).split("A failed repetition")[1]
    )
    yield src(115)
    yield "Describe the implementation" + src(117).split("Describe the implementation")[1].split(" The tool")[0]
    yield (
        src(119)
        + "\n\n"
        + src(121).split(" Finish or stop")[0]
        + " Explain why continuing"
        + src(121).split("why continuing")[1]
    )


def reviewer(src):
    yield src(1, 5)
    yield """Use <review_task> and the frozen task files. Treat <researcher_context> as historical
background. Inspect the supplied commit, never the project's current checkout. If there are
earlier findings, verify that they were addressed. Review the full change against the parent."""
    yield "The spec defines" + src(11).split("The spec defines")[1]
    yield src(15) + "\n\n" + src(21, 24)
    yield (
        src(30, 38).replace("Your working directory is the Worker's worktree. ", "").replace(" or `evo-*/` records", "")
    )
    yield src(40, 46)
    yield """Write review.json with dispatch, commit (exact assigned SHA), decision ("approved" or
"changes_requested") and findings (nonempty Markdown with evidence). Request changes if an
essential check remains unresolved. Never implement fixes or launch formal experiments."""


def explorer(src):
    yield src(12, 14)
    yield """Use the supplied Worker IDs, commits, assignment_path, report_path, archive and run paths.
Use the project repository to inspect Git objects without changing any checkout."""
    yield src(22, 24).replace("git -C <worktree>", "git").split(" A completed Worker")[0]
    yield src(26, 30).replace("do not edit files", "write only your requested evidence file")
    yield "Write evidence.json with dispatch and findings (a nonempty Markdown string)."


def render(name):
    role = {"researcher": researcher, "reviewer": reviewer, "worker": worker, "research-explorer": explorer}[name]
    header = f"""---
name: {name}
description: {ROLES[name]}
tools: [read, write, edit, bash, glob, grep]
---"""
    end = """## Grove delivery

Read order.md first. Write the requested JSON object in the task directory, outside the
worktree. Include the exact integer dispatch from this order (not a Worker turn or run number).
Use grove_done for this dispatch with a nonempty summary. Never modify other task directories."""
    return "\n\n".join([header, *role(original(name)), end]) + "\n"


if __name__ == "__main__":
    directory = ROOT / "agents"
    directory.mkdir(exist_ok=True)
    for name in ROLES:
        (directory / f"{name}.md").write_text(render(name), encoding="utf-8", newline="\n")
