#!/usr/bin/env bash
# Decision gate script for prof_opt (po_gate).
# Evaluates shadow-workspace round history and writes {"decision": "loop"|"report", "reason": "..."}
# to $GROVE_OUTPUT_JSON (when set) and stdout.
set -euo pipefail

# Delegate to $PROF_OPT_WORKSPACE/scripts/gate_node.sh when deployed there, avoiding self-recursion.
if [ -z "${PROF_OPT_GATE_DELEGATED:-}" ] && [ -n "${PROF_OPT_WORKSPACE:-}" ]; then
  _ws_gate="${PROF_OPT_WORKSPACE}/scripts/gate_node.sh"
  if [ -f "${_ws_gate}" ]; then
    _self_dir="$(cd "$(dirname "$0")" && pwd -P)"
    _self_path="${_self_dir}/$(basename "$0")"
    _ws_dir="$(cd "$(dirname "${_ws_gate}")" && pwd -P)"
    _ws_path="${_ws_dir}/$(basename "${_ws_gate}")"
    if [ "${_self_path}" != "${_ws_path}" ]; then
      export PROF_OPT_GATE_DELEGATED=1
      exec bash "${_ws_gate}" "$@"
    fi
  fi
fi

MAX_ROUNDS=20
IDLE_ROUND_CAP=5
WORKSPACE="${PROF_OPT_WORKSPACE:-}"

while [ $# -gt 0 ]; do
  case "$1" in
    --max-rounds)
      [ $# -ge 2 ] || { echo "gate_node.sh: --max-rounds requires an integer argument" >&2; exit 2; }
      MAX_ROUNDS="$2"
      shift 2
      ;;
    --max-rounds=*)
      MAX_ROUNDS="${1#*=}"
      shift
      ;;
    --idle-round-cap)
      [ $# -ge 2 ] || { echo "gate_node.sh: --idle-round-cap requires an integer argument" >&2; exit 2; }
      IDLE_ROUND_CAP="$2"
      shift 2
      ;;
    --idle-round-cap=*)
      IDLE_ROUND_CAP="${1#*=}"
      shift
      ;;
    --workspace)
      [ $# -ge 2 ] || { echo "gate_node.sh: --workspace requires a path argument" >&2; exit 2; }
      WORKSPACE="$2"
      shift 2
      ;;
    --workspace=*)
      WORKSPACE="${1#*=}"
      shift
      ;;
    *)
      echo "gate_node.sh: unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

case "${MAX_ROUNDS}" in
  ''|*[!0-9]*) echo "gate_node.sh: --max-rounds must be a positive integer, got '${MAX_ROUNDS}'" >&2; exit 2 ;;
esac
case "${IDLE_ROUND_CAP}" in
  ''|*[!0-9]*) echo "gate_node.sh: --idle-round-cap must be a non-negative integer, got '${IDLE_ROUND_CAP}'" >&2; exit 2 ;;
esac

# The interpreter running Grove is handed over as GROVE_PYTHON; otherwise take the first of the
# usual names that actually starts. On Windows `python3` can be the Microsoft Store alias: it is on
# PATH but only prints an installation hint and exits with 49.
PY_BIN=""
for _cand in "${GROVE_PYTHON:-}" python3 python py; do
  [ -n "${_cand}" ] || continue
  _found="$(command -v "${_cand}" 2>/dev/null || true)"
  if [ -n "${_found}" ] && "${_found}" -c "" >/dev/null 2>&1; then
    PY_BIN="${_found}"
    break
  fi
done
if [ -z "${PY_BIN}" ]; then
  echo "gate_node.sh: no working Python interpreter found (set GROVE_PYTHON)" >&2
  exit 127
fi

"${PY_BIN}" - "${MAX_ROUNDS}" "${IDLE_ROUND_CAP}" "${WORKSPACE}" <<'PY'
import glob
import json
import os
import sys
import tempfile

