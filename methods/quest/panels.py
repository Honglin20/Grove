"""Academic, zero-defect Grove Web Dashboard visualization suite for Quest."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from grove.api import ContextProtocol, metric_entry

_PARADIGMS: dict[str, tuple[str, str, str, str]] = {
    "baseline": ("M000 原始基线", "M000 基线", "基线", "baseline"),
    "whitebox": ("白盒 · 第一性原理推导", "白盒推导", "白盒", "teal"),
    "greybox": ("灰盒 · 物理先验混合", "灰盒混合", "灰盒", "violet"),
    "blackbox": ("黑盒 · 端到端学习/重构", "黑盒学习", "黑盒", "blue"),
    "synthesis": ("跨范式机理融合", "跨范式融合", "融合", "amber"),
}
_ACTIVE_P: tuple[str, ...] = ("whitebox", "greybox", "blackbox", "synthesis")
_STATUS_INFO: dict[str, tuple[str, str]] = {
    "pending": ("pending", "待派发"),
    "exploring": ("running", "探索编码"),
    "verifying": ("running", "机制核验"),
    "rejected": ("failed", "核验退回"),
    "abandoned": ("failed", "本次未完成验证"),
    "training": ("running", "后台训练"),
    "evaluating": ("running", "评测中"),
    "confirming": ("running", "冻结复测"),
    "evaluated": ("done", "已评测"),
    "verified": ("done", "复测确认"),
    "early_stopped": ("done", "早停淘汰"),
    "disproved": ("done", "证伪归档"),
    "failed": ("failed", "执行失败"),
}
_START_ZH = {"reference": "参考起点", "blank": "空白起点", "deepen": "纵深演进", "synthesis": "跨路融合"}
_PHASE_ZH = {
    "bootstrap": "Stage-0 基线核验",
    "search": "多范式假设搜索",
    "confirm": "独立冻结复测",
    "report": "学术归因总结",
    "done": "已完成",
}
_Q_ZH = {
    "open": "待验证",
    "pending": "待验证",
    "testing": "验证中",
    "active": "验证中",
    "provisional": "初步规律",
    "confirmed": "已证实",
    "verified": "已证实",
    "supported": "已证实",
    "disproved": "已证伪",
    "falsified": "已证伪",
    "refuted": "已证伪",
    "superseded": "已修正",
    "pivoted": "已转向",
}


def _num(v: Any) -> float | None:
    return float(v) if not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v) else None


def _map(raw: Any) -> Mapping[str, Any]:
    return raw if isinstance(raw, Mapping) else {}


def _seq(raw: Any) -> Sequence[Any]:
    return raw if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray)) else ()


def _txt(obj: Mapping[str, Any], key: str, default: str = "") -> str:
    return str(obj.get(key) or "").strip() or default


def _clip(text: Any, limit: int = 80) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else f"{s[: limit - 1]}…"


def _ori(val: float, d: str) -> float:
    return -val if d == "min" else val


def _pmeta(cand: Mapping[str, Any], cid: str) -> tuple[str, str, str, str, str]:
    pid = "baseline" if cid == "M000" else _txt(cand, "paradigm").lower()
    pid = pid if pid in _PARADIGMS and (cid == "M000" or pid != "baseline") else "greybox"
    return (pid, *_PARADIGMS[pid])


def _panel(
    pid: str, ptype: str, title: str, data: dict[str, Any], *, order: int | None = None, views: Sequence[Any] = ()
) -> dict[str, Any]:
    return {
        "id": pid,
        "type": ptype,
        "title": title,
        "span": 2,
        "data": data,
        **({"order": order} if order is not None else {}),
        **({"views": list(views)} if 2 <= len(views) <= 6 else {}),
    }


def _gain_text(cand: Mapping[str, Any], cid: str, m0_v: float | None, p_d: str) -> str | None:
    if (gdb := _num(cand.get("gain_db"))) is not None:
        return f"{gdb:+.2f} dB"
    if (gpct := _num(cand.get("gain_pct"))) is not None:
        return f"{gpct:+.2f}%"
    if (val := _num(cand.get("valid_metric"))) is None or m0_v is None:
        return None
    diff = _ori(val, p_d) - _ori(m0_v, p_d)
    return "0.0%" if cid == "M000" else (f"{(diff / abs(m0_v)) * 100.0:+.2f}%" if abs(m0_v) > 1e-12 else f"{diff:+.4g}")


def _thin(items: Sequence[Any], limit: int, must_keep: set[int] | None = None) -> tuple[list[Any], bool]:
    if (n := len(items)) <= limit:
        return list(items), False
    keep = {0, n - 1, *sorted(i for i in (must_keep or ()) if 0 < i < n - 1)[: max(0, limit - 2)]}
    slots = max(1, limit - len(keep))
    for i in range(slots):
        if len(keep) < limit:
            keep.add((i * (n - 1)) // max(1, slots - 1))
    return [items[i] for i in sorted(keep)[:limit]], True


def _knee_idx(pts: Sequence[tuple[float, float]]) -> int | None:
    if len(pts) < 3:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    x0, xs_w, y0, ys_w = min(xs), max(xs) - min(xs), min(ys), max(ys) - min(ys)
    if xs_w <= 1e-12 or ys_w <= 1e-12:
        return None
    nm = [((x - x0) / xs_w, (y - y0) / ys_w) for x, y in zip(xs, ys, strict=True)]
    (x1, y1), (x2, y2) = nm[0], nm[-1]
    if (ch := math.hypot(dx := x2 - x1, dy := y2 - y1)) <= 1e-12:
        return None
    bd, bi = max((abs(dy * px - dx * py + x2 * y1 - y2 * x1) / ch, i) for i, (px, py) in enumerate(nm[1:-1], 1))
    return bi if bd > 1e-12 else None


def _run_meta(ctx: ContextProtocol) -> dict[str, Any]:
    st, inp = _map(getattr(ctx, "state", None)), _map(getattr(ctx, "inputs", None))
    ct, p_d = (
        _map(st.get("contract")),
        ("min" if _txt(_map(st.get("contract")), "primary_direction", "max").lower() == "min" else "max"),
    )
    cands = {str(k): v for k, v in _map(st.get("candidates")).items() if str(k).strip() and isinstance(v, Mapping)}
    order = list(
        dict.fromkeys([*(str(x).strip() for x in _seq(st.get("cand_order")) if str(x).strip() in cands), *cands])
    )
    m0, b_raw = cands.get("M000"), _map(st.get("best"))
    b_id, b_val = _txt(b_raw, "id"), _num(b_raw.get("metric"))
    if not b_id or b_id not in cands or b_val is None:
        vp = [(c, v) for c in order if (v := _num(cands[c].get("valid_metric"))) is not None]
        b_id, b_val = max(vp, key=lambda it: _ori(it[1], p_d)) if vp else ("", None)
    bc = _num(b_raw.get("confirm_metric"))
    fc = {str(x).strip() for x in _seq(st.get("front_complexity")) if str(x).strip() in cands}
    fl = {str(x).strip() for x in _seq(st.get("front_latency")) if str(x).strip() in cands}
    return {
        "state": st,
        "inputs": inp,
        "phase": _txt(st, "phase", "bootstrap"),
        "p_m": _txt(ct, "primary_metric", "score"),
        "p_d": p_d,
        "target": _num(ct.get("target")),
        "c_m": _txt(ct, "complexity_metric", "complexity"),
        "l_m": _txt(ct, "latency_metric", "latency"),
        "cands": cands,
        "order": order,
        "m0": m0,
        "m0_v": _num(m0.get("valid_metric")) if m0 else None,
        "b_id": b_id,
        "b_val": b_val,
        "b_conf": bc if bc is not None else (_num(cands[b_id].get("confirm_metric")) if b_id in cands else None),
        "fc": fc,
        "fl": fl,
        "fu": fc | fl | ({b_id} if b_id else set()),
    }


def _stats_panel(m: Mapping[str, Any]) -> dict[str, Any]:
    st, cands, order, p_m, p_d, m0_v = m["state"], m["cands"], m["order"], m["p_m"], m["p_d"], m["m0_v"]
    b_id, b_val, b_conf, nm0 = m["b_id"], m["b_val"], m["b_conf"], [c for c in order if c != "M000"]
    tot = {"total": int(mc)} if (mc := _num(m["inputs"].get("max_candidates"))) is not None and int(mc) > 0 else {}
    if b_val is not None and b_id in cands:
        cmp_t = f"{b_id} · {_pmeta(cands[b_id], b_id)[2]}" + (f" · Test = {b_conf:.4g}" if b_conf is not None else "")
        ch_v, g_str = round(b_val, 6), _gain_text(cands[b_id], b_id, m0_v, p_d) or "0.0%"
    else:
        cmp_t, ch_v, g_str = "等待基线与首轮候选评测", "待标定", "0.0%"
    oq = sum(
        1
        for q in _map(st.get("questions")).values()
        if isinstance(q, Mapping) and _txt(q, "status", "open") in ("open", "active")
    )
    ev_n = sum(1 for c in nm0 if _num(cands[c].get("valid_metric")) is not None)
    items: list[dict[str, Any]] = [
        {
            "id": "evaluated_candidates",
            "caption": "已评测候选",
            "value": ev_n,
            "unit": "个候选",
            "progress": True,
            "compare": f"探索共 {len(nm0)} · 前沿 {len(m['fu'])}",
            "pin": True,
            **tot,
        },
        {
            "id": "champion_metric",
            "caption": f"最优 {p_m}",
            "metric": p_m,
            "value": ch_v,
            "best": True,
            "compare": cmp_t,
            "pin": True,
        },
        {
            "id": "gain_vs_m000",
            "caption": "较基线 M000 增益",
            "value": g_str,
            "compare": f"M000 = {m0_v:.4g}" if m0_v is not None else "M000 待标定",
            "pin": True,
        },
        {
            "id": "paradigm_coverage",
            "caption": "已核验机制",
            "value": f"{len(st.get('branches', {}))} 条",
            "compare": f"待验假设 {oq} · 发现 {len(_seq(st.get('knowledge')))}",
            "pin": True,
        },
    ]
    if m["phase"] != "done":

        def cnt(k: str) -> int:
            v = st.get(k)
            ok = isinstance(v, (Mapping, Sequence, set, frozenset)) and not isinstance(v, (str, bytes))
            return len(v) if ok else 0

        items.extend(
            [
                {"id": "live_exploring", "caption": "探索编码中", "value": cnt("exploring"), "unit": "路"},
                {"id": "verifying", "caption": "机制核验中", "value": cnt("verifying"), "unit": "路"},
                {"id": "live_training", "caption": "后台训练中", "value": cnt("training"), "unit": "路"},
                {
                    "id": "live_evaluating",
                    "caption": "排队与评测中",
                    "value": cnt("eval_queue") + cnt("evaluating"),
                    "unit": "路",
                },
                {
                    "id": "live_reviews",
                    "caption": "独立审视",
                    "value": cnt("reviews"),
                    "unit": "轮",
                    "compare": _PHASE_ZH.get(m["phase"], m["phase"]),
                },
            ]
        )
    return _panel("quest-stats", "stats", "Quest 研究总览与实时管线", {"items": items}, order=10)


def _node_facts(cid: str, c: Mapping[str, Any], par: str | None, m: Mapping[str, Any]) -> dict[str, Any]:
    st, m0, val, p_d, m0_v = _txt(c, "status", "pending"), m["m0"], _num(c.get("valid_metric")), m["p_d"], m["m0_v"]
    pv = _num(m["cands"][par].get("valid_metric")) if par and par in m["cands"] else None
    bp = pv is not None and val is not None and _ori(val, p_d) > _ori(pv, p_d) + 1e-12
    oc = (
        "rejected"
        if st in ("disproved", "early_stopped")
        else None
        if val is None
        else "accepted"
        if (cid in ("M000", m["b_id"]) or cid in m["fu"] or st == "verified" or bp)
        else ("rejected" if m0_v is not None and _ori(val, p_d) <= _ori(m0_v, p_d) + 1e-12 else None)
    )
    mets = [metric_entry(m["p_m"], val, p_d, baseline=m0_v, target=m["target"])] if val is not None else []
    if (cv := _num(c.get("confirm_metric"))) is not None:
        mets.append(
            metric_entry(
                f"confirm_{m['p_m']}",
                cv,
                p_d,
                label=f"复测 {m['p_m']}",
                baseline=_num(m0.get("confirm_metric")) if m0 else None,
            )
        )
    for fld, mid in (("complexity", m["c_m"]), ("latency", m["l_m"])):
        if mid and (fv := _num(c.get(fld))) is not None:
            b_obs = _num(m0.get(fld)) if m0 else None
            mets.append({"id": mid, "value": fv, **({"baseline": b_obs} if b_obs is not None else {})})
    return {**({"outcome": oc} if oc else {}), **({"metrics": mets} if mets else {})}


def _lineage_panel(m: Mapping[str, Any]) -> tuple[dict[str, Any], set[str]]:
    cands, order, p_d, b_id, st, ph, m0, m0_v = (
        m["cands"],
        m["order"],
        m["p_d"],
        m["b_id"],
        m["state"],
        m["phase"],
        m["m0"],
        m["m0_v"],
    )
    idx_m = {c: i for i, c in enumerate(order)}
    kept, sampled = _thin(order, 1800, {idx_m[c] for c in ({"M000", b_id} | set(list(m["fu"])[:300])) if c in idx_m})
    vis, vals = set(kept), [v for c in kept if (v := _num(cands[c].get("valid_metric"))) is not None]
    v_lo, v_sp = (min(vals), max(vals) - min(vals)) if vals else (0.0, 0.0)
    nodes, act_l, depths = [], set(), {}
    for pos, cid in enumerate(kept):
        c, (prd, _, _, p_bdg, _) = cands[cid], _pmeta(cands[cid], cid)
        act_l.add(prd)
        cur, seen, par = _txt(c, "parent"), {cid}, None
        while cid != "M000" and cur and cur not in seen:
            if cur in vis:
                par = cur
                break
            seen.add(cur)
            cur = _txt(cands[cur], "parent") if cur in cands else ""
        depths[cid] = gen = (
            0
            if cid == "M000"
            else (max(1, int(rg)) if (rg := _num(c.get("gen"))) is not None else depths.get(par or "", 0) + 1)
        )
        n_st, st_z = _STATUS_INFO.get(_txt(c, "status", "pending"), ("running", "进行中"))
        qual = None
        if (val := _num(c.get("valid_metric"))) is not None:
            nm = ((v_lo + v_sp - val) / v_sp if p_d == "min" else (val - v_lo) / v_sp) if v_sp > 1e-12 else 0.5
            qual = 1.0 if cid == b_id else (round(min(0.95, max(0.05, nm * 0.95)), 4) if v_sp > 1e-12 else 0.5)
        bdg = [
            p_bdg,
            st_z,
            *(["空白开题"] if c.get("start_mode") == "blank" else []),
            *(["转向"] if c.get("pivoted") else []),
        ]
        insp = [
            s for s in dict.fromkeys(str(x).strip() for x in _seq(c.get("sources"))) if s in vis and s not in (cid, par)
        ]
        nodes.append(
            {
                "id": cid,
                "label": cid,
                "lane": prd,
                "gen": gen,
                "parent": par,
                "order": pos,
                "state": n_st,
                "quality": qual,
                "name": _clip(c.get("title") or c.get("hypothesis") or ("M000 原始基线" if cid == "M000" else cid), 48),
                "summary": _clip(c.get("error") or c.get("summary") or c.get("hypothesis") or "", 96),
                "badges": bdg,
                "insp": insp,
                "ref": {"meta": {"cand": cid}},
                **_node_facts(cid, c, par, m),
            }
        )
    b_st = (
        "done"
        if (ph != "bootstrap" or m0_v is not None)
        else ("failed" if m0 and _txt(m0, "status") == "failed" else "running")
    )
    ms = [
        {
            "id": "stage0_bootstrap",
            "label": "Stage-0 接入与等效核验",
            "state": b_st,
            "detail": f"M000 = {m0_v:.4g}" if m0_v is not None else "基线标定中",
            "ref": {"meta": {"cand": "M000"}},
        }
    ]
    rc = (
        len(rv)
        if isinstance(rv := st.get("reviews"), (Mapping, Sequence, set)) and not isinstance(rv, (str, bytes))
        else 0
    )
    if rc > 0 or st.get("critic_active"):
        ms.append(
            {
                "id": "independent_critic",
                "label": "Critic 全局审视",
                "detail": f"{rc} 轮审视",
                "state": "running" if st.get("critic_active") else "done",
                "ref": {"meta": {"role": "critic"}},
            }
        )
    cc_n = sum(1 for x in cands.values() if _num(x.get("confirm_metric")) is not None)
    if ph in ("confirm", "report", "done") or cc_n > 0:
        ms.append(
            {
                "id": "freeze_confirm",
                "label": "独立冻结复测",
                "detail": f"复测 {cc_n} 个候选",
                "state": "done" if ph in ("report", "done") else "running",
                "ref": {"meta": {"phase": "confirm"}},
            }
        )
    lanes = [
        {"id": "baseline", "label": _PARADIGMS["baseline"][0], "role": "baseline"},
        *[{"id": p, "label": _PARADIGMS[p][0], "role": _PARADIGMS[p][3]} for p in _ACTIVE_P if p in act_l],
    ]
    data = {
        "nodes": nodes,
        "lanes": lanes,
        "cluster_lanes": True,
        "all_lanes_label": "全部范式",
        "milestones": ms,
        "sampled": sampled,
        **({"best": b_id} if b_id in vis else {}),
    }
    return _panel("quest-lineage", "lineage", "多范式演化谱系与跨路机理借鉴", data), vis


def _prog_data(
    entries: Sequence[tuple[int, str, float | None, str, float | None]],
    y_conf: dict[str, Any],
    s_name: str,
    att_lbl: str,
    refs: list[dict[str, Any]],
    extra: Sequence[Any] = (),
) -> dict[str, Any] | None:
    b_raw, step_i, prev_b = [], set(), None
    for seq, _c, _sc, b_id, b_sc in entries:
        if b_sc is not None:
            if prev_b is None or not math.isclose(b_sc, prev_b, rel_tol=1e-12, abs_tol=1e-12):
                step_i.add(len(b_raw))
                prev_b = b_sc
            b_raw.append([seq, round(b_sc, 6), b_id or None])
    if not b_raw:
        return None
    b_pts, s1 = _thin(b_raw, 600, step_i)
    a_pts, s2 = _thin([[seq, round(sc, 6) if sc is not None else None, c or None] for seq, c, sc, _, _ in entries], 750)
    lead = {
        "id": "best",
        "name": s_name,
        "role": "primary",
        "draw": "step",
        "points": b_pts,
        **({"metric": y_conf["metric"]} if "metric" in y_conf else {}),
    }
    return {
        "x": {"label": "评测完成序号", "kind": "index"},
        "y": y_conf,
        "series": [lead, *extra],
        "attempts": a_pts,
        "attempts_label": att_lbl,
        **({"refs": refs} if refs else {}),
        **({"sampled": True} if (s1 or s2) else {}),
    }


def _progress_panel(m: Mapping[str, Any]) -> dict[str, Any] | None:
    cands, order, p_m, p_d, m0_v = m["cands"], m["order"], m["p_m"], m["p_d"], m["m0_v"]
    ent, rb, rid = [], None, ""
    for i, it in enumerate(_seq(m["state"].get("history"))):
        if isinstance(it, Mapping):
            seq, cid, sc, b_sc = (
                (int(sf) if (sf := _num(it.get("seq"))) is not None else i),
                _txt(it, "candidate"),
                _num(it.get("score")),
                _num(it.get("best_score")),
            )
            if sc is not None and (rb is None or _ori(sc, p_d) > _ori(rb, p_d) + 1e-12):
                rb, rid = sc, cid
            ent.append((seq, cid, sc, _txt(it, "best_id") or rid or cid, b_sc if b_sc is not None else rb))
    if m0_v is not None and not any(e[1] == "M000" for e in ent):
        ent.insert(
            0, ((min(e[0] for e in ent) - 1) if ent and min(e[0] for e in ent) <= 0 else 0, "M000", m0_v, "M000", m0_v)
        )
    for i, cid in enumerate(order if not ent else ()):
        if (sc := _num(cands[cid].get("valid_metric"))) is not None:
            if rb is None or _ori(sc, p_d) > _ori(rb, p_d) + 1e-12:
                rb, rid = sc, cid
            ent.append((i, cid, sc, rid, rb))
    refs = [
        *([{"value": round(m0_v, 6), "label": "基线 M000", "role": "baseline"}] if m0_v is not None else []),
        *([{"value": round(t, 6), "label": "目标阈值", "role": "good"}] if (t := m["target"]) is not None else []),
    ]
    if (
        md := _prog_data(ent, {"label": p_m, "direction": p_d, "metric": p_m}, "Valid 历史最优", "各候选实测", refs)
    ) is None:
        return None
    views = [{"label": f"主指标演进 ({p_m})", "type": "progress", "data": md}]
    h_db = any(c != "M000" and _num(cands[c].get("gain_db")) is not None for c in order)
    if h_db or any(c != "M000" and _num(cands[c].get("gain_pct")) is not None for c in order):
        gk, gu, ge, cb, cb_id, nm0 = (*(("gain_db", "dB") if h_db else ("gain_pct", "%")), [], None, "", False)
        for seq, cid, *_ in ent:
            if (gv := (0.0 if cid == "M000" else (_num(cands[cid].get(gk)) if cid in cands else None))) is not None:
                nm0 = nm0 or cid != "M000"
                if cb is None or gv > cb + 1e-12:
                    cb, cb_id = gv, cid
                ge.append((seq, cid, gv, cb_id, cb))
        gy, gr = (
            {"label": f"较基线 M000 相对增益 ({gu})", "direction": "max"},
            [{"value": 0.0, "label": "基线 M000", "role": "baseline"}],
        )
        if nm0 and (gd := _prog_data(ge, gy, f"历史最大增益 ({gu})", f"各候选增益 ({gu})", gr)):
            views.append({"label": "相对 M000 增益轨迹", "type": "progress", "data": gd})
    return _panel("quest-progress", "progress", f"搜索收敛与增益轨迹 ({p_m})", md, order=20, views=views)


def _pareto_panel(m: Mapping[str, Any]) -> dict[str, Any] | None:
    cands, order, p_m, p_d, m0_v, views = m["cands"], m["order"], m["p_m"], m["p_d"], m["m0_v"], []
    for fld, ax_m, ax_l, st_f, v_lbl in (
        ("complexity", m["c_m"], f"模型复杂度 ({m['c_m']})", m["fc"], f"{p_m} × 复杂度 ({m['c_m']})"),
        ("latency", m["l_m"], f"推理耗时 ({m['l_m']})", m["fl"], f"{p_m} × 推理耗时 ({m['l_m']})"),
    ):
        if not (
            raw := [
                (c, x, y)
                for c in order
                if (x := _num(cands[c].get(fld))) is not None and (y := _num(cands[c].get("valid_metric"))) is not None
            ]
        ):
            continue
        ori = [(c, x, _ori(y, p_d)) for c, x, y in raw]
        front = (st_f & {c for c, _, _ in raw}) or {
            ci
            for ci, xi, yi in ori
            if not any(
                cj != ci and xj <= xi + 1e-12 and yj >= yi - 1e-12 and (xj < xi - 1e-12 or yj > yi + 1e-12)
                for cj, xj, yj in ori
            )
        }
        kept, smp = _thin(raw, 1900, {i for i, (c, _, _) in enumerate(raw) if c in front or c in ("M000", m["b_id"])})
        pts = [
            {
                "id": c,
                "node": c,
                "label": c,
                "x": round(x, 6),
                "y": round(y, 6),
                "group": _pmeta(cands[c], c)[2],
                "front": c in front,
            }
            for c, x, y in kept
        ]
        m0_x = _num(m["m0"].get(fld)) if m["m0"] else None
        base = (
            {"baseline": {"x": round(m0_x, 6), "y": round(m0_v, 6), "label": "基线 M000"}}
            if (m0_x is not None and m0_v is not None)
            else {}
        )
        refs = (
            {"refs": [{"y": round(m0_v, 6), "label": "基线 M000", "role": "baseline"}]}
            if (not base and m0_v is not None)
            else {}
        )
        views.append(
            {
                "label": v_lbl,
                "type": "scatter",
                "data": {
                    "x": {"label": ax_l, "direction": "min", "metric": ax_m},
                    "y": {"label": p_m, "direction": p_d, "metric": p_m},
                    "points": pts,
                    **base,
                    **refs,
                    **({"sampled": True} if smp else {}),
                },
            }
        )
    if not views:
        return None
    lead = views[0]["data"]
    if len(fp := sorted((pt for pt in lead["points"] if pt.get("front")), key=lambda pt: float(pt["x"]))) >= 3:
        bv, lv = [float(p["x"]) for p in fp], [float(p["y"]) for p in fp]
        kn = _knee_idx(list(zip(bv, lv, strict=True)))
        views.append(
            {
                "label": "前沿权衡与几何拐点",
                "type": "tradeoff",
                "data": {
                    "x": {"labels": [str(p["id"]) for p in fp]},
                    "bars": {"label": str(lead["x"]["label"]), "values": bv},
                    "line": {"label": p_m, "values": lv},
                    "nodes": [str(p["id"]) for p in fp],
                    "knee_label": "几何拐点",
                    "select": kn if kn is not None else len(fp) // 2,
                    **({"knee": kn} if kn is not None else {}),
                },
            }
        )
    return _panel("quest-pareto", "scatter", f"观测性帕累托前沿 ({p_m} × 代价权衡)", lead, order=30, views=views)


def _attr_bars_data(m: Mapping[str, Any]) -> dict[str, Any] | None:
    cands, order, p_m, p_d, m0_v = m["cands"], m["order"], m["p_m"], m["p_d"], m["m0_v"]
    if not (
        sc := sorted(
            [(c, v) for c in order if (v := _num(cands[c].get("valid_metric"))) is not None],
            key=lambda it: -_ori(it[1], p_d),
        )
    ):
        return None
    top = (
        [*sc[:11], ("M000", m0_v)]
        if (m0_v is not None and "M000" in cands and all(c != "M000" for c, _ in sc[:12]))
        else sc[:12]
    )
    pool = [v for _, v in top] + ([m0_v] if m0_v is not None else [])
    sh, gp = any(v < 0.0 for v in pool), [_ori(v, p_d) for v in pool]
    g_min, pad = min(gp), (max(0.15 * (max(gp) - min(gp)), 0.5) if max(gp) > min(gp) else 1.0)
    rows: list[dict[str, Any]] = []
    for cid, val in top:
        c, (_, _, p_sh, _, p_rl) = cands[cid], _pmeta(cands[cid], cid)
        row: dict[str, Any] = {
            "label": f"{cid} · {p_sh} ({val:.4g})",
            "display": f"{val:.4g}",
            "node": cid,
            "value": round(max(0.0, (_ori(val, p_d) - g_min + pad) if sh else max(0.0, val)), 6),
            "role": "primary" if cid == m["b_id"] else p_rl,
        }
        if (gt := _gain_text(c, cid, m0_v, p_d)) and cid != "M000":
            imp = (_ori(val, p_d) > _ori(m0_v, p_d) + 1e-12) if m0_v is not None else gt.startswith("+")
            reg = (_ori(m0_v, p_d) > _ori(val, p_d) + 1e-12) if m0_v is not None else gt.startswith("-")
            row["delta"] = {"text": gt, "role": "good" if imp else ("bad" if reg else "dim")}
        rows.append(row)
    bd = (
        {
            "baseline": round(max(0.0, (_ori(m0_v, p_d) - g_min + pad) if sh else max(0.0, m0_v)), 6),
            "baseline_label": f"基线 M000 ({m0_v:.4g})",
        }
        if m0_v is not None
        else {}
    )
    return {
        "direction": "max" if sh else p_d,
        "sort": True,
        "rows": rows,
        "x": {"label": f"{p_m} 非负优度映射（标签示实测值）" if sh else p_m},
        **bd,
    }


def _attribution_panels(m: Mapping[str, Any]) -> list[dict[str, Any]]:
    cands, order, p_m, p_d, out = m["cands"], m["order"], m["p_m"], m["p_d"], []
    if len(order) > 1 and (bd := _attr_bars_data(m)) is not None:
        views: list[dict[str, Any]] = [{"label": "各范式与头部候选对比", "type": "bars", "data": bd}]
        grps = [
            {
                "label": _PARADIGMS[p][1],
                "values": [len(pc), max(max(1, int(_num(c.get("gen")) or 1)) for c in pc)],
                "caption": {
                    "text": f"已评 {sum(1 for c in pc if _num(c.get('valid_metric')) is not None)}",
                    "role": _PARADIGMS[p][3],
                },
            }
            for p in _ACTIVE_P
            if (pc := [cands[c] for c in order if c != "M000" and _pmeta(cands[c], c)[0] == p])
        ]
        if grps:
            gs = [{"label": "候选总数", "role": "primary"}, {"label": "最深代数", "role": "indigo"}]
            views.append(
                {
                    "label": "范式探索广度与演化深度",
                    "type": "grouped",
                    "data": {"y": {"label": "候选数 / 演化代数", "direction": "max"}, "series": gs, "groups": grps},
                }
            )
        if (
            len(
                ev_nm := [
                    (c, v) for c in order if c != "M000" and (v := _num(cands[c].get("valid_metric"))) is not None
                ]
            )
            >= 2
        ):
            sr = []
            for cid, cv in ev_nm[-60:]:
                pv = _num(cands[par].get("valid_metric")) if (par := _txt(cands[cid], "parent")) in cands else None
                kd = (
                    "root"
                    if pv is None
                    else (
                        "plain"
                        if math.isclose(cv, pv, rel_tol=1e-12, abs_tol=1e-12)
                        else ("good" if _ori(cv, p_d) > _ori(pv, p_d) else "bad")
                    )
                )
                sr.append(
                    {
                        "x": cid,
                        "from": round(pv, 6) if pv is not None else None,
                        "to": round(cv, 6),
                        "kind": kd,
                        "node": cid,
                        **({"role": _pmeta(cands[cid], cid)[4]} if pv is None else {}),
                    }
                )
            views.append(
                {
                    "label": "逐代父子增益跃迁",
                    "type": "stems",
                    "data": {
                        "x": {"label": "演化候选"},
                        "y": {"label": p_m, "direction": p_d, "metric": p_m},
                        "rows": sr,
                    },
                }
            )
        slp = [
            {
                "label": f"{c} ({_pmeta(cands[c], c)[3]})",
                "node": c,
                "from": [0.0, round(vv, 6)],
                "to": [1.0, round(cv, 6)],
                "role": "primary" if c == m["b_id"] else _pmeta(cands[c], c)[4],
            }
            for c in order
            if (vv := _num(cands[c].get("valid_metric"))) is not None
            and (cv := _num(cands[c].get("confirm_metric"))) is not None
        ]
        if len(slp) >= 2:
            sx = {"label": "评测阶段迁移 (0 = Valid 选优 → 1 = 独立冻结复测)", "range": [-0.18, 1.18]}
            views.append(
                {
                    "label": "Valid → 独立复测泛化一致性",
                    "type": "slope",
                    "data": {
                        "diagonal": False,
                        "from_label": "Valid 评测集",
                        "to_label": "独立冻结复测",
                        "x": sx,
                        "y": {"label": p_m, "direction": p_d},
                        "rows": slp[:24],
                    },
                }
            )
        out.append(_panel("quest-attribution", "bars", "多范式机理归因、跃迁与复测一致性", bd, order=40, views=views))
    if (
        sum(1 for c in order if _num(cands[c].get("complexity")) is not None) < 2
        and sum(1 for c in order if _num(cands[c].get("latency")) is not None) < 2
    ):
        dg = [
            {"label": _PARADIGMS[p][1], "values": vs}
            for p in ("baseline", *_ACTIVE_P)
            if len(
                vs := [
                    round(v, 6)
                    for c in order
                    if _pmeta(cands[c], c)[0] == p and (v := _num(cands[c].get("valid_metric"))) is not None
                ]
            )
            >= 3
        ]
        if len(dg) >= 2:
            out.append(
                _panel(
                    "quest-distribution",
                    "distribution",
                    f"各求解范式主指标箱线分布 ({p_m})",
                    {"mode": "box", "y": {"label": p_m, "direction": p_d, "metric": p_m}, "groups": dg},
                    order=45,
                )
            )
    return out


def _candidates_table(m: Mapping[str, Any], vis: set[str]) -> dict[str, Any] | None:
    cands, order, p_d, m0_v = m["cands"], m["order"], m["p_d"], m["m0_v"]
    if not order:
        return None
    opts = [
        (any(_num(cands[c].get("confirm_metric")) is not None for c in order), "独立复测", "confirm_metric"),
        (any(_num(cands[c].get("complexity")) is not None for c in order), f"复杂度 ({m['c_m']})", "complexity"),
        (any(_num(cands[c].get("latency")) is not None for c in order), f"推理耗时 ({m['l_m']})", "latency"),
    ]
    cols = [
        "候选",
        "求解范式",
        "起点与跨路借鉴",
        "状态",
        "Valid 主指标",
        "较 M000 增益",
        *[lbl for on, lbl, _ in opts if on],
        "帕累托前沿",
        "核心假设与实验结论",
    ]
    pairs = sorted(
        enumerate(order),
        key=lambda it: (
            (0, -_ori(v, p_d), it[0])
            if (v := _num(cands[it[1]].get("valid_metric"))) is not None
            else (
                1 if _STATUS_INFO.get(_txt(cands[it[1]], "status"), ("running", ""))[0] == "running" else 2,
                0.0,
                it[0],
            )
        ),
    )[:1900]
    s_cids, rows = [c for _, c in pairs], []
    for cid in s_cids:
        c, src = cands[cid], [str(x).strip() for x in _seq(cands[cid].get("sources")) if str(x).strip()]
        par, sm = _txt(c, "parent"), _START_ZH.get(_txt(c, "start_mode"), "参考起点")
        orig = "原始基线接入" if cid == "M000" else f"{sm}{f' ← {par}' if par else ''}"
        if cid != "M000" and src:
            orig += f" (借 {','.join(src[:2])})"
        st_z = _STATUS_INFO.get(_txt(c, "status", "pending"), ("running", "进行中"))[1] + (
            " · 转向" if c.get("pivoted") else ""
        )
        vv, ic, il = _num(c.get("valid_metric")), cid in m["fc"], cid in m["fl"]
        ft = (
            "复杂度+时延前沿"
            if (ic and il)
            else "复杂度前沿"
            if ic
            else "时延前沿"
            if il
            else ("最优主指标" if cid == m["b_id"] else "—")
        )
        ext = [round(fv, 6) if (fv := _num(c.get(k))) is not None else None for on, _, k in opts if on]
        note = _clip(c.get("summary") or c.get("error") or c.get("hypothesis") or c.get("title") or "—", 72)
        rows.append(
            [
                f"★ {cid}" if cid == m["b_id"] else cid,
                _pmeta(c, cid)[2],
                _clip(orig, 36),
                st_z,
                round(vv, 6) if vv is not None else None,
                _gain_text(c, cid, m0_v, p_d),
                *ext,
                ft,
                note,
            ]
        )
    td = {
        "columns": cols,
        "rows": rows,
        "row_nodes": [c if c in vis else None for c in s_cids],
        "highlight": 4,
        "direction_col": 4,
        "direction": p_d,
        "delta": 5,
    }
    return _panel("quest-candidates", "table", "Quest 候选演进与多维评测总表", td, order=60)


def _hypotheses_table(st: Mapping[str, Any], vis: set[str]) -> dict[str, Any] | None:
    qm = _map(st.get("questions"))
    q_ids = list(
        dict.fromkeys([*(str(x) for x in _seq(st.get("question_order")) if str(x) in qm), *(str(k) for k in qm)])
    )
    rows, r_nodes = [], []
    for qid in q_ids[:950]:
        if isinstance(q := qm.get(qid), Mapping):
            pr, qc = _txt(q, "paradigm").lower(), [str(x).strip() for x in _seq(q.get("candidates")) if str(x).strip()]
            stmt = " — ".join(p for p in (_txt(q, "premise"), _txt(q, "question")) if p) or "—"
            qs = _Q_ZH.get(_txt(q, "status", "open").lower(), _txt(q, "status", "待验证"))
            rows.append(
                [
                    _txt(q, "id", qid),
                    f"前提挑战 · {_PARADIGMS[pr][1] if pr in _PARADIGMS else (pr or '跨范式')}",
                    _clip(stmt, 76),
                    qs,
                    ", ".join(qc[:4]) or "—",
                    _clip(q.get("evidence") or "等待实验证据回填", 76),
                ]
            )
            r_nodes.append(next((c for c in qc if c in vis), None))
    q_cnt = len(rows)
    for idx, k in enumerate([x for x in _seq(st.get("knowledge")) if isinstance(x, Mapping)][:950]):
        pr, fc = _txt(k, "paradigm").lower(), _txt(k, "from_cand")
        law = " → ".join(p for p in (_txt(k, "phenomenon"), _txt(k, "finding")) if p) or "—"
        cp, np = (
            (f"条件: {k['condition']}" if k.get("condition") else ""),
            (f"待验: {k['verify_next']}" if k.get("verify_next") else ""),
        )
        ks = _Q_ZH.get(_txt(k, "status", "verified").lower(), _txt(k, "status", "已证实"))
        rows.append(
            [
                _txt(k, "id", f"K{idx + 1:03d}"),
                f"迁移规律 · {_PARADIGMS[pr][1] if pr in _PARADIGMS else (pr or '通用机理')}",
                _clip(law, 76),
                ks,
                fc or "—",
                _clip(" · ".join(p for p in (cp, np) if p) or "已沉淀至跨方向知识库", 76),
            ]
        )
        r_nodes.append(fc if fc in vis else None)
    if not rows:
        return None
    secs = (
        {"sections": [{"at": 0, "label": "共同前提挑战与科学问题"}, {"at": q_cnt, "label": "跨方向可迁移实验规律"}]}
        if 0 < q_cnt < len(rows)
        else {}
    )
    cols = ["编号", "类型/范式", "挑战的共同前提或可迁移规律", "状态", "关联候选", "实证结论与下一步验证"]
    return _panel(
        "quest-hypotheses",
        "table",
        "共同前提挑战与跨路可迁移发现台账",
        {"columns": cols, "rows": rows, "row_nodes": r_nodes, **secs},
        order=70,
    )


def _training_table(m: Mapping[str, Any], vis: set[str]) -> dict[str, Any] | None:
    am, ro, cands, rows, r_nodes = (
        _map(m["state"].get("attempts")),
        _seq(m["state"].get("attempt_order")),
        m["cands"],
        [],
        [],
    )
    for raw_aid in list(ro)[:1900]:
        if isinstance(att := am.get(aid := str(raw_aid).strip()), Mapping):
            cid, sv, lr = _txt(att, "cand"), att.get("startup_verified"), att.get("last_reading")
            rd = (
                _clip(
                    ", ".join(f"{k}={v:.4g}" if _num(v) is not None else f"{k}={v}" for k, v in list(lr.items())[:4]),
                    56,
                )
                if isinstance(lr, Mapping)
                else (_clip(lr, 56) if lr is not None else "—")
            )
            dec = " · ".join(p for p in (_txt(att, "decision"), _txt(att, "reason")) if p) or "—"
            wl = _seq(att.get("weights")) or (_seq(cands[cid].get("weights")) if cid in cands else ())
            w0, sha = (_map(wl[0]) if wl else {}), (_txt(_map(wl[0]), "sha256")[:12] if wl else "")
            extra_w = f" 等 {len(wl)} 项" if len(wl) > 1 else ""
            wt = _clip(f"{w0.get('path') or 'weights'}{f' ({sha}…)' if sha else ''}{extra_w}", 64) if wl else "—"
            rows.append(
                [
                    aid,
                    cid or "—",
                    "已核实" if sv is True else ("未通过" if sv is False else "待核实"),
                    _txt(att, "status", "running"),
                    rd or "—",
                    _clip(dec, 64),
                    wt,
                ]
            )
            r_nodes.append(cid if cid in vis else None)
    cols = ["尝试号", "候选", "启动核实", "状态", "最新进度读数", "复查处置与依据", "权重产物与 SHA256"]
    return (
        _panel(
            "quest-training",
            "table",
            "后台训练监控与外部权重 SHA256 溯源账本",
            {"columns": cols, "rows": rows, "row_nodes": r_nodes},
            order=80,
        )
        if rows
        else None
    )


def build_node_panels(ctx: ContextProtocol, cid: str) -> list[dict[str, Any]]:
    """Build node-scoped academic provenance, cross-paradigm borrowing, and SHA256 ledger notebook."""
    m, cid_s = _run_meta(ctx), str(cid).strip()
    if (cand := m["cands"].get(cid_s)) is None:
        return []
    sm_k = _txt(cand, "start_mode", "baseline" if cid_s == "M000" else "reference")
    sm_z = "Stage-0 原始基线" if cid_s == "M000" else _START_ZH.get(sm_k, f"参考起点 ({sm_k})")
    st_z = _STATUS_INFO.get(_txt(cand, "status", "pending"), ("running", "进行中"))[1]
    cm, ct = getattr(ctx, "commits", None), _txt(cand, "code_task")
    ci = cm.get(ct) if (ct and cm is not None and callable(getattr(cm, "get", None))) else None
    sha = (
        f"（Git `{str(ci['base_commit'])[:10]}` → `{str(ci['head_commit'])[:10]}`）"
        if isinstance(ci, Mapping) and ci.get("base_commit") and ci.get("head_commit")
        else ""
    )
    srcs = ", ".join(f"`{s}`" for s in (str(x).strip() for x in _seq(cand.get("sources"))) if s) or "无跨路机理借用"
    gen_n = int(_num(cand.get("gen")) or 0)
    par_disp = _txt(cand, "parent", "无（空白起点 / Stage-0）")
    lines = [
        f"#### {cid_s} · {cand.get('title') or ('原始基线等效接入' if cid_s == 'M000' else '候选机制实验')}",
        f"- **求解范式**：{_pmeta(cand, cid_s)[1]} ｜ **开题起点**：{sm_z} ｜ **状态**：{st_z}（第 `{gen_n}` 代）",
        f"- **代码父代血统**：`{par_disp}`{sha} ｜ **跨方向机理借鉴 (`sources`)**：{srcs}",
    ]
    if (aq_id := _txt(cand, "assigned_question_id")) or _txt(cand, "assigned_question"):
        qo = f"（判定：`{cand['question_outcome']}`）" if cand.get("question_outcome") else ""
        lines.append(f"- **指派科学问题**：{f'`{aq_id}` ' if aq_id else ''}{_txt(cand, 'assigned_question')}{qo}")
    if cand.get("pivoted"):
        lines.append(
            f"- **科学转向记录 (`pivoted`)**：已转向 — {cand.get('pivot_reason') or '原假设受阻，依据实证转向新机理'}"
        )
    lines.extend(
        f"- **{lbl}**：{cand[k]}"
        for k, lbl in (("hypothesis", "核心科学假设"), ("summary", "实验结论与机理归因"))
        if cand.get(k)
    )
    if cand.get("error"):
        lines.append(f"- **失败/早停诊断**：`{_clip(cand['error'], 220)}`")
    if ws := [w for w in _seq(cand.get("weights")) if isinstance(w, Mapping)]:
        lines.extend(
            [
                "",
                "#### 外部权重产物与 SHA256 校验台账",
                "| 权重路径 (`path`) | 字节大小 (`bytes`) | SHA256 校验摘要 |",
                "|---|---:|---|",
            ]
        )
        for w in ws[:32]:
            pc, sv = _txt(w, "path", "—").replace("|", "\\|"), _txt(w, "sha256")
            bc = f"{int(bv):,}" if (bv := _num(w.get("bytes"))) is not None else "—"
            lines.append(f"| `{pc}` | {bc} | {f'`{sv}`' if sv else '—'} |")
    if rep := _txt(cand, "repro_cmd"):
        lines.extend(["", "#### 独立复现命令", f"```bash\n{rep}\n```"])
    return [_panel(f"quest-node-{cid_s}", "markdown", "研究溯源、跨方向借鉴与产物校验", {"text": "\n".join(lines)})]


def build_panels(ctx: ContextProtocol) -> list[dict[str, Any]]:
    """Build the complete validated run-level panel suite for Quest."""
    m = _run_meta(ctx)
    lin, vis = _lineage_panel(m)
    opt = (
        _progress_panel(m),
        _pareto_panel(m),
        *_attribution_panels(m),
        _candidates_table(m, vis),
        _hypotheses_table(m["state"], vis),
        _training_table(m, vis),
    )
    return [_stats_panel(m), lin, *(p for p in opt if p is not None)]


def publish_all(ctx: ContextProtocol) -> list[dict[str, Any]]:
    """Build and publish run-level and per-node Quest visualization panels."""
    panels = build_panels(ctx)
    if callable(pub := getattr(ctx, "publish", None)):
        pub(panels)
    if callable(pub_node := getattr(ctx, "publish_node", None)):
        for raw_cid in _seq(_map(getattr(ctx, "state", None)).get("cand_order")):
            if cid := str(raw_cid).strip():
                pub_node(cid, build_node_panels(ctx, cid))
    return panels


__all__ = ["build_node_panels", "build_panels", "publish_all"]
