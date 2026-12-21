"""Reading the code a tool was asked to run: the tokens and segments of a shell command, its redirection
operators, and the string literals and write targets of inline Python."""


from __future__ import annotations

import ast
import re
import shlex
from collections.abc import Sequence

from grove.runtime._guard_policy import PYTHON_WRITE_ATTRS

SHELL_SEPARATORS: frozenset[str] = frozenset({";", "&&", "||", "|", "&", "\n"})


OUTPUT_REDIRECT_OPS: frozenset[str] = frozenset({">", ">>", "&>", "&>>", "1>", "1>>", "2>", "2>>", ">|", "<>"})


INPUT_REDIRECT_OPS: frozenset[str] = frozenset({"<", "0<"})


ATTACHED_REDIRECT_RE = re.compile(r"^(?P<op>(?:[012]|&)?>>?|<>|>\||<)(?P<target>.+)$")


SUBSHELL_EXPR_RE = re.compile(r"\$\((?P<body>[^()]+)\)|`(?P<backtick>[^`]+)`")


QUOTED_LITERAL_RE = re.compile(r"""'([^']*)'|"([^"]*)" """)


def tokenize_shell_preserving_operators(command: str) -> list[str]:
    """Split shell command into tokens while separating ``;``, ``&&``, ``||``, ``|``, ``>``, ``>>``, ``<``."""
    spaced = re.sub(r"(&>>|&>|1>>|2>>|1>|2>|>>|>\||<>|&&|\|\||[;|&\n<>])", r" \1 ", command)
    try:
        raw_tokens = shlex.split(spaced, posix=True)
    except ValueError:
        raw_tokens = spaced.split()
    return raw_tokens


def split_shell_segments(tokens: Sequence[str]) -> list[list[str]]:
    segments: list[list[str]] = []
    current: list[str] = []
    for tok in tokens:
        if tok in SHELL_SEPARATORS:
            if current:
                segments.append(current)
                current = []
        else:
            current.append(tok)
    if current:
        segments.append(current)
    return segments


def fold_python_string_expr(node: ast.AST) -> str | None:
    """Fold a constant, a ``+``-chain of them, or a literal-only f-string into its single string value."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = fold_python_string_expr(node.left)
        right = fold_python_string_expr(node.right)
        if left is not None and right is not None:
            return left + right
    if isinstance(node, ast.JoinedStr):
        chunks: list[str] = []
        for part in node.values:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                chunks.append(part.value)
            else:
                return None
        return "".join(chunks)
    return None


# The write-shaped call shapes of inline Python, one group per argument layout
_SINGLE_TARGET_WRITES = (
    "unlink",
    "remove",
    "rmtree",
    "rmdir",
    "removedirs",
    "chmod",
    "chown",
    "mkdir",
    "makedirs",
    "truncate",
)
_MOVING_WRITES = ("rename", "renames", "replace", "move")
_COPY_WRITES = ("copy", "copy2", "copyfile", "copytree")
_PATH_RECEIVERS = ("Path", "PosixPath", "WindowsPath")


def _unparsed_string_literals(code: str) -> tuple[list[str], bool]:
    """The quoted literals and write-intent words of code that does not even parse."""
    strings: list[str] = []
    for m in re.finditer(r"'([^']*)'|\"([^\"]*)\"", code):
        val = m.group(1) if m.group(1) is not None else m.group(2)
        if val:
            strings.append(val)
    lowered = code.lower()
    has_write_intent = any(tok in lowered for tok in ("write", "unlink", "remove", "rmtree", "chmod", "'w'", '"w"'))
    return strings, has_write_intent


def _call_name(node: ast.Call) -> str:
    """The bare name a call is made through: the function's name, or the attribute it is called on."""
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return ""


def _receiver_write_target(node: ast.Call) -> str | None:
    """The folded path of a ``Path(target).write_text(...)`` / ``Path(target).unlink()`` receiver."""
    if not (isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Call)):
        return None
    recv_call = node.func.value
    recv_name = (
        recv_call.func.id
        if isinstance(recv_call.func, ast.Name)
        else (recv_call.func.attr if isinstance(recv_call.func, ast.Attribute) else "")
    )
    if recv_name in _PATH_RECEIVERS and recv_call.args:
        return fold_python_string_expr(recv_call.args[0])
    return None


def _call_write_targets(node: ast.Call, fn_name: str) -> list[str]:
    """The folded path arguments a write-shaped call names: the receiver, and the direct os/shutil targets.

    ``remove(p)``-style calls write their first argument, ``rename(a, b)``/``move(a, b)`` both of the
    first two, and ``copy(src, dst)`` the destination.
    """
    targets: list[str] = []
    receiver_target = _receiver_write_target(node)
    if receiver_target:
        targets.append(receiver_target)
    if fn_name in _SINGLE_TARGET_WRITES and node.args:
        arg0 = fold_python_string_expr(node.args[0])
        if arg0:
            targets.append(arg0)
    elif fn_name in _MOVING_WRITES:
        for a_node in node.args[:2]:
            folded_arg = fold_python_string_expr(a_node)
            if folded_arg:
                targets.append(folded_arg)
    elif fn_name in _COPY_WRITES and len(node.args) >= 2:
        dst_arg = fold_python_string_expr(node.args[1])
        if dst_arg:
            targets.append(dst_arg)
    return targets


def _open_write_target(node: ast.Call) -> tuple[bool, str | None]:
    """Whether an ``open(...)`` call opens for writing, and the folded path it opens when it does."""
    mode_val: str | None = None
    if len(node.args) >= 2:
        mode_val = fold_python_string_expr(node.args[1])
    for kw in node.keywords:
        if kw.arg == "mode":
            mode_val = fold_python_string_expr(kw.value)
    if not mode_val or not any(ch in mode_val for ch in ("w", "a", "x", "+")):
        return False, None
    if not node.args:
        return True, None
    return True, fold_python_string_expr(node.args[0])


def analyze_python_inline_code(code: str) -> tuple[list[str], list[str], bool]:
    """Extract constant & folded-concat string literals, definite write targets, and write intent in ``python -c``."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        strings, has_write_intent = _unparsed_string_literals(code)
        return strings, [], has_write_intent

    strings: list[str] = []
    write_targets: list[str] = []
    has_write_intent = False
    for node in ast.walk(tree):
        folded = fold_python_string_expr(node)
        if folded:
            strings.append(folded)
        if not isinstance(node, ast.Call):
            continue
        fn_name = _call_name(node)
        if fn_name in PYTHON_WRITE_ATTRS:
            has_write_intent = True
            write_targets.extend(_call_write_targets(node, fn_name))
        elif fn_name == "open":
            open_writes, open_target = _open_write_target(node)
            if open_writes:
                has_write_intent = True
                if open_target:
                    write_targets.append(open_target)

    return strings, write_targets, has_write_intent


__all__ = [
    "ATTACHED_REDIRECT_RE",
    "INPUT_REDIRECT_OPS",
    "OUTPUT_REDIRECT_OPS",
    "QUOTED_LITERAL_RE",
    "SHELL_SEPARATORS",
    "SUBSHELL_EXPR_RE",
    "analyze_python_inline_code",
    "fold_python_string_expr",
    "split_shell_segments",
    "tokenize_shell_preserving_operators",
]
