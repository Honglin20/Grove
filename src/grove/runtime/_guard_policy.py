"""The tables that say which tool names write files, which read or search them, which run shell commands,
and which operands, interpreters and git subcommands change the workspace."""


from __future__ import annotations

import re

WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "write",
        "write_file",
        "create_file",
        "save_file",
        "fs_write",
        "edit",
        "edit_file",
        "str_replace_editor",
        "str_replace",
        "multiedit",
        "multi_edit",
        "notebookedit",
        "notebook_edit",
        "apply_patch",
        "patch",
        "delete",
        "delete_file",
        "remove_file",
        "move_file",
        "rename_file",
    }
)


READ_TOOLS: frozenset[str] = frozenset(
    {
        "read",
        "read_file",
        "view",
        "view_file",
        "cat",
        "notebookread",
        "notebook_read",
    }
)


GLOB_TOOLS: frozenset[str] = frozenset(
    {
        "glob",
        "list_dir",
        "ls",
        "list_directory",
        "find_files",
        "file_search",
    }
)


GREP_TOOLS: frozenset[str] = frozenset(
    {
        "grep",
        "ripgrep",
        "rg",
        "search",
        "search_files",
        "grep_search",
    }
)


BASH_TOOLS: frozenset[str] = frozenset(
    {
        "bash",
        "sh",
        "shell",
        "run_command",
        "execute_command",
        "terminal",
        "exec",
        "cmd",
        "powershell",
    }
)


WRITE_PATH_KEYS: tuple[str, ...] = (
    "file_path",
    "filePath",
    "path",
    "notebook_path",
    "notebookPath",
    "target_file",
    "targetFile",
    "filepath",
    "file",
    "destination",
    "to_path",
    "toPath",
    "source_path",
    "sourcePath",
)


READ_PATH_KEYS: tuple[str, ...] = (
    "file_path",
    "filePath",
    "path",
    "notebook_path",
    "notebookPath",
    "target_file",
    "targetFile",
    "filepath",
    "file",
)


PATCH_HEADER_RE = re.compile(
    r"^(?:\*\*\*\s+(?:Update|Add|Delete)\s+File:\s+|\*\*\*\s+Move\s+to:\s+|\+\+\+\s+b/|---\s+a/)(?P<path>.+)$",
    re.MULTILINE,
)


ALL_OPERAND_MUTATORS: frozenset[str] = frozenset(
    {
        "rm",
        "unlink",
        "rmdir",
        "touch",
        "mkdir",
        "truncate",
        "shred",
        "chmod",
        "chown",
        "chgrp",
        "tee",
        "mv",
    }
)


DEST_LAST_MUTATORS: frozenset[str] = frozenset({"cp", "install", "rsync", "scp", "ln"})


GIT_MUTATING_SUBCOMMANDS: frozenset[str] = frozenset(
    {
        "checkout",
        "restore",
        "reset",
        "clean",
        "apply",
        "am",
        "revert",
        "stash",
        "commit",
        "merge",
        "rebase",
        "cherry-pick",
        "rm",
        "mv",
        "worktree",
        "update-ref",
        "push",
    }
)


PYTHON_EXECUTABLES: frozenset[str] = frozenset(
    {"python", "python3", "python3.11", "python3.12", "python3.13", "py"}
)


PYTHON_WRITE_ATTRS: frozenset[str] = frozenset(
    {
        "write",
        "writelines",
        "write_text",
        "write_bytes",
        "unlink",
        "remove",
        "rmtree",
        "rmdir",
        "removedirs",
        "rename",
        "renames",
        "replace",
        "chmod",
        "chown",
        "copy",
        "copy2",
        "copyfile",
        "copytree",
        "move",
        "symlink_to",
        "hardlink_to",
        "symlink",
        "link",
        "mkdir",
        "makedirs",
        "touch",
        "truncate",
    }
)


def normalize_tool_name(tool_name: str) -> str:
    """The tool's bare name: Grove's own tools keep their prefix, the rest drop the server's."""
    cleaned = tool_name.strip().lower()
    if cleaned.startswith(("mcp__grove__", "grove_")):
        return cleaned
    if "__" in cleaned:
        cleaned = cleaned.rsplit("__", 1)[-1]
    return cleaned


__all__ = [
    "ALL_OPERAND_MUTATORS",
    "BASH_TOOLS",
    "DEST_LAST_MUTATORS",
    "GIT_MUTATING_SUBCOMMANDS",
    "GLOB_TOOLS",
    "GREP_TOOLS",
    "PATCH_HEADER_RE",
    "PYTHON_EXECUTABLES",
    "PYTHON_WRITE_ATTRS",
    "READ_PATH_KEYS",
    "READ_TOOLS",
    "WRITE_PATH_KEYS",
    "WRITE_TOOLS",
    "normalize_tool_name",
]
