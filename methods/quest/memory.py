"""Workspace memory files, weight SHA256 ledger, anti-tamper & watch guards, and dataset archival."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from grove.api import CollectRecord, CommitInfo, ContextProtocol, TaskDone, TaskFailed, collect_records, thaw_json_value

from . import state as st

_SKIP_SCAN_NAMES: frozenset[str] = frozenset({"train.log", "stop.request", "attempt_status.json"})
_MAX_COMMIT_BYTES: int = 25 * 1024 * 1024
_TEST_INLINE_RE = re.compile(
    r"(?:--split(?:=|\s+)['\"]?test\b|--stage(?:=|\s+)['\"]?confirm\b|QUEST_STAGE\s*=\s*['\"]?confirm\b)",
    re.IGNORECASE,
)


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def write_json_atomic(path: Path, payload: Any) -> None:
    write_text_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2))


def read_json_safe(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def read_eval_output(ev: TaskDone | TaskFailed) -> dict[str, Any]:
    raw = thaw_json_value(ev.output_json)
    merged: dict[str, Any] = dict(raw) if isinstance(raw, Mapping) else {}
    if isinstance(ev, TaskDone):
        for fname in ("output.json", "metrics.json", "result.json", "eval.json"):
            if isinstance(extra := ev.json(fname, default=None), Mapping):
                merged = {**extra, **merged}
    return merged


def _matches_hidden(clean: str, hp: str) -> bool:
    ap, pp = PurePosixPath(clean), PurePosixPath(hp)
    return ap == pp or ap.is_relative_to(pp) or f"/{hp}/" in f"/{clean}/" or clean.endswith(f"/{hp}")


def guard_watch_argv(argv: list[str], *, task_name: str, meta: Mapping[str, Any], work_dir: Path) -> list[str]:
    if task_name not in ("explore", "scout", "critic", "review_train", "researcher", "verify_direction"):
        return argv
    ledger = read_json_safe(work_dir / "ledger.json")
    c_hp = ((ledger.get("contract") or {}).get("hidden_test_paths") or ()) if isinstance(ledger, Mapping) else ()
    raw_all = (*list(meta.get("hidden_test_paths") or ()), *list(c_hp))
    hidden = [str(p).replace("\\", "/").strip("/") for p in raw_all if str(p).strip()]
    for arg in argv:
        norm = arg.replace("\\", "/").strip()
        if "=" in norm and norm.startswith("-"):
            norm = norm.split("=", 1)[1].strip()
        if clean := norm.strip("'\" ").strip("/"):
            for hp in hidden:
                if hp and _matches_hidden(clean, hp):
                    raise ValueError(f"Access to hidden test path {hp!r} is forbidden during {task_name}")
    forbidden = {"--split=test", "--stage=confirm", "--test-only", "quest_stage=confirm"}
    for idx, tok in enumerate(argv):
        low = tok.strip().lower()
        next_low = argv[idx + 1].strip().lower() if idx + 1 < len(argv) else ""
        if (
            low in forbidden
            or _TEST_INLINE_RE.search(tok)
            or (low in ("--split", "--stage") and next_low in ("test", "confirm"))
        ):
            raise ValueError("Test split and QUEST_STAGE=confirm are reserved for formal freeze confirmation")
    return argv


def add_journal(state: dict[str, Any], phase: str, tag: str, message: str) -> None:
    state["journal"].append([str(phase), str(tag), str(message)[:240]])
    if len(state["journal"]) > 200:
        del state["journal"][:-200]


def merge_knowledge(state: dict[str, Any], entries: Any, *, from_cand: str, default_paradigm: str = "whitebox") -> None:
    if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
        return
    valid_st = {"provisional", "verified", "refuted"}
    for raw in entries:
        if not isinstance(raw, Mapping):
            continue
        finding = str(raw.get("finding") or raw.get("insight") or "").strip()
        phenom = str(raw.get("phenomenon") or raw.get("observation") or "").strip()
        if not finding and not phenom:
            continue
        st_val = str(raw.get("status") or "provisional").strip().lower()
        state["knowledge"].append(
            {
                "id": f"K{len(state['knowledge']) + 1:03d}",
                "from_cand": from_cand,
                "paradigm": st.norm_paradigm(raw.get("paradigm"), default=default_paradigm),
                "phenomenon": phenom or finding[:80],
                "finding": finding or phenom,
                "condition": str(raw.get("condition") or "").strip(),
                "verify_next": str(raw.get("verify_next") or "").strip(),
                "status": st_val if st_val in valid_st else "provisional",
            }
        )


def apply_knowledge_updates(state: dict[str, Any], updates: Any) -> None:
    if not isinstance(updates, Sequence) or isinstance(updates, (str, bytes)):
        return
    by_id = {item["id"]: item for item in state["knowledge"]}
    for upd in updates:
        if isinstance(upd, Mapping) and (target := by_id.get(str(upd.get("id") or "").strip())) is not None:
            if (st_val := str(upd.get("status") or "").strip().lower()) in {"provisional", "verified", "refuted"}:
                target["status"] = st_val
            if upd.get("condition"):
                target["condition"] = str(upd["condition"]).strip()


def apply_review_decisions(state: dict[str, Any], decisions: Any, *, now: float, interval: float) -> None:
    seen: set[str] = set()
    for item in decisions if isinstance(decisions, list) else ():
        if not isinstance(item, Mapping):
            continue
        aid = str(item.get("attempt_id") or item.get("id") or "").strip()
        if not (att := state["attempts"].get(aid)):
            continue
        seen.add(aid)
        merge_knowledge(state, item.get("findings"), from_cand=att["cand"])
        if item.get("last_reading"):
            att["last_reading"] = str(item["last_reading"]).strip()[:240]
        act = str(item.get("action") or item.get("decision") or "continue").strip().lower()
        rsn = str(item.get("reason") or "").strip()[:320]
        if act in ("early_stop", "early_stopped", "diagnose"):
            is_diag = act == "diagnose"
            att.update(decision="diagnose" if is_diag else "early_stopped", reason=rsn or act, needs_repair=is_diag)
            if aid in state["training"]:
                request_attempt_stop(att, f"diagnose: {att['reason']}" if is_diag else att["reason"])
            state["replan_needed"] = True
        else:
            nxt = item.get("next_review_seconds")
            step = float(nxt) if st.is_finite_num(nxt) and float(nxt) > 0 else interval
            att.update(
                startup_verified=bool(item.get("startup_verified", True)),
                next_review_wall=now + step,
                decision="continue",
                reason=rsn,
            )
    for aid in state["training"]:
        if aid not in seen and aid in state["attempts"]:
            state["attempts"][aid]["next_review_wall"] = max(
                float(state["attempts"][aid]["next_review_wall"]), now + interval
            )


def apply_critique(ctx: ContextProtocol, ev: TaskDone) -> None:
    s = ctx.state
    raw_c = ev.json("critique.json", default={}) or {}
    c_map = raw_c if isinstance(raw_c, Mapping) else {}
    rid = f"R{len(s['reviews']) + 1:02d}"
    if (rev_md := ev.task.dir / "review.md").is_file():
        write_text_atomic(
            ctx.paths.work_dir / "reviews" / f"{rid}.md", rev_md.read_text(encoding="utf-8", errors="replace")
        )
    for nq in c_map.get("new_questions") or ():
        st.register_question(s, nq)
    apply_knowledge_updates(s, c_map.get("knowledge_updates"))
    s["reviews"].append(
        {
            "id": rid,
            "task_id": ev.task.id,
            "eval_count": s["critic_last_eval_count"],
            "summary": str(c_map.get("summary") or ev.summary or "")[:400],
            "shared_blindspots": list(c_map.get("shared_blindspots") or ()),
            "unexplained_phenomena": list(c_map.get("unexplained_phenomena") or ()),
        }
    )
    s["replan_needed"] = True


def scan_weights(directory: Path, *, max_files: int = 24) -> list[dict[str, Any]]:
    if not directory.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for path in sorted(directory.rglob("*")):
        if len(found) >= max_files:
            break
        skip = (
            path.name.startswith(".")
            or path.name in _SKIP_SCAN_NAMES
            or "__pycache__" in path.parts
            or path.suffix == ".tmp"
        )
        if not path.is_file() or skip:
            continue
        try:
            digest = hashlib.sha256()
            with path.open("rb") as fh:
                while chunk := fh.read(1024 * 1024):
                    digest.update(chunk)
            found.append(
                {
                    "path": str(path),
                    "rel_path": path.relative_to(directory).as_posix(),
                    "bytes": int(path.stat().st_size),
                    "sha256": digest.hexdigest(),
                }
            )
        except OSError:
            continue
    return found


def _overlaps_protected(changed_rel: str, protected_rel: str) -> bool:
    c_clean, p_clean = changed_rel.replace("\\", "/").strip("/"), protected_rel.replace("\\", "/").strip("/")
    if not c_clean or not p_clean:
        return False
    cp, pp = PurePosixPath(c_clean), PurePosixPath(p_clean)
    return cp == pp or cp.is_relative_to(pp) or pp.is_relative_to(cp)


def check_commit_integrity(
    commit: CommitInfo,
    contract: Mapping[str, Any],
    inputs: Mapping[str, Any],
    *,
    worktree_hint: Path | None = None,
    max_bytes: int = _MAX_COMMIT_BYTES,
) -> str | None:
    ev_inp = str(inputs.get("evaluator_path") or "").strip()
    protected = [
        *list(contract.get("locked_paths") or ()),
        *list(contract.get("hidden_test_paths") or ()),
        *([ev_inp] if ev_inp else []),
    ]
    for changed in commit.changed_files:
        for gp in protected:
            if _overlaps_protected(changed, str(gp)):
                return f"modified protected or hidden test path {changed!r} (locked under {gp!r})"
        if worktree_hint is not None:
            try:
                cf = worktree_hint / changed
                if cf.is_file() and cf.stat().st_size > max_bytes:
                    return f"committed oversized file {changed!r} (> {max_bytes // (1024 * 1024)} MB)"
            except OSError:
                pass
    if commit.patch_path is not None:
        try:
            if commit.patch_path.is_file() and commit.patch_path.stat().st_size > max_bytes:
                return f"commit patch exceeds {max_bytes // (1024 * 1024)} MB binary limit"
        except OSError:
            pass
    return None


def request_attempt_stop(attempt: Mapping[str, Any], reason: str) -> None:
    if att_dir := str(attempt.get("attempt_dir") or "").strip():
        write_text_atomic(Path(att_dir) / "stop.request", reason.strip() or "early_stop requested")


def refresh_attempt_readings(state: dict[str, Any]) -> None:
    for aid in state.get("training") or ():
        att = state["attempts"].get(aid)
        if not isinstance(att, Mapping):
            continue
        att_dir = Path(str(att.get("attempt_dir") or ""))
        if isinstance(st_obj := read_json_safe(att_dir / "attempt_status.json"), Mapping) and st_obj.get("last_line"):
            att["last_reading"] = str(st_obj["last_line"]).strip()[:240]  # type: ignore[index]
            continue
        log_file = att_dir / "train.log"
        if log_file.is_file():
            try:
                raw_lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
                if tail := [ln.strip() for ln in raw_lines if ln.strip()]:
                    att["last_reading"] = tail[-1][:240]  # type: ignore[index]
            except OSError:
                pass


def harvest_explorer_notes(ctx: ContextProtocol, cid: str, task_dir: Path) -> None:
    src, dst = task_dir / "research.md", ctx.paths.work_dir / "live" / f"{cid}.md"
    if not src.is_file():
        return
    try:
        text = src.read_text(encoding="utf-8", errors="replace")
        if dst.is_file():
            existing = dst.read_text(encoding="utf-8", errors="replace")
            if text.strip() and text.strip() not in existing:
                write_text_atomic(dst, f"{existing.rstrip()}\n\n---\n\n{text}")
        else:
            write_text_atomic(dst, text)
    except OSError:
        pass


def record_candidate_dataset(ctx: ContextProtocol, cid: str, *, outcome: str = "completed") -> None:
    cand = ctx.state["candidates"].get(cid)
    if not isinstance(cand, Mapping):
        return
    eval_tids = [str(t) for t in (cand.get("eval_task"), cand.get("confirm_task")) if isinstance(t, str) and t.strip()]
    f_keys = (
        "paradigm",
        "start_mode",
        "title",
        "status",
        "valid_metric",
        "confirm_metric",
        "complexity",
        "latency",
        "gain_pct",
        "gain_db",
    )
    rec = CollectRecord(
        key=cid,
        source_task_id=cand.get("code_task") or ctx.state["contract"].get("scout_task"),
        eval_task_ids=eval_tids,
        parent_key=cand.get("parent"),
        outcome=outcome,
        tags=[str(cand.get("paradigm") or "whitebox"), str(cand.get("start_mode") or "reference")],
        fidelity={"stage": "confirm" if cand.get("confirm_metric") is not None else "valid"},
        fields={k: cand.get(k) for k in f_keys},
        merge=True,
    )
    collect_records(ctx, rec)


def init_workspace(ctx: ContextProtocol) -> None:
    work, inp = ctx.paths.work_dir, ctx.inputs
    for sub in ("attempts", "live", "knowledge", "reviews"):
        (work / sub).mkdir(parents=True, exist_ok=True)
    tr_j = json.dumps(dict(inp.get("train_resources") or {}), ensure_ascii=False)
    ev_j = json.dumps(dict(inp.get("eval_resources") or {}), ensure_ascii=False)
    res_lines = [
        "# Quest 运行资源与环境约定",
        "",
        f"- **探索并发上限 (`max_concurrent_explorers`)**: `{inp.get('max_concurrent_explorers', 4)}`",
        f"- **候选预算 (`max_candidates`)**: `{inp.get('max_candidates', 0)}`（0 表示不限）",
        f"- **训练资源 (`train_resources`)**: `{tr_j}` ｜ **评测资源 (`eval_resources`)**: `{ev_j}`",
        (
            f"- **默认复查间隔**: `{inp.get('review_interval_seconds', 180)}s` ｜ "
            f"**软时间窗**: `{inp.get('soft_walltime_seconds', 0)}s`"
        ),
        f"- **外部产物根目录**: `{work / 'attempts'}`",
    ]
    if refs := [str(r) for r in (inp.get("references") or ()) if str(r).strip()]:
        res_lines.extend(["", "## 参考资料线索", *[f"- `{r}`" for r in refs]])
    if note := str(inp.get("execution_notes") or "").strip():
        res_lines.extend(["", "## 用户运行说明", note])
    write_text_atomic(work / "RESOURCES.md", "\n".join(res_lines) + "\n")
    sync_memory_files(ctx)


def _render_research_md(state: Mapping[str, Any]) -> str:
    pm, pdir = state["contract"]["primary_metric"], state["contract"]["primary_direction"]
    m0, best = state["candidates"]["M000"], state.get("best")
    best_s = f"`{best['id']}` ({pm}=`{best['metric']:.6g}`)" if isinstance(best, Mapping) else "暂无"
    m0_s = f"`{m0['valid_metric']:.6g}`" if st.is_finite_num(m0.get("valid_metric")) else "待评测"
    lines = [
        "# Quest 研究态势与假设台账",
        "",
        f"- **阶段**: `{state['phase']}` ｜ **收尾信号**: `{state['closing'] or '无'}`",
        f"- **主指标**: `{pm}` (`{pdir}`) ｜ **M000**: {m0_s} ｜ **最佳**: {best_s}",
        f"- **在途**: 编码=`{state['exploring']}` ｜ 训练=`{state['training']}` ｜ 评测=`{state['evaluating']}`",
        "",
        "## 共同假设与科学问题 (`questions`)",
    ]
    if not state["question_order"]:
        lines.append("- *(暂无已登记问题)*")
    for qid in state["question_order"]:
        q = state["questions"][qid]
        ev_txt = f" — 证据: {q['evidence']}" if q.get("evidence") else ""
        lines.append(f"- **`{qid}`** [{q['status']}] ({q['paradigm']}) {q['premise']} -> {q['question']}{ev_txt}")
    lines.extend(["", "## 候选历史摘要"])
    for cid in state["cand_order"]:
        c = state["candidates"][cid]
        vm = f"{c['valid_metric']:.6g}" if st.is_finite_num(c.get("valid_metric")) else "—"
        cm = f", confirm={c['confirm_metric']:.6g}" if st.is_finite_num(c.get("confirm_metric")) else ""
        head = f"- **`{cid}`** [{c['status']}] ({c['paradigm']}/{c['start_mode']}, p=`{c['parent']}`)"
        lines.append(f"{head}: {pm}=`{vm}{cm}` — {c['title'] or c['summary']}")
    if load := state.get("load"):
        lines.extend(
            [
                "",
                "## 搜索资源记录",
                f"空闲槽秒 {load['idle_slot_s']:.1f}，"
                f"已分配槽秒 {load['assigned_slot_s']:.1f}，已结束任务 {load['jobs']}",
            ]
        )
    if state["notes"]:
        lines.extend(["", "## 用户运行指令 (`notes`)", *[f"- {n}" for n in state["notes"][-10:]]])
    return "\n".join(lines) + "\n"


def _render_training_md(state: Mapping[str, Any]) -> str:
    if not state["attempt_order"]:
        return "# Quest 后台训练台账\n\n*(当前尚无后台训练尝试)*\n"
    rows = [
        f"- **`{aid}`** (cand=`{a['cand']}`, status=`{a['status']}`, "
        f"{'已核实' if a.get('startup_verified') else '待核实'}): dir=`{a['attempt_dir']}`, "
        f"signal=`{a['expected_signal'] or '—'}`, last=`{a['last_reading'] or '—'}`, "
        f"decision=`{a['decision']}` {a['reason']}"
        for aid in state["attempt_order"]
        if (a := state["attempts"].get(aid))
    ]
    return "# Quest 后台训练台账\n\n" + "\n".join(rows) + "\n"


def _render_knowledge_md(state: Mapping[str, Any]) -> str:
    if not state["knowledge"]:
        return "# Quest 跨方向可迁移发现索引\n\n*(暂无收录条目)*\n"
    rows = [
        f"- **`{it['id']}`** [{it['status']}] (from `{it['from_cand']}`, {it['paradigm']}): "
        f"现象: {it['phenomenon']} ｜ 发现: {it['finding']} ｜ "
        f"适用条件: {it['condition'] or '未限定'} ｜ 下一步验证: {it['verify_next'] or '—'}"
        for it in state["knowledge"]
    ]
    return "# Quest 跨方向可迁移发现索引\n\n" + "\n".join(rows) + "\n"


def sync_memory_files(ctx: ContextProtocol) -> None:
    s, work = ctx.state, ctx.paths.work_dir
    refresh_attempt_readings(s)
    write_text_atomic(work / "research.md", _render_research_md(s))
    write_text_atomic(work / "training.md", _render_training_md(s))
    write_text_atomic(work / "knowledge" / "index.md", _render_knowledge_md(s))
    write_json_atomic(work / "ledger.json", thaw_json_value(s))


def build_final_digest(state: Mapping[str, Any]) -> dict[str, Any]:
    contract = state["contract"]
    direction = contract["primary_direction"]
    m0, best = state["candidates"]["M000"], state.get("best")
    win_id = str(best["id"]) if isinstance(best, Mapping) and best.get("id") in state["candidates"] else "M000"
    win = state["candidates"][win_id]
    beats_v = win_id != "M000" and st.is_better(win.get("valid_metric"), m0.get("valid_metric"), direction)
    beats_c = (
        win_id != "M000"
        and st.is_finite_num(win.get("confirm_metric"))
        and st.is_finite_num(m0.get("confirm_metric"))
        and st.is_better(win.get("confirm_metric"), m0.get("confirm_metric"), direction)
    )
    return {
        "closing_reason": state.get("closing") or "completed",
        "branches": state.get("branches", {}),
        "load": state.get("load", {}),
        "contract": contract,
        "winner_id": win_id,
        "winner": win,
        "baseline_m000": m0,
        "beats_m000_on_valid": beats_v,
        "beats_m000_on_confirm": beats_c,
        "target_met_on_valid": st.target_reached(win.get("valid_metric"), contract.get("target"), direction),
        "target_met_on_confirm": st.target_reached(win.get("confirm_metric"), contract.get("target"), direction),
        "front_complexity": state["front_complexity"],
        "front_latency": state["front_latency"],
        "deployment_candidates": state["deployment_candidates"],
        "questions": [state["questions"][qid] for qid in state["question_order"]],
        "knowledge": state["knowledge"],
        "reviews": state["reviews"],
    }


def write_final_manifests(ctx: ContextProtocol) -> tuple[Path, Path]:
    work = ctx.paths.work_dir
    digest = build_final_digest(ctx.state)
    c_keys = ("code_task", "sha", "artifact_dir", "weights", "repro_cmd", "valid_metric", "confirm_metric")
    artifacts = {
        "winner_id": digest["winner_id"],
        "candidates": {
            cid: {k: c.get(k) for k in c_keys}
            for cid, c in ctx.state["candidates"].items()
            if cid == "M000" or c.get("valid_metric") is not None or c.get("weights")
        },
    }
    write_json_atomic(work / "final_digest.json", digest)
    write_json_atomic(work / "artifacts_manifest.json", artifacts)
    return work / "final_digest.json", work / "artifacts_manifest.json"


def archive_final_report(ctx: ContextProtocol, task_dir: Path | None) -> Path:
    dst = ctx.paths.work_dir / "FINAL_QUEST_REPORT.md"
    if task_dir is not None and (src := task_dir / "milestone.md").is_file():
        write_text_atomic(dst, src.read_text(encoding="utf-8", errors="replace"))
        return dst
    digest = build_final_digest(ctx.state)
    win, pm = digest["winner"], digest["contract"]["primary_metric"]
    write_text_atomic(
        dst,
        f"# Quest 最终研究里程碑报告\n\n- **最佳方案**: `{digest['winner_id']}` ({win.get('paradigm')})\n"
        f"- **Valid `{pm}`**: `{win.get('valid_metric')}` ｜ **Confirm `{pm}`**: `{win.get('confirm_metric')}`\n"
        f"- **M000 基线**: Valid=`{digest['baseline_m000'].get('valid_metric')}`, "
        f"Confirm=`{digest['baseline_m000'].get('confirm_metric')}`\n",
    )
    return dst
