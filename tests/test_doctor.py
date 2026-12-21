"""Two things ``grove doctor`` must get right: it survives whatever it finds, and it names what is missing."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path

import pytest

from grove import doctor
from grove.spec import HostName


@pytest.mark.parametrize(
    ("host", "rel", "text", "entry"),
    [
        (HostName.CLAUDE, ".mcp.json", "[1, 2]", "mcpServers.grove"),
        (HostName.CLAUDE, ".mcp.json", '{"mcpServers": ["grove"]}', "mcpServers.grove"),
        (HostName.OPENCODE, "opencode.json", '"just a string"', "mcp.grove"),
        (HostName.CODEX, ".codex/config.toml", "[mcp_servers]\ngrove = 5\n", "[mcp_servers.grove]"),
    ],
)
def test_an_mcp_file_that_parses_to_something_else_is_reported_not_a_crash(
    tmp_path: Path, host: HostName, rel: str, text: str, entry: str
) -> None:
    """A diagnostic must survive what it finds: a file that is not the object the host reads defines no server."""
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    assert doctor._host_mcp_problem(tmp_path, host) == f"{rel} does not define {entry} command"


def test_the_mcp_file_of_each_host(tmp_path: Path) -> None:
    missing = doctor._host_mcp_problem(tmp_path, HostName.OPENCODE)
    assert missing == "opencode.json missing for installed host 'opencode'"
    (tmp_path / "opencode.json").write_text("{broken", encoding="utf-8")
    assert doctor._host_mcp_problem(tmp_path, HostName.OPENCODE).startswith("Invalid opencode.json: ")
    (tmp_path / "opencode.json").write_text('{"mcp": {"grove": {"command": "python"}}}', encoding="utf-8")
    assert doctor._host_mcp_problem(tmp_path, HostName.OPENCODE) is None
    # A host that keeps no such file, or no host installed at all, has nothing to find wrong
    assert doctor._host_mcp_problem(tmp_path, HostName.CLAUDE) == ".mcp.json missing for installed host 'claude'"
    assert doctor._host_mcp_problem(tmp_path, None) is None


def test_the_python_check_names_the_package_that_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    assert doctor._check_python()["status"] == "ok"

    def missing(name: str):
        if name == "markdown_it":
            raise ImportError("No module named 'markdown_it'")
        return import_module(name)

    monkeypatch.setattr(doctor, "import_module", missing)
    check = doctor._check_python()
    assert check["name"] == "python" and check["status"] == "error" and check["ok"] is False
    assert check["detail"].startswith("markdown-it-py dependency missing in ")
