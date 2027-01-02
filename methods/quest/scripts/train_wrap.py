"""Standalone background training wrapper with process-group early-stop via stop.request (stdlib only)."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _terminate_group(proc: subprocess.Popen[str], *, grace_seconds: float = 5.0) -> None:
    if proc.poll() is not None:
        return
    if os.name != "nt":
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(proc.pid, signal.SIGTERM)
    else:
        with contextlib.suppress(OSError):
            proc.terminate()
    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.1)
    if proc.poll() is None:
        if os.name != "nt":
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(proc.pid, signal.SIGKILL)
        else:
            with contextlib.suppress(OSError):
                proc.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=2.0)


def _parse_args(argv: list[str]) -> tuple[Path, str, float, float, list[str]]:
    sep = argv.index("--") if "--" in argv else -1
    own_args = argv[:sep] if sep >= 0 else argv
    cmd = argv[sep + 1 :] if sep >= 0 else []
    parser = argparse.ArgumentParser(description="Quest background training wrapper")
    parser.add_argument("--attempt-dir", required=True)
    parser.add_argument("--attempt-id", required=True)
    parser.add_argument("--poll-interval", type=float, default=0.25)
    parser.add_argument("--grace-seconds", type=float, default=3.0)
    ns, rest = parser.parse_known_args(own_args)
    full_cmd = cmd or [a for a in rest if a != "--"]
    if not full_cmd:
        raise SystemExit("train_wrap.py requires a training command after '--'")
    return (
        Path(ns.attempt_dir).resolve(),
        str(ns.attempt_id),
        max(0.05, float(ns.poll_interval)),
        max(0.1, float(ns.grace_seconds)),
        full_cmd,
    )


def _render_cmd(raw_cmd: list[str], attempt_dir: Path, attempt_id: str) -> list[str]:
    return [
        tok.replace("$GROVE_PYTHON", sys.executable)
        .replace("{attempt_dir}", str(attempt_dir))
        .replace("{attempt_id}", attempt_id)
        for tok in raw_cmd
    ]


def _emit_receipt(status_path: Path, payload: dict[str, Any]) -> None:
    _write_json_atomic(status_path, payload)
    out_env = os.environ.get("GROVE_OUTPUT_JSON", "").strip()
    if out_env:
        with contextlib.suppress(OSError):
            _write_json_atomic(Path(out_env), payload)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _spawn_child(cmd: list[str], attempt_dir: Path, attempt_id: str, stop_file: Path) -> subprocess.Popen[str]:
    child_env = {
        **os.environ,
        "QUEST_ATTEMPT_DIR": str(attempt_dir),
        "QUEST_ATTEMPT_ID": attempt_id,
        "QUEST_STOP_FILE": str(stop_file),
        "PYTHONUNBUFFERED": "1",
    }
    kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
        "env": child_env,
    }
    if os.name != "nt":
        kwargs["start_new_session"] = True
    else:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return subprocess.Popen(cmd, **kwargs)


def _start_reader(proc: subprocess.Popen[str], log_path: Path, state_box: dict[str, Any]) -> threading.Thread:
    def _pump() -> None:
        assert proc.stdout is not None
        with log_path.open("a", encoding="utf-8") as log_fh:
            for raw_line in proc.stdout:
                log_fh.write(raw_line)
                log_fh.flush()
                sys.stdout.write(raw_line)
                sys.stdout.flush()
                state_box["lines"] += 1
                if stripped := raw_line.strip():
                    state_box["last_line"] = stripped[:300]

    reader = threading.Thread(target=_pump, daemon=True)
    reader.start()
    return reader


def _read_stop_reason(stop_file: Path) -> str:
    reason = ""
    with contextlib.suppress(OSError):
        reason = stop_file.read_text(encoding="utf-8", errors="replace").strip()
    return reason or "early_stop requested"


def main(argv: list[str] | None = None) -> int:
    attempt_dir, attempt_id, poll_sec, grace_sec, raw_cmd = _parse_args(list(sys.argv[1:] if argv is None else argv))
    attempt_dir.mkdir(parents=True, exist_ok=True)
    stop_file = attempt_dir / "stop.request"
    status_path = attempt_dir / "attempt_status.json"

    if stop_file.is_file():
        rsn = _read_stop_reason(stop_file)
        rec = {"attempt_id": attempt_id, "status": "early_stopped", "reason": rsn, "stop_reason": rsn}
        _emit_receipt(status_path, {**rec, "exit_code": 0})
        return 0

    started = time.monotonic()
    proc = _spawn_child(_render_cmd(raw_cmd, attempt_dir, attempt_id), attempt_dir, attempt_id, stop_file)
    state_box: dict[str, Any] = {"lines": 0, "last_line": ""}

    for sig_name in ("SIGTERM", "SIGINT"):
        if sig := getattr(signal, sig_name, None):
            with contextlib.suppress(ValueError, OSError):
                signal.signal(sig, lambda _s, _f: _terminate_group(proc, grace_seconds=min(2.0, grace_sec)))

    reader = _start_reader(proc, attempt_dir / "train.log", state_box)
    last_flush, stopped_early, stop_reason = 0.0, False, ""

    while proc.poll() is None:
        if stop_file.is_file():
            stopped_early, stop_reason = True, _read_stop_reason(stop_file)
            _terminate_group(proc, grace_seconds=grace_sec)
            break
        now = time.monotonic()
        if now - last_flush >= 2.0:
            last_flush = now
            with contextlib.suppress(OSError):
                _write_json_atomic(
                    status_path,
                    {
                        "attempt_id": attempt_id,
                        "status": "running",
                        "pid": proc.pid,
                        "elapsed_seconds": round(now - started, 2),
                        "lines": state_box["lines"],
                        "last_line": state_box["last_line"],
                    },
                )
        time.sleep(poll_sec)

    reader.join(timeout=3.0)
    elapsed = round(time.monotonic() - started, 3)
    if not stopped_early and stop_file.is_file():
        stopped_early, stop_reason = True, _read_stop_reason(stop_file)

    if stopped_early:
        _emit_receipt(
            status_path,
            {
                "attempt_id": attempt_id,
                "status": "early_stopped",
                "reason": stop_reason,
                "stop_reason": stop_reason,
                "exit_code": proc.returncode,
                "elapsed_seconds": elapsed,
                "lines": state_box["lines"],
                "last_line": state_box["last_line"],
            },
        )
        return 0

    rc = int(proc.returncode or 0)
    _emit_receipt(
        status_path,
        {
            "attempt_id": attempt_id,
            "status": "completed" if rc == 0 else "failed",
            "exit_code": rc,
            "elapsed_seconds": elapsed,
            "lines": state_box["lines"],
            "last_line": state_box["last_line"],
        },
    )
    return 0 if rc == 0 else (rc if rc > 0 else 1)


if __name__ == "__main__":
    raise SystemExit(main())
