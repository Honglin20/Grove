"""Subagent transcripts: where the Claude Code family of hosts keeps them, and how Grove finds and reads one."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from grove.host import transcripts as tx

RUN = "r-20261216-090000"


def _write_lines(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _prompt(task_id: str, run_id: str = RUN) -> str:
    return f"grove-work-order: .grove/runs/{run_id}/tasks/{task_id}/order.md\nRead the work order file above first."


def _conversation(task_id: str, *, run_id: str = RUN, note: str = "x") -> list[dict]:
    """A small subagent transcript in the shape Claude Code writes: one record per content block."""
    base = {"cwd": "C:/proj", "sessionId": "s-1", "isSidechain": True, "version": "2.1.333"}
    return [
        {
            **base,
            "type": "user",
            "agentId": "aef1f95570bcbf04b",
            "message": {"role": "user", "content": _prompt(task_id, run_id)},
            "timestamp": "2026-12-16T09:00:00.000Z",
        },
        {"type": "attachment", "message": {"content": []}},
        {
            **base,
            "type": "assistant",
            "message": {
                "role": "assistant",
                "model": "deepseek-flash",
                "id": "msg_1",
                "content": [{"type": "text", "text": f"先读工单，再改 {note}。"}],
            },
            "timestamp": "2026-12-16T09:00:02.000Z",
        },
        {
            **base,
            "type": "assistant",
            "message": {
                "role": "assistant",
                "model": "deepseek-flash",
                "id": "msg_2",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "Read",
                        "input": {"file_path": ".grove/runs/x/order.md"},
                    }
                ],
            },
            "timestamp": "2026-12-16T09:00:03.000Z",
        },
        {
            **base,
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_1",
                        "content": [{"type": "text", "text": "# 工单 t-0001"}],
                    }
                ],
            },
            "timestamp": "2026-12-16T09:00:04.000Z",
        },
        {
            **base,
            "type": "assistant",
            "message": {
                "role": "assistant",
                "model": "deepseek-flash",
                "id": "msg_3",
                "content": [{"type": "thinking", "thinking": "改哪一行"}],
            },
            "timestamp": "2026-12-16T09:00:05.000Z",
        },
        {"type": "api-request", "message": {"role": "assistant", "content": []}},
    ]


@pytest.fixture
def homes(tmp_path: Path) -> list[tuple[str, Path]]:
    return [("claude", tmp_path / "claude-home"), ("cac", tmp_path / "cac-home")]


def test_project_key_replaces_everything_but_letters_and_digits() -> None:
    assert tx.project_key(r"C:\Users\mozzie\AppData\Local\Temp\demo\project") == (
        "C--Users-mozzie-AppData-Local-Temp-demo-project"
    )
    assert tx.project_key("/home/u/a.b_c-d") == "-home-u-a-b-c-d"


def test_config_dirs_follow_the_environment_and_default_to_the_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CAC_CONFIG_DIR", raising=False)
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert [(host, str(root)) for host, root in tx.config_dirs()] == [
        ("claude", str(tmp_path / "home" / ".claude")),
        ("cac", str(tmp_path / "home" / ".cac")),
    ]
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("CAC_CONFIG_DIR", "   ")
    dirs = dict(tx.config_dirs())
    assert dirs["claude"] == tmp_path / "elsewhere"
    assert dirs["cac"] == tmp_path / "home" / ".cac"


class TestFinding:
    def test_claude_and_cac_are_found_the_same_way_under_their_own_directory(self, tmp_path: Path, homes) -> None:
        project = tmp_path / "proj"
        # The same conversation filed under each host's directory: only the directory name differs.
        for _host, root in homes:
            _write_lines(
                root / "projects" / tx.project_key(project) / "s-1" / "subagents" / "agent-a1.jsonl",
                _conversation("t-0001"),
            )
        for host, _ in homes:
            found = tx.find_transcript(project, RUN, "t-0001", homes=[(host, dict(homes)[host])])
            assert found is not None and found.host == host, found
            assert found.path.name == "agent-a1.jsonl"
            assert found.matched_by == "order_path"

    def test_the_bound_agent_id_is_tried_first_and_the_cac_one_is_not_mistaken_for_claude(
        self, tmp_path: Path, homes
    ) -> None:
        project = tmp_path / "proj"
        claude_home, cac_home = homes[0][1], homes[1][1]
        _write_lines(
            cac_home / "projects" / tx.project_key(project) / "s-9" / "subagents" / "agent-cac99.jsonl",
            _conversation("t-0007"),
        )
        _write_lines(
            claude_home / "projects" / tx.project_key(project) / "s-1" / "subagents" / "agent-claude1.jsonl",
            _conversation("t-0007"),
        )

        by_id = tx.find_transcript(project, RUN, "t-0007", agent_id="cac99", homes=homes)
        assert by_id is not None
        assert (by_id.host, by_id.matched_by, by_id.path.name) == ("cac", "agent_id", "agent-cac99.jsonl")

        # Without a usable id the newest transcript started with this work order is taken.
        by_path = tx.find_transcript(project, RUN, "t-0007", homes=homes)
        assert by_path is not None and by_path.matched_by == "order_path"
        for bad_id in ("../x", "a b", "", None):
            assert tx.find_transcript(project, RUN, "t-0007", agent_id=bad_id, homes=homes) is not None

    def test_a_transcript_of_another_task_or_run_is_never_returned(self, tmp_path: Path, homes) -> None:
        project = tmp_path / "proj"
        root = homes[0][1]
        _write_lines(
            root / "projects" / tx.project_key(project) / "s-1" / "subagents" / "agent-a1.jsonl",
            _conversation("t-0002"),
        )
        _write_lines(
            root / "projects" / tx.project_key(project) / "s-2" / "subagents" / "agent-a2.jsonl",
            _conversation("t-0001", run_id="r-other"),
        )
        _write_lines(
            root / "projects" / tx.project_key(project) / "s-3" / "subagents" / "agent-a3.jsonl",
            _conversation("t-0003"),
        )
        assert tx.find_transcript(project, RUN, "t-0001", homes=homes) is None
        # Not even through an agent id that names a file: the prompt must point at this task.
        assert tx.find_transcript(project, RUN, "t-0001", agent_id="a1", homes=homes) is None
        assert tx.find_transcript(project, RUN, "t-0002", agent_id="a1", homes=homes) is not None

    def test_another_spelling_of_the_project_path_still_finds_the_transcript(self, tmp_path: Path, homes) -> None:
        root = homes[0][1]
        real = tmp_path / "Proj"
        _write_lines(
            root / "projects" / tx.project_key(real) / "s-1" / "subagents" / "agent-a1.jsonl",
            _conversation("t-0001"),
        )
        found = tx.find_transcript(tmp_path / "proj", RUN, "t-0001", homes=homes)
        assert found is not None and found.matched_by == "order_path"
        alias_found = tx.find_transcript(tmp_path / "alias" / "proj", RUN, "t-0001", homes=homes)
        assert alias_found is not None and alias_found.matched_by == "order_path"

    def test_no_host_directory_means_no_transcript(self, tmp_path: Path, homes) -> None:
        assert tx.find_transcript(tmp_path / "proj", RUN, "t-0001", homes=homes) is None
        assert tx.find_transcript(tmp_path / "proj", "", "t-0001", homes=homes) is None


    def test_a_long_working_directory_or_prompt_does_not_hide_the_first_record(
        self, tmp_path: Path, homes, require_long_paths: None
    ) -> None:
        """A real record starts with an escaped ``cwd``; the longer the path, the later its ``type`` field comes."""
        project = Path(
            r"C:\Users\someone-with-a-long-name\AppData\Local\Temp\grove-review\demo-git\an-even-longer-project-directory-name-number-one"
        )
        records = _conversation("t-0001")
        for record in records:
            if isinstance(record, dict) and "cwd" in record:
                record["cwd"] = str(project)
        assert '"type"' not in json.dumps(records[0], ensure_ascii=False)[:200]
        # a prompt of some 7000 characters
        records[0]["message"]["content"] = _prompt("t-0001") + "\n" + "背景说明。" * 1500
        _write_lines(
            homes[0][1] / "projects" / tx.project_key(project) / "s-1" / "subagents" / "agent-a1.jsonl", records
        )

        found = tx.find_transcript(project, RUN, "t-0001", homes=homes)
        assert found is not None and found.matched_by == "order_path"
        assert tx.find_transcript(project, RUN, "t-0001", agent_id="a1", homes=homes) is not None


class TestReading:
    def test_records_become_an_ordered_list_without_api_noise_or_repeats(self, tmp_path: Path, homes) -> None:
        project = tmp_path / "proj"
        path = homes[0][1] / "projects" / tx.project_key(project) / "s-1" / "subagents" / "agent-a1.jsonl"
        records = _conversation("t-0001", note="返回值")
        _write_lines(path, records)
        with path.open("a", encoding="utf-8") as handle:
            # A host can write the same assistant block twice (a retried stream); it is shown once.
            handle.write(json.dumps(records[2], ensure_ascii=False) + "\n")
            handle.write("not json at all\n")
        payload = tx.read_transcript(tx.TranscriptLocation("claude", path, "order_path"))

        assert payload["found"] is True and payload["host"] == "claude"
        assert payload["model"] == "deepseek-flash"
        assert payload["started_at"] == "2026-12-16T09:00:00.000Z" and payload["ended_at"] == "2026-12-16T09:00:05.000Z"
        assert payload["truncated"] is False
        kinds = [(m["role"], m["kind"]) for m in payload["messages"]]
        assert kinds == [
            ("user", "text"),
            ("assistant", "text"),
            ("assistant", "tool_use"),
            ("user", "tool_result"),
            ("assistant", "thinking"),
        ]
        first = payload["messages"][0]
        assert "tasks/t-0001/order.md" in first["text"]
        tool = payload["messages"][2]
        assert (tool["tool"], tool["brief"], tool["tool_use_id"]) == ("Read", ".grove/runs/x/order.md", "toolu_1")
        assert json.loads(tool["input"]) == {"file_path": ".grove/runs/x/order.md"}
        assert payload["messages"][3]["text"] == "# 工单 t-0001"
        assert payload["messages"][4]["text"] == "改哪一行"

    def test_long_texts_are_cut_and_marked_and_a_missing_file_is_not_found(self, tmp_path: Path) -> None:
        records = [
            {
                "type": "user",
                "message": {"role": "user", "content": _prompt("t-0001")},
                "timestamp": "2026-12-16T09:00:00Z",
            },
            {
                "type": "assistant",
                "message": {"role": "assistant", "content": [{"type": "text", "text": "很" * 20000}]},
            },
        ]
        path = tmp_path / "agent-a1.jsonl"
        _write_lines(path, records)
        payload = tx.read_transcript(tx.TranscriptLocation("claude", path, "order_path"), max_messages=1)
        assert len(payload["messages"]) == 1 and payload["truncated"] is True

        payload = tx.read_transcript(tx.TranscriptLocation("claude", path, "order_path"))
        assert payload["messages"][1]["text"].endswith("）")
        assert len(payload["messages"][1]["text"]) < 20000

        missing = tx.read_transcript(tx.TranscriptLocation("cac", tmp_path / "nope.jsonl", "order_path"))
        assert missing["found"] is False and missing["messages"] == [] and missing["error"]

    def test_tool_brief_names_the_file_command_or_pattern(self) -> None:
        assert tx._brief("Bash", {"command": "python eval.py", "timeout": 5}) == "python eval.py"
        assert tx._brief("Grep", {"pattern": "def guess", "path": "src"}) == "def guess"
        assert tx._brief("MCP", {"run_id": "r", "status": "ok"}) == '{"run_id": "r", "status": "ok"}'
        assert tx._brief("X", None) == ""