max_rounds = int(sys.argv[1])
idle_cap = int(sys.argv[2])
workspace = sys.argv[3].strip()
env_completed = int(os.environ.get("PROF_OPT_COMPLETED_ROUNDS", "1") or "1")
out_json_path = (os.environ.get("GROVE_OUTPUT_JSON") or os.environ.get("OUTPUT_JSON") or "").strip()

completed_rounds = None
idle_rounds = 0
winner_found = False
explicit_decision = None
explicit_reason = ""

state_file = os.path.join(workspace, "state.json") if workspace else ""
if state_file and os.path.isfile(state_file):
    try:
        with open(state_file, "r", encoding="utf-8") as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        st = {}
    if isinstance(st, dict):
        if st.get("decision") in ("loop", "report"):
            explicit_decision = st["decision"]
            explicit_reason = str(st.get("reason") or f"explicit {explicit_decision} in state.json")
        winner_found = bool(
            st.get("winner_found")
            or st.get("variant_succeeded")
            or st.get("any_succeeded")
            or st.get("goal_met")
        )
        for key in ("completed_rounds", "round", "current_round"):
            val = st.get(key)
            if not isinstance(val, bool) and isinstance(val, int) and val >= 0:
                completed_rounds = val
                break
        for ikey in ("idle_rounds", "consecutive_idle_rounds"):
            ival = st.get(ikey)
            if not isinstance(ival, bool) and isinstance(ival, int) and ival >= 0:
                idle_rounds = ival
                break
        rounds_arr = st.get("rounds")
        if isinstance(rounds_arr, list):
            if completed_rounds is None:
                completed_rounds = len(rounds_arr)
            for item in rounds_arr:
                if isinstance(item, dict) and (item.get("winner") or item.get("succeeded")):
                    winner_found = True
            if idle_rounds == 0 and rounds_arr:
                trailing_idle = 0
                for item in reversed(rounds_arr):
                    if isinstance(item, dict) and (
                        item.get("idle") is True
                        or item.get("proposed") is False
                        or item.get("status") in ("idle", "no_proposal", "skipped")
                    ):
                        trailing_idle += 1
                    else:
                        break
                idle_rounds = trailing_idle

if completed_rounds is None and workspace:
    rounds_dir = os.path.join(workspace, "rounds")
    if os.path.isdir(rounds_dir):
        round_files = sorted(glob.glob(os.path.join(rounds_dir, "*.json")))
        if round_files:
            completed_rounds = len(round_files)
            trailing_idle = 0
            for rf in reversed(round_files):
                try:
                    with open(rf, "r", encoding="utf-8") as fh:
                        rdata = json.load(fh)
                except (OSError, ValueError):
                    rdata = {}
                if isinstance(rdata, dict) and (rdata.get("winner") or rdata.get("succeeded")):
                    winner_found = True
                if isinstance(rdata, dict) and (
                    rdata.get("idle") is True
                    or rdata.get("proposed") is False
                    or rdata.get("status") in ("idle", "no_proposal", "skipped")
                ):
                    trailing_idle += 1
                else:
                    break
            idle_rounds = trailing_idle

if completed_rounds is None:
    completed_rounds = max(1, env_completed)

if explicit_decision is not None:
    decision = explicit_decision
    reason = explicit_reason
elif winner_found:
    decision = "report"
    reason = f"qualifying variant succeeded at round {completed_rounds}"
elif max_rounds <= 0 or completed_rounds >= max_rounds:
    decision = "report"
    reason = f"max_rounds cap reached ({completed_rounds}/{max_rounds})"
elif idle_cap > 0 and idle_rounds >= idle_cap:
    decision = "report"
    reason = f"idle_round_cap reached ({idle_rounds}/{idle_cap} consecutive idle rounds)"
else:
    decision = "loop"
    reason = f"continuing optimization (round {completed_rounds}/{max_rounds}, idle {idle_rounds}/{idle_cap})"

payload = {"decision": decision, "reason": reason}
encoded = json.dumps(payload, ensure_ascii=False)

if out_json_path:
    parent = os.path.dirname(os.path.abspath(out_json_path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix=".gate_out.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(encoded + "\n")
        os.replace(tmp_path, out_json_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise

print(encoded, flush=True)
PY
