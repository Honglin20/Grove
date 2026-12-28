"""Discover Script & LLM Skill proxies in work/lab/proxies and execute offline blind Script Proxy evaluations."""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


def _is_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def _write_out(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _discover_manifests(work_dir: Path) -> list[dict[str, Any]]:
    proxies_root = work_dir / "lab" / "proxies"
    if not proxies_root.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for mpath in sorted(proxies_root.glob("*/manifest.json")):
        try:
            raw = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict):
            continue
        pid = str(raw.get("proxy_id") or mpath.parent.name).strip()
        kind = str(raw.get("kind") or "script").strip().lower()
        direction = str(raw.get("direction") or "max").strip().lower()
        if not pid or kind not in ("script", "skill") or direction not in ("min", "max"):
            continue
        if kind == "script":
            entry = raw.get("entry")
            if not isinstance(entry, list) or not entry or not all(isinstance(x, str) and x.strip() for x in entry):
                continue
        else:
            sfile = str(raw.get("skill_file") or "SKILL.md").strip()
            if not (mpath.parent / sfile).is_file():
                continue
        found.append(
            {
                "id": pid,
                "name": str(raw.get("name") or pid).strip(),
                "kind": kind,
                "direction": direction,
                "hypothesis": str(raw.get("hypothesis") or "").strip(),
                "entry": [str(x) for x in raw.get("entry", [])] if kind == "script" else [],
                "skill_file": str(raw.get("skill_file") or "SKILL.md").strip() if kind == "skill" else "",
                "dir": str(mpath.parent.resolve()),
            }
        )
    return found


def _run_one_script_proxy(
    proxy: dict[str, Any],
    anon_artifact_dir: str,
    work_dir: Path,
    timeout_sec: float,
) -> tuple[float | None, float, str]:
    pdir = Path(proxy["dir"])
    with tempfile.TemporaryDirectory(prefix="sb_proxy_") as tmp_s:
        out_json = Path(tmp_s) / "proxy_out.json"
        argv = [
            tok.replace("{model_dir}", anon_artifact_dir)
            .replace("{out_json}", str(out_json))
            .replace("{work_dir}", str(work_dir))
            .replace("$GROVE_PYTHON", sys.executable)
            for tok in proxy["entry"]
        ]
        env = {**os.environ, "SIMBRIDGE_OFFLINE_BLIND": "1"}
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                argv,
                cwd=pdir,
                env=env,
                capture_output=True,
                text=True,
                timeout=max(5.0, timeout_sec),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return None, round(time.monotonic() - t0, 3), f"Timed out after {timeout_sec}s"
        dur = round(time.monotonic() - t0, 3)
        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout or "")[-240:].strip()
            return None, dur, f"Exit {proc.returncode}: {err_tail}"
        if not out_json.is_file():
            return None, dur, "Proxy did not write {out_json}"
        try:
            payload = json.loads(out_json.read_text(encoding="utf-8"))
        except ValueError as exc:
            return None, dur, f"Invalid proxy JSON: {exc}"
        if isinstance(payload, dict) and _is_num(payload.get("proxy_score")):
            return float(payload["proxy_score"]), dur, ""
        return None, dur, f"Missing finite 'proxy_score' in {payload}"


def _write_blind_anchor_pack(vault_dir: Path, target_mid: str, models_meta: list[dict[str, Any]]) -> str:
    pack_path = vault_dir / "models" / target_mid / "blind_pack.json"
    anchors = [m for m in models_meta if m.get("id") != target_mid and m.get("tier_hint")][:4]
    sanitized = [
        {
            "anchor_alias": f"anchor_{idx:02d}",
            "relative_sim_tier": m["tier_hint"],
            "artifact_dir": m["anon_artifact_dir"],
        }
        for idx, m in enumerate(anchors, start=1)
    ]
    _write_out(pack_path, {"target_alias": "candidate_unseen", "reference_anchors": sanitized})
    return str(pack_path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("prereg", "backfill"), required=True)
    ap.add_argument("--work-dir", type=Path, required=True)
    ap.add_argument("--vault-dir", type=Path, required=True)
    ap.add_argument("--model-id", default="")
    ap.add_argument("--timeout-sec", type=float, default=900.0)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    work_dir = args.work_dir.resolve()
    vault_dir = args.vault_dir.resolve()
    disabled = {str(x) for x in json.loads(os.environ.get("SIMBRIDGE_DISABLED_PROXIES", "[]"))}
    existing_by_proxy: dict[str, list[str]] = json.loads(os.environ.get("SIMBRIDGE_EXISTING_SCORES", "{}"))
    discovered = [p for p in _discover_manifests(work_dir) if p["id"] not in disabled]
    models_meta: list[dict[str, Any]] = json.loads(os.environ.get("SIMBRIDGE_MODELS_META", "[]"))

    if args.mode == "prereg":
        anon_dir = str(vault_dir / "models" / args.model_id / "anon_artifact")
        script_scores: dict[str, dict[str, Any]] = {}
        errors: dict[str, str] = {}
        pending_skills: list[str] = []
        for p in discovered:
            if p["kind"] == "skill":
                pending_skills.append(p["id"])
                continue
            sc, dur, err = _run_one_script_proxy(p, anon_dir, work_dir, args.timeout_sec)
            if sc is not None:
                script_scores[p["id"]] = {"score": sc, "duration_sec": dur}
            else:
                errors[p["id"]] = err
        pack_path = _write_blind_anchor_pack(vault_dir, args.model_id, models_meta)
        _write_out(
            args.out,
            {
                "ok": True,
                "mode": "prereg",
                "model_id": args.model_id,
                "discovered_proxies": discovered,
                "script_scores": script_scores,
                "pending_skills": pending_skills,
                "blind_pack_path": pack_path,
                "errors": errors,
            },
        )
        return 0

    backfill_scores: dict[str, dict[str, float]] = {}
    errors = {}
    for p in discovered:
        if p["kind"] != "script":
            continue
        existing = set(existing_by_proxy.get(p["id"]) or ())
        p_map: dict[str, float] = {}
        for m in models_meta:
            mid = str(m["id"])
            anon_dir = str(m.get("anon_artifact_dir") or "")
            if mid in existing or not anon_dir or not Path(anon_dir).is_dir():
                continue
            sc, _, err = _run_one_script_proxy(p, anon_dir, work_dir, args.timeout_sec)
            if sc is not None:
                p_map[mid] = sc
            elif err:
                errors[f"{p['id']}:{mid}"] = err
        if p_map:
            backfill_scores[p["id"]] = p_map

    _write_out(
        args.out,
        {
            "ok": True,
            "mode": "backfill",
            "discovered_proxies": discovered,
            "backfill_scores": backfill_scores,
            "errors": errors,
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
