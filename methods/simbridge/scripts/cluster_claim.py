"""Atomic multi-server GPU/NPU/TRAINMCP device claim & cluster telemetry (commons/cluster_status.json)."""

from __future__ import annotations

import argparse
import fcntl
import json
import time
from pathlib import Path
from typing import Any


def _load_board(board_path: Path) -> dict[str, Any]:
    if board_path.is_file():
        try:
            data = json.loads(board_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("pools", {})
                data.setdefault("claims", {})
                return data
        except ValueError:
            pass
    return {
        "updated_at_unix": time.time(),
        "observed_free_devices": None,
        "pools": {},
        "claims": {},
    }


def _save_board(board_path: Path, data: dict[str, Any]) -> None:
    data["updated_at_unix"] = round(time.time(), 3)
    board_path.parent.mkdir(parents=True, exist_ok=True)
    board_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _prune_stale_claims(data: dict[str, Any], max_age_sec: float = 43200.0) -> None:
    now = time.time()
    claims = data.get("claims") or {}
    stale = [k for k, v in claims.items() if now - float((v or {}).get("claimed_at_unix") or now) > max_age_sec]
    for k in stale:
        claims.pop(k, None)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=("status", "update-pools", "acquire", "release"))
    ap.add_argument("--work-dir", type=Path, required=True)
    ap.add_argument("--model-id", default="")
    ap.add_argument("--pool", default="default")
    ap.add_argument("--device", default="")
    ap.add_argument("--free-total", type=int, default=-1)
    ap.add_argument("--pools-json", default="")
    ap.add_argument("--note", default="")
    args = ap.parse_args()

    commons = args.work_dir.resolve() / "commons"
    commons.mkdir(parents=True, exist_ok=True)
    lock_path = commons / ".cluster_status.lock"
    board_path = commons / "cluster_status.json"

    with lock_path.open("a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            board = _load_board(board_path)
            _prune_stale_claims(board)
            if args.free_total >= 0:
                board["observed_free_devices"] = int(args.free_total)

            if args.action == "status":
                print(json.dumps(board, ensure_ascii=False, indent=2))
                return 0

            if args.action == "update-pools":
                if args.pools_json.strip():
                    parsed = json.loads(args.pools_json)
                    if isinstance(parsed, dict):
                        board["pools"].update(parsed)
                if args.note:
                    board["note"] = args.note[:240]
                _save_board(board_path, board)
                print(json.dumps({"ok": True, "board": board}, ensure_ascii=False))
                return 0

            if args.action == "acquire":
                if not args.model_id or not args.device:
                    print(
                        json.dumps({"ok": False, "error": "--model-id and --device are required"}, ensure_ascii=False)
                    )
                    return 2
                slot_key = f"{args.pool}::{args.device}"
                # Queue-based pools such as trainmcp allow multiple concurrent remote submissions
                is_queue_pool = "mcp" in args.pool.lower() or args.device.lower() in ("queue", "auto", "remote")
                existing = board["claims"].get(slot_key)
                if not is_queue_pool and existing and existing.get("model_id") != args.model_id:
                    print(
                        json.dumps(
                            {
                                "ok": False,
                                "conflict": slot_key,
                                "held_by": existing.get("model_id"),
                                "active_claims": board["claims"],
                            },
                            ensure_ascii=False,
                        )
                    )
                    return 1
                claim_id = f"{slot_key}::{args.model_id}" if is_queue_pool else slot_key
                board["claims"][claim_id] = {
                    "model_id": args.model_id,
                    "pool": args.pool,
                    "device": args.device,
                    "note": args.note[:160],
                    "claimed_at_unix": round(time.time(), 3),
                }
                _save_board(board_path, board)
                print(json.dumps({"ok": True, "claimed": claim_id, "active_claims": len(board["claims"])}))
                return 0

            # release
            claims = board["claims"]
            removed = [k for k, v in list(claims.items()) if v.get("model_id") == args.model_id or k == args.device]
            for k in removed:
                claims.pop(k, None)
            _save_board(board_path, board)
            print(json.dumps({"ok": True, "released": removed, "active_claims": len(claims)}))
            return 0
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


if __name__ == "__main__":
    raise SystemExit(main())
