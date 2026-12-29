"""Academic visualization, 3-split (Train/Valid/Test) trajectory, and attribution panels for XAI."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from grove.api import ContextProtocol, metric_entry

from . import islands, scoring
from . import state as st

DIRECTION_PALETTE: Final[tuple[str, ...]] = (
    "blue",
    "violet",
    "teal",
    "coral",
    "amber",
    "indigo",
    "lilac",
)

_MODE_SHORT: Final[dict[str, str]] = {
    "baseline": "基线",
    "genesis": "开宗",
    "paradigm_leap": "跳框",
    "synthesis": "融合",
    "deepen": "深化",
}

_MODE_ORDER: Final[tuple[str, ...]] = ("genesis", "paradigm_leap", "synthesis", "deepen")
_MODE_ROLES: Final[dict[str, str]] = {
    "genesis": "blue",
    "paradigm_leap": "violet",
    "synthesis": "teal",
    "deepen": "amber",
}

_EPIST_SHORT: Final[dict[str, str]] = {
    "first_principles": "第一性原理",
    "open_literature": "文献/症状检索",
}

_OP_KEYWORDS: Final[dict[str, tuple[str, ...]]] = {
    "spectral_basis": ("fft", "dft", "dct", "slepian", "dpss", "chebyshev", "fourier", "频谱", "正交基"),
    "subspace_svd": ("svd", "klt", "cholesky", "eig", "qr", "pinv", "lstsq", "子空间", "分解"),
    "cov_shrinkage": ("cov", "shrink", "oas", "lmmse", "mmse", "irc", "ledoit", "协方差", "收缩"),
    "bayesian_mixture": ("gmm", "bayes", "mixture", "wiener", "posterior", "prior", "贝叶斯", "多假设"),
    "iterative_loop": ("iter", "ep", "oamp", "amp", "jcedd", "loop", "cavity", "feedback", "迭代", "闭环"),
    "robust_stat": ("irls", "huber", "student", "cauchy", "median", "tukey", "robust", "鲁棒", "重加权"),
    "analytic_nonlinear": ("bussgang", "constellation", "tanh", "poly", "volterra", "nonlinear", "非线性"),
}

_AUX_SKIP_KEYS: Final[frozenset[str]] = frozenset(
    {
        "raw_metric",
        "nmse_db",
        "gain_db_vs_m000",
        "gen_gap_db",
        "train_metric",
        "valid_metric",
        "test_metric",
        "n_white_params",
        "n_neural_params",
        "ast_nodes",
        "ast_novelty",
        "eval_seq",
        "seq",
    }
)

_MAX_DOC_CHARS: Final[int] = 24000
_NUM_SORT_RE: Final[re.Pattern[str]] = re.compile(r"[-+]?\d+(?:\.\d+)?")


# ---------------------------------------------------------------------------
# Pure Formatting, Color Roles, and 3-Split (Train / Valid / Test) Helpers
# ---------------------------------------------------------------------------


def _fmt_num(val: Any, digits: int = 4) -> str:
    if not scoring.is_num(val):
        return "—"
    return f"{float(val):.{digits}g}"


def _fmt_db(val: Any) -> str:
    if not scoring.is_num(val):
        return "—"
    return f"{float(val):.2f} dB"


def _fmt_signed(val: Any, *, is_db: bool) -> str:
    if not scoring.is_num(val):
        return "—"
    fv = float(val)
    return f"{fv:+.2f} dB" if is_db else f"{fv:+.4g}"


def _clip(text: Any, limit: int = 80) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else f"{clean[: limit - 1]}…"


def _opt_round(val: Any, ndigits: int = 4) -> float | None:
    return round(float(val), ndigits) if scoring.is_num(val) else None


def _read_doc_excerpt(path: Path, *, max_chars: int = _MAX_DOC_CHARS) -> str:
    try:
        if not path.is_file():
            return ""
        text = path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""
    if not text:
        return ""
    if len(text) > max_chars:
        return f"{text[:max_chars].rstrip()}\n\n> *（文档较长已截断展示，完整版位于 `{path}`）*"
    return text


def _direction_role(state: Mapping[str, Any], direction_id: str) -> str:
    if not direction_id or direction_id == "boot":
        return "baseline"
    dirs = state.get("directions") or {}
    d_obj = dirs.get(direction_id)
    if isinstance(d_obj, Mapping) and isinstance(d_obj.get("index"), int):
        return DIRECTION_PALETTE[max(0, int(d_obj["index"]) - 1) % len(DIRECTION_PALETTE)]
    order = list(state.get("direction_order") or ())
    if direction_id in order:
        return DIRECTION_PALETTE[order.index(direction_id) % len(DIRECTION_PALETTE)]
    idx = sum(ord(ch) for ch in direction_id) % len(DIRECTION_PALETTE)
    return DIRECTION_PALETTE[idx]


def _direction_short(state: Mapping[str, Any], direction_id: str) -> str:
    if not direction_id or direction_id == "baseline":
        return "基线"
    d_obj = (state.get("directions") or {}).get(direction_id)
    if isinstance(d_obj, Mapping):
        return str(d_obj.get("short") or d_obj.get("title") or direction_id)[:14]
    return str(direction_id)[:14]


def _is_db_scale(m_scale: str) -> bool:
    return m_scale in ("linear_nmse", "db")


def _split_raw(cand: Mapping[str, Any] | None, split: str) -> float | None:
    if not isinstance(cand, Mapping):
        return None
    val = st.cand_split_raw(cand, split)
    if val is not None:
        return val
    if split == "train" and scoring.is_num(cand.get("train_probe_nmse")):
        return float(cand["train_probe_nmse"])
    return None


def _split_db(cand: Mapping[str, Any] | None, split: str, m_scale: str) -> float | None:
    if not isinstance(cand, Mapping):
        return None
    val = st.cand_split_db(cand, split, m_scale)
    if val is not None:
        return val
    if split == "valid" and scoring.is_num(cand.get("nmse_db")):
        return float(cand["nmse_db"])
    if split == "train" and scoring.is_num(cand.get("train_probe_nmse")):
        return scoring.to_db(float(cand["train_probe_nmse"]), m_scale)
    return None


def _split_plot_val(cand: Mapping[str, Any] | None, split: str, m_scale: str, *, use_db: bool) -> float | None:
    if use_db and _is_db_scale(m_scale):
        return _split_db(cand, split, m_scale)
    return _split_raw(cand, split)


def _split_gain_vs_m0(
    cand: Mapping[str, Any] | None,
    m0: Mapping[str, Any] | None,
    split: str,
    *,
    m_dir: str,
    m_scale: str,
) -> float | None:
    if not isinstance(cand, Mapping):
        return None
    splits = cand.get("splits")
    if isinstance(splits, Mapping):
        sp = splits.get(split)
        if isinstance(sp, Mapping) and scoring.is_num(sp.get("gain_db_vs_m000")):
            return float(sp["gain_db_vs_m000"])
    c_raw = _split_raw(cand, split)
    b_raw = _split_raw(m0, split)
    if c_raw is not None and b_raw is not None:
        return scoring.gain_db(c_raw, b_raw, direction=m_dir, scale=m_scale)
    if split == "valid" and scoring.is_num(cand.get("gain_db_vs_m000")):
        return float(cand["gain_db_vs_m000"])
    return None


def _cand_gen_gap(cand: Mapping[str, Any] | None, m_scale: str) -> float | None:
    """Return ``Test - Valid`` generalization drift in dB (when dB-capable) or raw units."""
    if not isinstance(cand, Mapping):
        return None
    if _is_db_scale(m_scale):
        if scoring.is_num(cand.get("gen_gap_db")):
            return float(cand["gen_gap_db"])
        va_db = _split_db(cand, "valid", m_scale)
        te_db = _split_db(cand, "test", m_scale)
        return (te_db - va_db) if (va_db is not None and te_db is not None) else None
    va_raw = _split_raw(cand, "valid")
    te_raw = _split_raw(cand, "test")
    return (te_raw - va_raw) if (va_raw is not None and te_raw is not None) else None


def _authoritative_split(done_wb: Sequence[Mapping[str, Any]], m0: Mapping[str, Any] | None) -> str:
    """Use ``test`` as the final reporting benchmark whenever available; else ``valid``."""
    if any(_split_raw(c, "test") is not None for c in done_wb):
        return "test"
    if _split_raw(m0, "test") is not None:
        return "test"
    return "valid"


def _operator_vector(cand: Mapping[str, Any]) -> dict[str, float]:
    """Extract 7-axis operator intensity in ``[0, 1]``, falling back to equation keyword detection."""
    prof = cand.get("operator_profile")
    if isinstance(prof, Mapping) and any(scoring.is_num(prof.get(ax)) for ax in st.OPERATOR_AXES):
        return {
            ax: round(max(0.0, min(1.0, float(prof[ax]))), 3) if scoring.is_num(prof.get(ax)) else 0.0
            for ax in st.OPERATOR_AXES
        }
    corpus = " ".join(
        str(cand.get(k) or "") for k in ("paradigm_family", "equation_summary", "change_tag", "mechanism_rationale")
    ).lower()
    out: dict[str, float] = {}
    for ax in st.OPERATOR_AXES:
        hits = sum(1 for kw in _OP_KEYWORDS.get(ax, ()) if kw in corpus)
        out[ax] = round(min(1.0, 0.45 * hits), 2) if hits > 0 else 0.0
    return out


def _concise_op_col(axis: str) -> str:
    lbl = st.OPERATOR_LABELS.get(axis, axis)
    return lbl.split("(", 1)[0].strip()[:12]


# ---------------------------------------------------------------------------
# 1. Overview KPI Strip: xai-stats (Authoritative Test Verdict + 3-Split Comparison)
# ---------------------------------------------------------------------------


def _best_wb_stat_item(
    champ: Mapping[str, Any] | None,
    m0: Mapping[str, Any] | None,
    *,
    m_name: str,
    m_dir: str,
    m_scale: str,
) -> dict[str, Any]:
    is_db = _is_db_scale(m_scale)
    if champ is None:
        m0_te = _split_db(m0, "test", m_scale) if is_db else _split_raw(m0, "test")
        m0_va = _split_db(m0, "valid", m_scale) if is_db else _split_raw(m0, "valid")
        if m0_te is not None:
            cmp_txt = f"神经网络 M000 Test: {_fmt_db(m0_te) if is_db else _fmt_num(m0_te)}"
        elif m0_va is not None:
            cmp_txt = f"神经网络 M000 Valid: {_fmt_db(m0_va) if is_db else _fmt_num(m0_va)}"
        else:
            cmp_txt = "正在勘察与评测参考神经网络基线…"
        return {
            "id": "best_wb",
            "caption": f"最优纯白盒最终验收 ({m_name})",
            "value": "待评测",
            "metric": m_name,
            "pin": True,
            "best": True,
            "compare": cmp_txt,
        }

    cid = str(champ["id"])
    has_test = _split_raw(champ, "test") is not None
    bench = "test" if has_test else "valid"
    bench_lbl = "Test 最终验收" if has_test else "Valid 评测"
    raw_v = float(_split_raw(champ, bench) or champ["raw_metric"])
    db_v = _split_db(champ, bench, m_scale)
    gain_v = _split_gain_vs_m0(champ, m0, bench, m_dir=m_dir, m_scale=m_scale)

    if gain_v is not None:
        if gain_v >= 0.0:
            verdict = f"超越神经网络 {_fmt_signed(gain_v, is_db=is_db)}"
        else:
            gap_str = f"{abs(gain_v):.2f} dB" if is_db else f"{abs(gain_v):.4g}"
            verdict = f"距神经网络基线还差 {gap_str}"
    else:
        verdict = "神经网络基线对标待测"

    tr_s = _fmt_db(_split_db(champ, "train", m_scale)) if is_db else _fmt_num(_split_raw(champ, "train"))
    va_s = _fmt_db(_split_db(champ, "valid", m_scale)) if is_db else _fmt_num(_split_raw(champ, "valid"))
    te_s = _fmt_db(_split_db(champ, "test", m_scale)) if is_db else _fmt_num(_split_raw(champ, "test"))
    if has_test:
        split_tail = f"Train {tr_s} / Valid {va_s} / Test {te_s}"
        cmp_txt = f"{te_s} · {verdict} · {split_tail} ({cid})"
    else:
        lead = f"{db_v:.2f} dB" if (is_db and db_v is not None) else _fmt_num(raw_v)
        cmp_txt = f"{lead} · {verdict} ({cid})"

    item: dict[str, Any] = {
        "id": "best_wb",
        "caption": f"最优白盒 {bench_lbl} ({m_name})",
        "value": round(float(db_v), 3) if (m_scale == "db" and db_v is not None) else round(raw_v, 6),
        "metric": m_name,
        "pin": True,
        "best": True,
        "compare": cmp_txt,
    }
    if m_scale == "db":
        item["unit"] = "dB"
    return item


def _gain_nn_stat_item(
    state: Mapping[str, Any],
    champ: Mapping[str, Any] | None,
    m0: Mapping[str, Any] | None,
    *,
    m_dir: str,
    m_scale: str,
) -> dict[str, Any]:
    is_db = _is_db_scale(m_scale)
    has_test = champ is not None and _split_raw(champ, "test") is not None and _split_raw(m0, "test") is not None
    bench = "test" if has_test else "valid"
    g_val = _split_gain_vs_m0(champ, m0, bench, m_dir=m_dir, m_scale=m_scale) if champ else None
    val_txt = _fmt_signed(g_val, is_db=is_db) if g_val is not None else "待测"

    parts: list[str] = []
    if m0 and scoring.is_num(m0.get("raw_metric")):
        m0_va = _fmt_db(_split_db(m0, "valid", m_scale)) if is_db else _fmt_num(_split_raw(m0, "valid"))
        m0_te_raw = _split_raw(m0, "test")
        if m0_te_raw is not None:
            m0_te = _fmt_db(_split_db(m0, "test", m_scale)) if is_db else _fmt_num(m0_te_raw)
            parts.append(f"M000 Test={m0_te} / Valid={m0_va}")
        else:
            parts.append(f"M000={m0_va}")
    else:
        parts.append("M000 待测")

    gap = _cand_gen_gap(champ, m_scale)
    if gap is not None:
        parts.append(f"Valid→Test泛化差 {_fmt_signed(gap, is_db=is_db)}")

    wb0 = state.get("wb_baseline") or {}
    if scoring.is_num(wb0.get("raw_metric")):
        wb_name = str(wb0.get("name") or "WB0")
        wb_v = scoring.to_db(wb0["raw_metric"], m_scale) if is_db else float(wb0["raw_metric"])
        parts.append(f"传统白盒 {wb_name}={_fmt_db(wb_v) if is_db else _fmt_num(wb_v)}")

    cap_prefix = "Test 最终验收" if has_test else "相对参考神经网络"
    return {
        "id": "gain_over_nn",
        "caption": f"{cap_prefix}增益 (ΔNMSE)",
        "value": val_txt,
        "pin": True,
        "compare": " · ".join(parts),
    }


def _divergence_stat_item(state: Mapping[str, Any], wb_all: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    act_dirs = islands.active_directions(state)
    ret_dirs = islands.retired_directions(state)
    leaps = sum(1 for c in wb_all if c.get("mode") == "paradigm_leap")
    syns = sum(1 for c in wb_all if c.get("mode") == "synthesis")
    novs = [float(c["ast_novelty"]) for c in wb_all if scoring.is_num(c.get("ast_novelty"))]
    mean_nov = f"{sum(novs) / len(novs):.2f}" if novs else "—"
    fp_n = sum(1 for d in act_dirs if d.get("epistemology") == "first_principles")
    return {
        "id": "paradigm_divergence",
        "caption": "正交数学方向与局部最优跳框",
        "value": f"{len(act_dirs)} 活跃 / {len(ret_dirs)} 淘汰",
        "pin": True,
        "compare": f"跳框+融合 {leaps + syns} 次 (跳{leaps}/融{syns}) · 均新颖度 {mean_nov} · 第一性 {fp_n} 岛",
    }


def _parsimony_stat_item(
    state: Mapping[str, Any],
    champ: Mapping[str, Any] | None,
    m0: Mapping[str, Any] | None,
    *,
    m_scale: str,
) -> dict[str, Any]:
    nn_p = (m0 or {}).get("n_neural_params") or (state.get("contract") or {}).get("n_neural_params")
    if champ is None:
        max_p = int(state["cfg"]["max_whitebox_params"])
        cmp_txt = (
            f"M000 含 {int(float(nn_p)):,} 参数 · 白盒上限 ≤{max_p}"
            if (scoring.is_num(nn_p) and float(nn_p) > 0)
            else f"显式物理常数门禁上限 ≤ {max_p}"
        )
        return {
            "id": "parsimony_champion",
            "caption": "最优白盒复杂度与可解释度",
            "value": "待定标",
            "compare": cmp_txt,
        }

    n_wp = int(champ.get("n_white_params") or 0)
    fam = str(champ.get("paradigm_family") or champ.get("change_tag") or "解析白盒")[:24]
    parts: list[str] = []
    if scoring.is_num(nn_p) and float(nn_p) > 0:
        nn_cnt = int(float(nn_p))
        if n_wp == 0:
            parts.append(f"零常数闭式 vs M000 {nn_cnt:,} 参数")
        else:
            parts.append(f"较 M000 ({nn_cnt:,}) 压缩 {nn_cnt / n_wp:,.0f}×")
    gap = _cand_gen_gap(champ, m_scale)
    if gap is not None:
        parts.append(f"泛化漂移 {_fmt_signed(gap, is_db=_is_db_scale(m_scale))}")
    parts.append(fam)
    return {
        "id": "parsimony_champion",
        "caption": "最优白盒复杂度与可解释度",
        "value": f"{n_wp} 个物理常数",
        "compare": " · ".join(parts),
    }


def _stats_panel(state: Mapping[str, Any]) -> dict[str, Any]:
    m_name, m_dir, m_scale = st.resolved_metric_info(state)
    m0 = st.baseline_cand(state)
    done_wb = st.evaluated_whitebox_cands(state)
    champ = st.authoritative_champion_cand(state)
    cands = state.get("candidates") or {}
    wb_all = [cands[cid] for cid in (state.get("cand_order") or ()) if cid != "M000" and cid in cands]

    inflight_n = sum(1 for c in wb_all if c.get("stage") in ("proposed", "coding", "repairing", "gating", "evaluating"))
    failed_n = sum(1 for c in wb_all if c.get("stage") in ("failed", "rejected", "gate_failed"))
    max_cands = int(state["cfg"]["max_candidates"])

    prog_item: dict[str, Any] = {
        "id": "evaluated_progress",
        "caption": "已评测纯白盒算法",
        "value": len(done_wb),
        "unit": "个白盒方案",
        "pin": True,
        "progress": True,
        "compare": f"在途探索/评测 {inflight_n} · 门禁拦截/失败 {failed_n}",
    }
    if max_cands > 0:
        prog_item["total"] = max_cands

    return {
        "id": "xai-stats",
        "type": "stats",
        "title": "XAI 纯白盒超越神经网络核心指标 (Valid 无偏选优 · Test 最终验收)",
        "place": "overview",
        "span": 2,
        "order": 10,
        "data": {
            "items": [
                _best_wb_stat_item(champ, m0, m_name=m_name, m_dir=m_dir, m_scale=m_scale),
                prog_item,
                _gain_nn_stat_item(state, champ, m0, m_dir=m_dir, m_scale=m_scale),
                _divergence_stat_item(state, wb_all),
                _parsimony_stat_item(state, champ, m0, m_scale=m_scale),
            ]
        },
    }


# ---------------------------------------------------------------------------
# 2. Interactive Process Canvas: xai-graph (OMIT place -> process_canvas + Lineage tab)
# ---------------------------------------------------------------------------


def _cand_node_state(stage: str) -> str:
    s_low = stage.strip().lower()
    if s_low in ("done", "evaluated", "completed", "simulated"):
        return "done"
    if s_low in ("failed", "rejected", "gate_failed", "error", "aborted"):
        return "failed"
    if s_low in ("coding", "repairing", "gating", "evaluating", "running"):
        return "running"
    return "pending"


def _cand_stage_info(stage: str) -> dict[str, Any]:
    s_low = stage.strip().lower()
    table: dict[str, tuple[str, int, int]] = {
        "pending": ("待派发探索", 1, 4),
        "proposed": ("待编码推导", 1, 4),
        "coding": ("白盒推导与编码", 2, 4),
        "repairing": ("门禁反馈自愈重写", 2, 4),
        "gating": ("纯白盒与跳框门禁", 3, 4),
        "evaluating": ("三集客观评测中", 4, 4),
        "done": ("评测完成", 4, 4),
        "failed": ("门禁拦截或失败", 3, 4),
        "rejected": ("新颖度/白盒门禁打回", 3, 4),
    }
    lbl, idx, tot = table.get(s_low, ("探索处理中", 2, 4))
    return {"label": lbl, "index": idx, "total": tot}


def _cand_node_metrics(
    cand: Mapping[str, Any],
    m0: Mapping[str, Any] | None,
    *,
    m_name: str,
    m_dir: str,
    m_scale: str,
) -> list[dict[str, Any]]:
    is_db = _is_db_scale(m_scale)
    out: list[dict[str, Any]] = []
    va_raw = _split_raw(cand, "valid")
    m0_va_raw = _split_raw(m0, "valid") if cand.get("id") != "M000" else None
    if va_raw is not None:
        out.append(metric_entry(m_name, round(va_raw, 6), m_dir, baseline=_opt_round(m0_va_raw, 6)))

    for sp, sp_id in (("test", "test_db"), ("valid", "valid_db"), ("train", "train_db")):
        if is_db:
            db_v = _split_db(cand, sp, m_scale)
            m0_db_v = _split_db(m0, sp, m_scale) if cand.get("id") != "M000" else None
            if db_v is not None:
                out.append(
                    metric_entry(sp_id, round(db_v, 3), m_dir, unit="dB", baseline=_opt_round(m0_db_v, 3), decimals=2)
                )
        else:
            rv = _split_raw(cand, sp)
            if rv is not None and sp != "valid":
                out.append(metric_entry(f"{sp}_{m_name}", round(rv, 6), m_dir))

    if cand.get("id") != "M000" and cand.get("n_white_params") is not None:
        out.append(metric_entry("n_white_params", int(cand["n_white_params"]), "min", decimals=0))
    if scoring.is_num(cand.get("ast_novelty")):
        out.append(metric_entry("ast_novelty", round(float(cand["ast_novelty"]), 3), "max", decimals=2))
    return out[:8]


def _cand_badges(
    cand: Mapping[str, Any],
    m0: Mapping[str, Any] | None,
    *,
    m_dir: str,
    m_scale: str,
) -> list[str]:
    mode = str(cand.get("mode") or "genesis")
    badges: list[str] = [_MODE_SHORT.get(mode, "白盒")]
    is_db = _is_db_scale(m_scale)
    has_te = _split_raw(cand, "test") is not None
    sp = "test" if has_te else "valid"
    prefix = "T:" if has_te else "V:"

    if is_db:
        db_v = _split_db(cand, sp, m_scale)
        if db_v is not None:
            badges.append(f"{prefix}{db_v:.2f}dB")
    else:
        rv = _split_raw(cand, sp)
        if rv is not None:
            badges.append(f"{prefix}{_fmt_num(rv, 3)}")

    g_v = _split_gain_vs_m0(cand, m0, sp, m_dir=m_dir, m_scale=m_scale)
    if g_v is not None:
        badges.append(f"{g_v:+.2f}dB" if is_db else f"Δ{g_v:+.3g}")

    if cand.get("n_white_params") is not None:
        badges.append(f"{int(cand['n_white_params'])}常数")
    return badges[:4]


def _cand_summary_line(
    cand: Mapping[str, Any],
    m0: Mapping[str, Any] | None,
    *,
    m_name: str,
    m_dir: str,
    m_scale: str,
) -> str:
    n_state = _cand_node_state(str(cand.get("stage") or "proposed"))
    if n_state == "failed":
        err = cand.get("gate_error") or cand.get("last_error") or "未通过纯白盒/跳框门禁"
        return _clip(f"已拦截: {err}", 84)
    if n_state != "done" or not scoring.is_num(cand.get("raw_metric")):
        stg = _cand_stage_info(str(cand.get("stage") or "proposed"))["label"]
        eq = str(cand.get("equation_summary") or cand.get("rationale") or "")
        return _clip(f"{stg} · {eq}" if eq else stg, 84)

    is_db = _is_db_scale(m_scale)
    te_v = _split_db(cand, "test", m_scale) if is_db else _split_raw(cand, "test")
    va_v = _split_db(cand, "valid", m_scale) if is_db else _split_raw(cand, "valid")
    if te_v is not None:
        g_te = _split_gain_vs_m0(cand, m0, "test", m_dir=m_dir, m_scale=m_scale)
        g_txt = f" ({_fmt_signed(g_te, is_db=is_db)})" if g_te is not None else ""
        va_txt = f" · Valid={_fmt_db(va_v) if is_db else _fmt_num(va_v)}" if va_v is not None else ""
        return _clip(f"Test={_fmt_db(te_v) if is_db else _fmt_num(te_v)}{g_txt}{va_txt}", 88)
    g_va = _split_gain_vs_m0(cand, m0, "valid", m_dir=m_dir, m_scale=m_scale)
    g_txt = f" ({_fmt_signed(g_va, is_db=is_db)})" if g_va is not None else ""
    val_s = _fmt_db(va_v) if is_db else f"{m_name}={_fmt_num(va_v)}"
    return _clip(f"Valid {val_s}{g_txt}", 88)


def _boot_group_nodes_edges(
    state: Mapping[str, Any],
    *,
    m_name: str,
    m_dir: str,
    m_scale: str,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    grp = {
        "id": "grp_boot",
        "label": "Stage-0 机理勘察 · 参考神经网络基线 M000 · Critic 审视里程碑",
        "kind": "phase",
        "layout": "flow",
    }
    has_contract = bool(state.get("contract"))
    phase = str(state.get("phase") or "boot")
    scout_state = "done" if (has_contract or phase not in ("boot", "scout")) else "running"
    n_dirs = len(state.get("direction_order") or ())
    repairs = int((state.get("seq") or {}).get("scout_repairs") or 0)

    scout_node: dict[str, Any] = {
        "id": "scout",
        "group": "grp_boot",
        "kind": "step",
        "state": scout_state,
        "label": "Stage-0 勘察",
        "name": "Stage-0 仓库契约与神经网络误差解剖",
        "summary": (
            f"指标 {m_name} ({m_dir}, {m_scale}) · 开辟 {n_dirs} 条正交方向"
            if scout_state == "done"
            else "正在勘察评测契约、训练集物理统计特征与神经网络残差…"
        ),
        "badges": ["契约解剖", f"{m_name}({m_dir})"] + ([f"自愈×{repairs}"] if repairs > 0 else []),
        "ref": {"name": "scout"},
    }

    m0 = st.baseline_cand(state)
    is_db = _is_db_scale(m_scale)
    if isinstance(m0, Mapping):
        m0_stg = str(m0.get("stage") or "running")
        m0_state = "done" if scoring.is_num(m0.get("raw_metric")) else _cand_node_state(m0_stg)
    else:
        m0_state = "running" if has_contract else "pending"

    m0_te = _split_db(m0, "test", m_scale) if is_db else _split_raw(m0, "test")
    m0_va = _split_db(m0, "valid", m_scale) if is_db else _split_raw(m0, "valid")
    if m0_te is not None:
        te_s = _fmt_db(m0_te) if is_db else _fmt_num(m0_te)
        va_s = _fmt_db(m0_va) if is_db else _fmt_num(m0_va)
        m0_sum = f"Test={te_s} · Valid={va_s}"
        m0_b = [f"T:{m0_te:.2f}dB" if is_db else f"T:{_fmt_num(m0_te, 3)}"]
    elif m0_va is not None:
        m0_sum = f"Valid={_fmt_db(m0_va) if is_db else _fmt_num(m0_va)}"
        m0_b = [f"V:{m0_va:.2f}dB" if is_db else f"V:{_fmt_num(m0_va, 3)}"]
    else:
        m0_sum = "参考神经网络三集基线评测中…"
        m0_b = []

    m0_node: dict[str, Any] = {
        "id": "M000",
        "group": "grp_boot",
        "kind": "start",
        "state": m0_state,
        "clickable": True,
        "label": "M000 神经网络",
        "name": "M000 · 参考神经网络基线 (Reference NN)",
        "summary": m0_sum,
        "badges": ["神经网络基线", *m0_b],
        "ref": {"meta": {"cand": "M000"}},
    }
    m0_metrics = _cand_node_metrics(m0 or {"id": "M000"}, None, m_name=m_name, m_dir=m_dir, m_scale=m_scale)
    if m0_metrics:
        m0_node["metrics"] = m0_metrics

    nodes: list[dict[str, Any]] = [scout_node, m0_node]
    edges: list[dict[str, Any]] = [{"from": "scout", "to": "M000", "kind": "flow"}]
    tail_id = "M000"

    for idx, cr in enumerate(state.get("critic_runs") or (), start=1):
        cr_map = cr if isinstance(cr, Mapping) else {"summary": str(cr)}
        raw_rid = str(cr_map.get("id") or f"R{idx:02d}").strip()
        rid = raw_rid if raw_rid.startswith("R") else f"R{idx:02d}"
        if rid in ("scout", "M000"):
            rid = f"R{idx:02d}"
        cr_state = _cand_node_state(str(cr_map.get("stage") or cr_map.get("status") or "done"))
        ev_at = cr_map.get("eval_seq") or cr_map.get("at_eval")
        ret_n = len(cr_map.get("retired_directions") or cr_map.get("retired") or ())
        new_n = len(cr_map.get("new_directions") or cr_map.get("spawned") or ())
        c_badges = ["Critic审视"]
        if ev_at is not None:
            c_badges.append(f"Eval#{ev_at}")
        if ret_n or new_n:
            c_badges.append(f"汰{ret_n}/辟{new_n}")
        cr_txt = (
            cr_map.get("summary")
            or cr_map.get("reason")
            or cr_map.get("trigger_reason")
            or "审计停滞盆地并挖掘正交新方向"
        )
        nodes.append(
            {
                "id": rid,
                "group": "grp_boot",
                "kind": "gate",
                "state": cr_state,
                "label": f"{rid} 瓶颈审视",
                "name": f"{rid} · Critic 残差审计与方向重塑",
                "summary": _clip(cr_txt, 84),
                "badges": c_badges[:4],
                "ref": {"meta": {"critic": rid}},
            }
        )
        edges.append({"from": tail_id, "to": rid, "kind": "flow"})
        tail_id = rid

    return grp, nodes, edges


def _cand_quality_map(done_wb: Sequence[Mapping[str, Any]], *, champ_id: str, m_dir: str) -> dict[str, float]:
    if not done_wb:
        return {}
    scored: list[tuple[str, float]] = []
    for c in done_wb:
        rv = _split_raw(c, "valid")
        if rv is not None:
            scored.append((str(c["id"]), scoring.orient(rv, m_dir)))
    if not scored:
        return {}
    lo_v = min(v for _, v in scored)
    hi_v = max(v for _, v in scored)
    span = hi_v - lo_v
    out: dict[str, float] = {}
    for cid, v_or in scored:
        if cid == champ_id or span <= 1e-12:
            out[cid] = 1.0
        else:
            out[cid] = round(max(0.05, min(0.98, 0.05 + 0.93 * ((v_or - lo_v) / span))), 4)
    return out


def _cand_outcome(cand: Mapping[str, Any], cid: str, *, n_state: str, champ_id: str, elite_ids: set[str]) -> str:
    if n_state == "failed" or bool(cand.get("gate_rejected")) or cand.get("outcome") == "rejected":
        return "rejected"
    if n_state == "done" and (bool(cand.get("is_breakthrough")) or cid in elite_ids or cid == champ_id):
        return "accepted"
    return ""


def _init_search_lane_groups(
    state: Mapping[str, Any],
    dir_order: Sequence[str],
) -> tuple[list[dict[str, Any]], set[str]]:
    dirs = state.get("directions") or {}
    groups: list[dict[str, Any]] = []
    lane_ids: set[str] = set()
    if not dir_order:
        return groups, lane_ids
    groups.append(
        {
            "id": "grp_search",
            "label": "多方向正交纯白盒演化泳道（单节点精修配额锁 + 干净基线跳框重构）",
            "kind": "phase",
            "layout": "lanes",
        }
    )
    for did in dir_order:
        d = dirs[did]
        retired = d.get("status") == "retired"
        epist = _EPIST_SHORT.get(str(d.get("epistemology") or ""), "正交探索")
        status_tag = " [已淘汰局部最优]" if retired else f" [{epist} · {d.get('family', 'whitebox')}]"
        lid = f"lane_{did}"
        lane_ids.add(lid)
        groups.append(
            {
                "id": lid,
                "parent": "grp_search",
                "label": f"{did} · {d.get('title') or d.get('short') or did}{status_tag}",
                "kind": "lane",
                "layout": "generations",
                "role": _direction_role(state, did),
            }
        )
    return groups, lane_ids


def _search_lanes_nodes_edges(
    state: Mapping[str, Any],
    *,
    champ_id: str,
    m_name: str,
    m_dir: str,
    m_scale: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    dirs = state.get("directions") or {}
    dir_order = [did for did in (state.get("direction_order") or ()) if did in dirs]
    cands = state.get("candidates") or {}
    m0 = st.baseline_cand(state)
    done_wb = st.evaluated_whitebox_cands(state)
    qual_map = _cand_quality_map(done_wb, champ_id=champ_id, m_dir=m_dir)
    elite_ids = {str(v) for v in (state.get("map_elites") or {}).values() if v}

    groups, lane_ids = _init_search_lane_groups(state, dir_order)
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    gens: dict[str, int] = {}
    sib_counts: dict[tuple[str, str], int] = {}

    for raw_cid in state.get("cand_order") or ():
        cid = str(raw_cid)
        if cid == "M000" or cid not in cands:
            continue
        c = cands[cid]
        did = str(c.get("direction_id") or (dir_order[0] if dir_order else ""))
        lid = f"lane_{did}"
        if lid not in lane_ids:
            if not groups:
                groups.append({"id": "grp_search", "label": "多方向纯白盒探索泳道", "kind": "phase", "layout": "lanes"})
            lane_ids.add(lid)
            groups.append(
                {
                    "id": lid,
                    "parent": "grp_search",
                    "label": f"{did or 'D00'} · 正交白盒探索方向",
                    "kind": "lane",
                    "layout": "generations",
                    "role": _direction_role(state, did),
                }
            )

        mode = str(c.get("mode") or "genesis")
        p_id = str(c.get("parent") or c.get("git_parent") or c.get("logical_parent") or "M000")
        same_lane_parent = (
            mode in ("deepen", "synthesis")
            and p_id != "M000"
            and p_id in cands
            and str(cands[p_id].get("direction_id") or "") == did
        )
        gen = (gens.get(p_id, 0) + 1) if same_lane_parent else 0
        gens[cid] = gen
        sib_key = (lid, p_id if same_lane_parent else "ROOT")
        sib_counts[sib_key] = sib_counts.get(sib_key, 0) + 1

        stage_str = str(c.get("stage") or "proposed")
        n_state = _cand_node_state(stage_str)
        stg_info = _cand_stage_info(stage_str)
        outcome = _cand_outcome(c, cid, n_state=n_state, champ_id=champ_id, elite_ids=elite_ids)
        tag = st.clean_tag(c.get("change_tag") or c.get("paradigm_family"), fallback=cid, max_len=20)

        node: dict[str, Any] = {
            "id": cid,
            "group": lid,
            "kind": "candidate",
            "state": n_state,
            "gen": gen,
            "order": sib_counts[sib_key],
            "quality": qual_map.get(cid),
            "label": cid,
            "name": f"{cid} · {tag}",
            "summary": _cand_summary_line(c, m0, m_name=m_name, m_dir=m_dir, m_scale=m_scale),
            "badges": _cand_badges(c, m0, m_dir=m_dir, m_scale=m_scale),
            "stage": stg_info,
            "ref": {"meta": {"cand": cid}},
        }
        if outcome:
            node["outcome"] = outcome
        if n_state == "running":
            node["activity"] = stg_info["label"]
        metrics = _cand_node_metrics(c, m0, m_name=m_name, m_dir=m_dir, m_scale=m_scale)
        if metrics:
            node["metrics"] = metrics
        nodes.append(node)

        if mode in ("genesis", "paradigm_leap") or p_id == "M000":
            edges.append({"from": "M000", "to": cid, "kind": "spawn"})
            log_p = str(c.get("logical_parent") or "")
            if mode == "paradigm_leap" and log_p and log_p not in ("M000", cid):
                edges.append({"from": log_p, "to": cid, "kind": "ref"})
        elif p_id != cid:
            edges.append({"from": p_id, "to": cid, "kind": "parent"})

        edge_k = "merge" if mode == "synthesis" else "ref"
        for insp in c.get("inspired_by") or ():
            iid = str(insp)
            if iid and iid not in (cid, p_id):
                edges.append({"from": iid, "to": cid, "kind": edge_k})

    return groups, nodes, edges


def _lineage_view_data(
    state: Mapping[str, Any],
    *,
    champ_id: str,
    m_name: str,
    m_dir: str,
    m_scale: str,
) -> dict[str, Any]:
    dirs = state.get("directions") or {}
    dir_order = [did for did in (state.get("direction_order") or ()) if did in dirs]
    lanes: list[dict[str, Any]] = [{"id": "boot", "label": "M000 参考神经网络", "role": "baseline"}]
    for did in dir_order:
        d = dirs[did]
        ret = " [淘汰]" if d.get("status") == "retired" else ""
        lanes.append({"id": did, "label": f"{did} · {d.get('short') or did}{ret}", "role": _direction_role(state, did)})

    m0 = st.baseline_cand(state)
    has_contract = bool(state.get("contract"))
    m0_state = (
        ("done" if scoring.is_num(m0.get("raw_metric")) else _cand_node_state(str(m0.get("stage") or "running")))
        if isinstance(m0, Mapping)
        else ("running" if has_contract else "pending")
    )
    nodes: list[dict[str, Any]] = [
        {
            "id": "M000",
            "label": "M000",
            "name": "M000 · 参考神经网络基线",
            "summary": _cand_summary_line(
                m0 or {"id": "M000", "stage": m0_state}, None, m_name=m_name, m_dir=m_dir, m_scale=m_scale
            ),
            "gen": 0,
            "lane": "boot",
            "parent": None,
            "order": 1,
            "quality": None,
            "state": m0_state,
            "badges": ["神经网络基线"],
            "insp": [],
            "ref": {"meta": {"cand": "M000"}},
        }
    ]

    cands = state.get("candidates") or {}
    done_wb = st.evaluated_whitebox_cands(state)
    qual_map = _cand_quality_map(done_wb, champ_id=champ_id, m_dir=m_dir)
    elite_ids = {str(v) for v in (state.get("map_elites") or {}).values() if v}
    seen_ids: set[str] = {"M000"}
    lin_gens: dict[str, int] = {"M000": 0}
    order_by_parent: dict[str, int] = {}

    for raw_cid in state.get("cand_order") or ():
        cid = str(raw_cid)
        if cid == "M000" or cid not in cands or cid in seen_ids:
            continue
        c = cands[cid]
        did = str(c.get("direction_id") or "boot")
        if not any(ln["id"] == did for ln in lanes):
            lanes.append({"id": did, "label": did, "role": _direction_role(state, did)})
        mode = str(c.get("mode") or "genesis")
        raw_p = str(c.get("parent") or c.get("git_parent") or c.get("logical_parent") or "M000")
        parent_id = "M000" if (mode in ("genesis", "paradigm_leap") or raw_p not in seen_ids) else raw_p
        gen = lin_gens.get(parent_id, 0) + 1
        lin_gens[cid] = gen
        seen_ids.add(cid)
        order_by_parent[parent_id] = order_by_parent.get(parent_id, 0) + 1

        stage_str = str(c.get("stage") or "proposed")
        n_state = _cand_node_state(stage_str)
        outcome = _cand_outcome(c, cid, n_state=n_state, champ_id=champ_id, elite_ids=elite_ids)
        tag = st.clean_tag(c.get("change_tag") or c.get("paradigm_family"), fallback=cid, max_len=20)
        insp = [str(x) for x in (c.get("inspired_by") or ()) if str(x) in cands and str(x) != cid]
        entry: dict[str, Any] = {
            "id": cid,
            "label": cid,
            "name": f"{cid} · {tag}",
            "summary": _cand_summary_line(c, m0, m_name=m_name, m_dir=m_dir, m_scale=m_scale),
            "gen": gen,
            "lane": did,
            "parent": parent_id,
            "order": order_by_parent[parent_id],
            "quality": qual_map.get(cid),
            "state": n_state,
            "badges": _cand_badges(c, m0, m_dir=m_dir, m_scale=m_scale),
            "insp": insp,
            "stage": _cand_stage_info(stage_str),
            "ref": {"meta": {"cand": cid}},
        }
        if outcome:
            entry["outcome"] = outcome
        metrics = _cand_node_metrics(c, m0, m_name=m_name, m_dir=m_dir, m_scale=m_scale)
        if metrics:
            entry["metrics"] = metrics
        nodes.append(entry)

    data: dict[str, Any] = {"lanes": lanes, "nodes": nodes, "col_label": "演化第 {g} 代"}
    if champ_id and champ_id in seen_ids:
        data["best"] = champ_id
    return data


def _graph_panel(state: Mapping[str, Any]) -> dict[str, Any]:
    """Build interactive swimlane ``graph`` (no ``place`` -> mounts as ``process_canvas``) + ``lineage`` tab."""
    m_name, m_dir, m_scale = st.resolved_metric_info(state)
    champ = st.authoritative_champion_cand(state)
    champ_id = str(champ["id"]) if champ else ""

    boot_grp, boot_nodes, boot_edges = _boot_group_nodes_edges(state, m_name=m_name, m_dir=m_dir, m_scale=m_scale)
    s_groups, s_nodes, s_edges = _search_lanes_nodes_edges(
        state, champ_id=champ_id, m_name=m_name, m_dir=m_dir, m_scale=m_scale
    )

    groups = [boot_grp, *s_groups]
    nodes = [*boot_nodes, *s_nodes]
    valid_ep = {str(g["id"]) for g in groups} | {str(n["id"]) for n in nodes}
    seen_e: set[tuple[str, str, str]] = set()
    clean_edges: list[dict[str, Any]] = []
    for edge in (*boot_edges, *s_edges):
        u, v, k = str(edge["from"]), str(edge["to"]), str(edge["kind"])
        if u in valid_ep and v in valid_ep and u != v and (u, v, k) not in seen_e:
            seen_e.add((u, v, k))
            clean_edges.append(edge)

    graph_data: dict[str, Any] = {"groups": groups, "nodes": nodes, "edges": clean_edges}
    if champ_id and any(n["id"] == champ_id for n in nodes):
        graph_data["best"] = champ_id

    lineage_data = _lineage_view_data(state, champ_id=champ_id, m_name=m_name, m_dir=m_dir, m_scale=m_scale)
    return {
        "id": "xai-graph",
        "type": "graph",
        "title": "XAI 多方向正交白盒发散与跳框演化拓扑",
        "span": 2,
        "height": 420,
        "data": graph_data,
        "views": [
            {"label": "分方向发散演化泳道", "type": "graph", "data": graph_data},
            {"label": "多谱系演化树 (Lineage)", "type": "lineage", "data": lineage_data},
        ],
    }


# ---------------------------------------------------------------------------
# 3. Historical Best-So-Far Trajectory: xai-nmse-progress (4 Switchable Academic Tabs)
# ---------------------------------------------------------------------------


def _eval_x_positions(done_wb: Sequence[Mapping[str, Any]]) -> list[int]:
    xs: list[int] = []
    prev = 0
    for idx, c in enumerate(done_wb, start=1):
        raw_x = int(c.get("eval_seq") or idx)
        cur = max(prev + 1, raw_x)
        xs.append(cur)
        prev = cur
    return xs


def _extend_step_tail(pts: list[list[Any]], last_x: int) -> list[list[Any]]:
    if pts and int(pts[-1][0]) < last_x:
        return [*pts, [last_x, pts[-1][1], pts[-1][2]]]
    return pts


def _progress_refs(
    state: Mapping[str, Any],
    m0: Mapping[str, Any] | None,
    *,
    m_scale: str,
    use_db: bool,
) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    m0_te = _split_plot_val(m0, "test", m_scale, use_db=use_db)
    m0_va = _split_plot_val(m0, "valid", m_scale, use_db=use_db)
    if m0_te is not None:
        refs.append({"value": round(m0_te, 5), "label": "神经网络 M000 (Test 最终基线)", "role": "baseline"})
        if m0_va is not None and abs(m0_te - m0_va) > 1e-6:
            refs.append({"value": round(m0_va, 5), "label": "神经网络 M000 (Valid 基线)", "role": "indigo"})
    elif m0_va is not None:
        refs.append({"value": round(m0_va, 5), "label": "参考神经网络 M000", "role": "baseline"})

    wb0 = state.get("wb_baseline") or {}
    if scoring.is_num(wb0.get("raw_metric")):
        wb_raw = float(wb0["raw_metric"])
        wb_v = scoring.to_db(wb_raw, m_scale) if (use_db and _is_db_scale(m_scale)) else wb_raw
        if wb_v is not None:
            wb_name = str(wb0.get("name") or "WB0")
            refs.append({"value": round(float(wb_v), 5), "label": f"传统白盒基线 ({wb_name})", "role": "amber"})

    tgt = float(state["cfg"].get("target_metric") or 0.0)
    if tgt != 0.0:
        tgt_v = scoring.to_db(tgt, m_scale) if (use_db and _is_db_scale(m_scale)) else tgt
        if tgt_v is not None:
            refs.append({"value": round(float(tgt_v), 5), "label": "目标精度阈值", "role": "good"})
    return refs


def _paradigm_shift_marks(
    state: Mapping[str, Any],
    records: Sequence[tuple[int, float, Mapping[str, Any]]],
    m0: Mapping[str, Any] | None,
    *,
    m_dir: str,
) -> list[dict[str, Any]]:
    m0_va = _split_raw(m0, "valid")
    marks: list[dict[str, Any]] = []
    for xv, yv, cand in records:
        mode = str(cand.get("mode") or "genesis")
        if mode not in ("genesis", "paradigm_leap", "synthesis"):
            continue
        cid = str(cand["id"])
        m_tag = _MODE_SHORT.get(mode, "破纪录")
        short = st.clean_tag(cand.get("change_tag") or cand.get("paradigm_family"), fallback=cid, max_len=9)
        c_raw = _split_raw(cand, "valid")
        beats = m0_va is not None and c_raw is not None and scoring.is_better(c_raw, m0_va, direction=m_dir)
        role = "good" if beats else _direction_role(state, str(cand.get("direction_id") or ""))
        marks.append({"x": xv, "y": round(yv, 5), "label": f"{cid}[{m_tag}] {short}", "role": role})
    return marks[-8:]


def _tri_split_trajectory_view(
    state: Mapping[str, Any],
    done_wb: Sequence[Mapping[str, Any]],
    m0: Mapping[str, Any] | None,
    *,
    m_name: str,
    m_dir: str,
    m_scale: str,
    use_db: bool,
) -> dict[str, Any]:
    """Build Valid Best-So-Far + synchronized leak-free Champion Test & Train step trajectories."""
    xs = _eval_x_positions(done_wb)
    last_x = xs[-1] if xs else 1
    va_pts: list[list[Any]] = []
    te_pts: list[list[Any]] = []
    tr_pts: list[list[Any]] = []
    attempts: list[list[Any]] = []
    records: list[tuple[int, float, Mapping[str, Any]]] = []

    best_va_or: float | None = None
    has_any_test = any(_split_plot_val(c, "test", m_scale, use_db=use_db) is not None for c in done_wb)
    att_split = "test" if has_any_test else "valid"

    for xv, cand in zip(xs, done_wb, strict=True):
        cid = str(cand["id"])
        att_v = _split_plot_val(cand, att_split, m_scale, use_db=use_db)
        if att_v is None:
            att_v = _split_plot_val(cand, "valid", m_scale, use_db=use_db)
        attempts.append([xv, round(att_v, 5) if att_v is not None else None, cid])

        va_raw = _split_raw(cand, "valid")
        va_plot = _split_plot_val(cand, "valid", m_scale, use_db=use_db)
        if va_raw is None or va_plot is None:
            continue
        cur_or = scoring.orient(va_raw, m_dir)
        if best_va_or is None or cur_or > best_va_or + 1e-12:
            best_va_or = cur_or
            va_pts.append([xv, round(va_plot, 5), cid])
            records.append((xv, va_plot, cand))
            te_plot = _split_plot_val(cand, "test", m_scale, use_db=use_db)
            if te_plot is not None:
                te_pts.append([xv, round(te_plot, 5), cid])
            tr_plot = _split_plot_val(cand, "train", m_scale, use_db=use_db)
            if tr_plot is not None:
                tr_pts.append([xv, round(tr_plot, 5), cid])

    series: list[dict[str, Any]] = [
        {
            "id": "valid_best_wb",
            "name": "Valid 演化历史最优解线 (无偏选优)",
            "role": "primary",
            "draw": "step",
            "points": _extend_step_tail(va_pts, last_x),
            **({} if (use_db and m_scale == "linear_nmse") else {"metric": m_name}),
        }
    ]
    if te_pts:
        series.append(
            {
                "id": "champ_test_track",
                "name": "Test 最终验收轨迹 (对应 Valid 冠军)",
                "role": "good",
                "draw": "step",
                "points": _extend_step_tail(te_pts, last_x),
            }
        )
    if tr_pts:
        series.append(
            {
                "id": "champ_train_track",
                "name": "Train 拟合轨迹 (对应 Valid 冠军)",
                "role": "teal",
                "draw": "step",
                "points": _extend_step_tail(tr_pts, last_x),
            }
        )

    is_db_axis = use_db and _is_db_scale(m_scale)
    y_lbl = "NMSE (dB)" if (is_db_axis and m_dir == "min") else (f"{m_name} (dB)" if is_db_axis else m_name)
    y_axis: dict[str, Any] = {"label": y_lbl, "direction": m_dir}
    if is_db_axis:
        y_axis["unit"] = "dB"
    if not is_db_axis or m_scale == "db":
        y_axis["metric"] = m_name

    data: dict[str, Any] = {
        "x": {"label": "纯白盒客观评测完成序次 (eval_seq)", "kind": "index"},
        "y": y_axis,
        "series": series,
        "attempts": attempts,
        "refs": _progress_refs(state, m0, m_scale=m_scale, use_db=use_db),
    }
    marks = _paradigm_shift_marks(state, records, m0, m_dir=m_dir)
    if marks:
        data["marks"] = marks
    return data


def _single_direction_series(
    state: Mapping[str, Any],
    did: str,
    xs: Sequence[int],
    done_wb: Sequence[Mapping[str, Any]],
    *,
    auth_sp: str,
    m_dir: str,
    m_scale: str,
    use_db: bool,
    last_x: int,
) -> dict[str, Any] | None:
    d_pts: list[list[Any]] = []
    d_best_or: float | None = None
    for xv, cand in zip(xs, done_wb, strict=True):
        if str(cand.get("direction_id") or "") != did:
            continue
        va_raw = _split_raw(cand, "valid")
        y_plot = _split_plot_val(cand, auth_sp, m_scale, use_db=use_db)
        if y_plot is None:
            y_plot = _split_plot_val(cand, "valid", m_scale, use_db=use_db)
        if va_raw is None or y_plot is None:
            continue
        cur_or = scoring.orient(va_raw, m_dir)
        if d_best_or is None or cur_or > d_best_or + 1e-12:
            d_best_or = cur_or
            d_pts.append([xv, round(y_plot, 5), str(cand["id"])])
    if not d_pts:
        return None
    d_obj = (state.get("directions") or {}).get(did) or {}
    ret = " [淘汰]" if d_obj.get("status") == "retired" else ""
    return {
        "id": f"dir_best_{did}",
        "name": f"{did} · {_direction_short(state, did)}{ret}",
        "role": _direction_role(state, did),
        "draw": "step",
        "points": _extend_step_tail(d_pts, last_x),
    }


def _per_direction_progress_view(
    state: Mapping[str, Any],
    done_wb: Sequence[Mapping[str, Any]],
    m0: Mapping[str, Any] | None,
    *,
    m_name: str,
    m_dir: str,
    m_scale: str,
    use_db: bool,
) -> dict[str, Any]:
    """Build global best-so-far + per-direction best-so-far overtaking curves."""
    xs = _eval_x_positions(done_wb)
    last_x = xs[-1] if xs else 1
    auth_sp = _authoritative_split(done_wb, m0)
    sp_lbl = "Test" if auth_sp == "test" else "Valid"

    global_pts: list[list[Any]] = []
    attempts: list[list[Any]] = []
    records: list[tuple[int, float, Mapping[str, Any]]] = []
    best_va_or: float | None = None

    for xv, cand in zip(xs, done_wb, strict=True):
        cid = str(cand["id"])
        y_plot = _split_plot_val(cand, auth_sp, m_scale, use_db=use_db)
        if y_plot is None:
            y_plot = _split_plot_val(cand, "valid", m_scale, use_db=use_db)
        attempts.append([xv, round(y_plot, 5) if y_plot is not None else None, cid])

        va_raw = _split_raw(cand, "valid")
        if va_raw is None or y_plot is None:
            continue
        cur_or = scoring.orient(va_raw, m_dir)
        if best_va_or is None or cur_or > best_va_or + 1e-12:
            best_va_or = cur_or
            global_pts.append([xv, round(y_plot, 5), cid])
            records.append((xv, y_plot, cand))

    series: list[dict[str, Any]] = [
        {
            "id": "global_best_wb",
            "name": f"全局历史最优 ({sp_lbl})",
            "role": "primary",
            "draw": "step",
            "points": _extend_step_tail(global_pts, last_x),
        }
    ]

    seen_dirs = list(state.get("direction_order") or ())
    for c in done_wb:
        did = str(c.get("direction_id") or "")
        if did and did not in seen_dirs:
            seen_dirs.append(did)

    for did in seen_dirs:
        d_ser = _single_direction_series(
            state,
            did,
            xs,
            done_wb,
            auth_sp=auth_sp,
            m_dir=m_dir,
            m_scale=m_scale,
            use_db=use_db,
            last_x=last_x,
        )
        if d_ser is not None:
            series.append(d_ser)

    is_db_axis = use_db and _is_db_scale(m_scale)
    unit_s = "dB" if is_db_axis else m_name
    y_axis: dict[str, Any] = {"label": f"各方向最优 {sp_lbl} ({unit_s})", "direction": m_dir}
    if is_db_axis:
        y_axis["unit"] = "dB"

    data: dict[str, Any] = {
        "x": {"label": "纯白盒客观评测完成序次 (eval_seq)", "kind": "index"},
        "y": y_axis,
        "series": series,
        "attempts": attempts,
        "refs": _progress_refs(state, m0, m_scale=m_scale, use_db=use_db),
    }
    marks = _paradigm_shift_marks(state, records, m0, m_dir=m_dir)
    if marks:
        data["marks"] = marks
    return data


def _relative_gain_progress_view(
    state: Mapping[str, Any],
    done_wb: Sequence[Mapping[str, Any]],
    m0: Mapping[str, Any] | None,
    *,
    m_dir: str,
    m_scale: str,
) -> dict[str, Any] | None:
    """Build cumulative gain over M000 (``> 0 dB`` = surpassed neural network!) across Test & Valid."""
    if m0 is None or not scoring.is_num(m0.get("raw_metric")):
        return None
    xs = _eval_x_positions(done_wb)
    last_x = xs[-1] if xs else 1
    has_test_gain = _split_raw(m0, "test") is not None and any(_split_raw(c, "test") is not None for c in done_wb)
    pri_sp = "test" if has_test_gain else "valid"

    pri_pts: list[list[Any]] = []
    sec_pts: list[list[Any]] = []
    attempts: list[list[Any]] = []
    records: list[tuple[int, float, Mapping[str, Any]]] = []
    best_va_or: float | None = None

    for xv, cand in zip(xs, done_wb, strict=True):
        cid = str(cand["id"])
        g_pri = _split_gain_vs_m0(cand, m0, pri_sp, m_dir=m_dir, m_scale=m_scale)
        if g_pri is None:
            g_pri = _split_gain_vs_m0(cand, m0, "valid", m_dir=m_dir, m_scale=m_scale)
        attempts.append([xv, round(g_pri, 4) if g_pri is not None else None, cid])

        va_raw = _split_raw(cand, "valid")
        if va_raw is None or g_pri is None:
            continue
        cur_or = scoring.orient(va_raw, m_dir)
        if best_va_or is None or cur_or > best_va_or + 1e-12:
            best_va_or = cur_or
            pri_pts.append([xv, round(g_pri, 4), cid])
            records.append((xv, g_pri, cand))
            if has_test_gain:
                g_va = _split_gain_vs_m0(cand, m0, "valid", m_dir=m_dir, m_scale=m_scale)
                if g_va is not None:
                    sec_pts.append([xv, round(g_va, 4), cid])

    is_db = _is_db_scale(m_scale)
    pri_lbl = "Champion ΔTest vs M000 (最终验收增益)" if has_test_gain else "Champion ΔValid vs M000"
    series: list[dict[str, Any]] = [
        {
            "id": "gain_best_pri",
            "name": pri_lbl,
            "role": "primary",
            "draw": "step",
            "points": _extend_step_tail(pri_pts, last_x),
        }
    ]
    if sec_pts:
        series.append(
            {
                "id": "gain_best_valid",
                "name": "Champion ΔValid vs M000 (演化集增益)",
                "role": "blue",
                "draw": "step",
                "points": _extend_step_tail(sec_pts, last_x),
            }
        )

    parity_lbl = "超越参考神经网络阈值 (0 dB)" if is_db else "参考神经网络平齐线 (0)"
    refs: list[dict[str, Any]] = [{"value": 0.0, "label": parity_lbl, "role": "baseline"}]
    wb0 = state.get("wb_baseline") or {}
    m0_ref_raw = _split_raw(m0, pri_sp)
    if scoring.is_num(wb0.get("raw_metric")) and m0_ref_raw is not None:
        wb_g = scoring.gain_db(float(wb0["raw_metric"]), m0_ref_raw, direction=m_dir, scale=m_scale)
        if wb_g is not None:
            refs.append({"value": round(wb_g, 4), "label": f"传统白盒 ({wb0.get('name', 'WB0')})", "role": "amber"})

    y_lbl = "相对神经网络增益 ΔNMSE (dB, >0 即超越)" if is_db else "相对神经网络定向增益 (>0 即超越)"
    data: dict[str, Any] = {
        "x": {"label": "纯白盒客观评测完成序次 (eval_seq)", "kind": "index"},
        "y": {"label": y_lbl, "direction": "max", **({"unit": "dB"} if is_db else {})},
        "series": series,
        "attempts": attempts,
        "refs": refs,
    }
    marks = _paradigm_shift_marks(state, records, m0, m_dir=m_dir)
    if marks:
        data["marks"] = marks
    return data


def _nmse_progress_panel(state: Mapping[str, Any]) -> dict[str, Any]:
    m_name, m_dir, m_scale = st.resolved_metric_info(state)
    is_db = _is_db_scale(m_scale)
    done_wb = st.evaluated_whitebox_cands(state)
    m0 = st.baseline_cand(state)

    tri_view = _tri_split_trajectory_view(
        state, done_wb, m0, m_name=m_name, m_dir=m_dir, m_scale=m_scale, use_db=is_db
    )
    dir_view = _per_direction_progress_view(
        state, done_wb, m0, m_name=m_name, m_dir=m_dir, m_scale=m_scale, use_db=is_db
    )
    gain_view = _relative_gain_progress_view(state, done_wb, m0, m_dir=m_dir, m_scale=m_scale)
    raw_view = _tri_split_trajectory_view(
        state, done_wb, m0, m_name=m_name, m_dir=m_dir, m_scale=m_scale, use_db=False
    )

    unit_tag = "dB" if is_db else m_name
    views: list[dict[str, Any]] = [
        {"label": f"三集历史最优线 Train/Valid/Test ({unit_tag})", "data": tri_view},
        {"label": f"各探索方向最优对比 ({unit_tag})", "data": dir_view},
    ]
    if gain_view is not None:
        gain_lbl = "相对神经网络增益 ΔNMSE (dB)" if is_db else "相对神经网络增益"
        views.append({"label": gain_lbl, "data": gain_view})
    if is_db and m_scale != "db":
        views.append({"label": f"原始评测指标尺度 ({m_name})", "data": raw_view})

    return {
        "id": "xai-nmse-progress",
        "type": "progress",
        "title": "纯白盒历史最优解演化轨迹（Valid 无偏选优 · Test 最终验收 · 多方向对比）",
        "place": "charts",
        "span": 2,
        "height": 340,
        "order": 20,
        "data": views[0]["data"],
        "views": views,
    }


# ---------------------------------------------------------------------------
# 4. Dedicated 3-Split Generalization Panel: xai-split-generalization (Grouped + Slope)
# ---------------------------------------------------------------------------


def _ranked_whitebox(done_wb: Sequence[Mapping[str, Any]], *, m_dir: str) -> list[dict[str, Any]]:
    return sorted(
        (dict(c) for c in done_wb),
        key=lambda c: scoring.orient(float(_split_raw(c, "valid") or c["raw_metric"]), m_dir),
        reverse=True,
    )


def _split_grouped_view(
    done_wb: Sequence[Mapping[str, Any]],
    m0: Mapping[str, Any] | None,
    *,
    m_name: str,
    m_dir: str,
    m_scale: str,
) -> dict[str, Any] | None:
    is_db = _is_db_scale(m_scale)
    ranked = _ranked_whitebox(done_wb, m_dir=m_dir)[:5]
    models: list[tuple[str, str, Mapping[str, Any]]] = []
    if isinstance(m0, Mapping) and scoring.is_num(m0.get("raw_metric")):
        models.append(("M000", "M000 (神经网络)", m0))
    for c in ranked:
        cid = str(c["id"])
        tag = st.clean_tag(c.get("change_tag") or c.get("paradigm_family"), fallback=cid, max_len=9)
        models.append((cid, f"{cid} ({tag})", c))

    if not models:
        return None

    active_splits = [
        sp
        for sp in st.SPLIT_NAMES
        if any(_split_plot_val(m_obj, sp, m_scale, use_db=is_db) is not None for _, _, m_obj in models)
    ]
    if len(active_splits) < 2:
        return None

    sp_meta = {
        "train": ("Train (训练集)", "teal"),
        "valid": ("Valid (演化集)", "blue"),
        "test": ("Test (最终验收)", "good"),
    }
    series = [{"label": sp_meta[sp][0], "role": sp_meta[sp][1]} for sp in active_splits]
    groups: list[dict[str, Any]] = []
    for cid, glbl, m_obj in models:
        vals = [_opt_round(_split_plot_val(m_obj, sp, m_scale, use_db=is_db), 4) for sp in active_splits]
        if any(v is not None for v in vals):
            groups.append({"label": glbl, "node": cid, "values": vals})

    if not groups:
        return None
    y_lbl = "各数据集切分 NMSE (dB)" if (is_db and m_dir == "min") else (f"{m_name} (dB)" if is_db else m_name)
    return {
        "y": {"label": y_lbl, "direction": m_dir},
        "series": series,
        "groups": groups,
    }


def _split_slope_view(
    state: Mapping[str, Any],
    done_wb: Sequence[Mapping[str, Any]],
    m0: Mapping[str, Any] | None,
    *,
    champ_id: str,
    m_name: str,
    m_dir: str,
    m_scale: str,
) -> dict[str, Any] | None:
    is_db = _is_db_scale(m_scale)
    ranked = _ranked_whitebox(done_wb, m_dir=m_dir)[:8]
    rows: list[dict[str, Any]] = []

    if isinstance(m0, Mapping):
        m0_va = _split_plot_val(m0, "valid", m_scale, use_db=is_db)
        m0_te = _split_plot_val(m0, "test", m_scale, use_db=is_db)
        if m0_va is not None and m0_te is not None:
            rows.append(
                {
                    "label": "M000 (神经网络)",
                    "node": "M000",
                    "role": "baseline",
                    "from": [0.0, round(m0_va, 4)],
                    "to": [1.0, round(m0_te, 4)],
                }
            )

    for c in ranked:
        cid = str(c["id"])
        va_v = _split_plot_val(c, "valid", m_scale, use_db=is_db)
        te_v = _split_plot_val(c, "test", m_scale, use_db=is_db)
        if va_v is None or te_v is None:
            continue
        did = str(c.get("direction_id") or "")
        role = "primary" if cid == champ_id else _direction_role(state, did)
        rows.append(
            {
                "label": f"{cid} [{did}]" if did else cid,
                "node": cid,
                "role": role,
                "from": [0.0, round(va_v, 4)],
                "to": [1.0, round(te_v, 4)],
            }
        )

    if not rows:
        return None
    y_lbl = "NMSE (dB)" if (is_db and m_dir == "min") else (f"{m_name} (dB)" if is_db else m_name)
    return {
        "diagonal": False,
        "from_label": "Valid (演化选优集)",
        "to_label": "Test (最终验收集)",
        "x": {"label": "数据集切分迁移 (左 0 = Valid 演化集 → 右 1 = Test 最终验收)", "range": [-0.18, 1.18]},
        "y": {"label": y_lbl, "direction": m_dir},
        "rows": rows,
    }


def _split_generalization_panel(state: Mapping[str, Any]) -> dict[str, Any] | None:
    m_name, m_dir, m_scale = st.resolved_metric_info(state)
    done_wb = st.evaluated_whitebox_cands(state)
    m0 = st.baseline_cand(state)
    champ = st.authoritative_champion_cand(state)
    champ_id = str(champ["id"]) if champ else ""

    grp_data = _split_grouped_view(done_wb, m0, m_name=m_name, m_dir=m_dir, m_scale=m_scale)
    slp_data = _split_slope_view(state, done_wb, m0, champ_id=champ_id, m_name=m_name, m_dir=m_dir, m_scale=m_scale)

    views: list[dict[str, Any]] = []
    if grp_data is not None:
        views.append({"label": "Train / Valid / Test 三集分组对比", "type": "grouped", "data": grp_data})
    if slp_data is not None:
        views.append({"label": "Valid → Test 泛化漂移斜率图", "type": "slope", "data": slp_data})

    if not views:
        return None
    panel: dict[str, Any] = {
        "id": "xai-split-generalization",
        "type": views[0]["type"],
        "title": "神经网络过拟合 vs 纯白盒外推泛化检验 (Train / Valid / Test 三集隔离对账)",
        "place": "charts",
        "span": 2,
        "height": 320,
        "order": 25,
        "data": views[0]["data"],
    }
    if len(views) >= 2:
        panel["views"] = views
    return panel


# ---------------------------------------------------------------------------
# 5. Occam's Razor Pareto & AST Structural Novelty: xai-pareto-novelty
# ---------------------------------------------------------------------------


def _split_axis_label(sp_lbl: str, m_name: str, m_dir: str, *, is_db: bool) -> str:
    if is_db and m_dir == "min":
        return f"{sp_lbl} NMSE (dB)"
    return f"{sp_lbl} {m_name} (dB)" if is_db else f"{sp_lbl} {m_name}"


def _pareto_novelty_panel(state: Mapping[str, Any]) -> dict[str, Any] | None:
    done_wb = st.evaluated_whitebox_cands(state)
    if not done_wb:
        return None
    m_name, m_dir, m_scale = st.resolved_metric_info(state)
    is_db = _is_db_scale(m_scale)
    m0 = st.baseline_cand(state)
    auth_sp = _authoritative_split(done_wb, m0)
    sp_lbl = "Test 最终验收" if auth_sp == "test" else "Valid"
    y_lbl = _split_axis_label(sp_lbl, m_name, m_dir, is_db=is_db)

    comp_raw: list[dict[str, Any]] = []
    nov_raw: list[dict[str, Any]] = []
    for c in done_wb:
        cid = str(c["id"])
        yv = _split_plot_val(c, auth_sp, m_scale, use_db=is_db)
        if yv is None:
            yv = _split_plot_val(c, "valid", m_scale, use_db=is_db)
        if yv is None:
            continue
        did = str(c.get("direction_id") or "")
        grp = f"{did} · {_direction_short(state, did)}" if did else "纯白盒候选"
        n_wp = int(c.get("n_white_params") or 0)
        ast_n = int(c.get("ast_nodes") or 40)
        cx = scoring.complexity_index(n_wp, ast_n)
        nov = max(0.0, min(1.0, float(c["ast_novelty"]))) if scoring.is_num(c.get("ast_novelty")) else 0.0
        comp_raw.append({"id": cid, "x": cx, "y": round(yv, 5), "group": grp, "n_wp": n_wp})
        mode_s = str(c.get("mode") or "")
        nov_raw.append({"id": cid, "x": round(nov, 4), "y": round(yv, 5), "group": grp, "mode": mode_s})

    if not comp_raw:
        return None

    comp_front = scoring.pareto_front_ids(comp_raw, x_key="x", y_key="y", x_dir="min", y_dir=m_dir)
    nov_front = scoring.pareto_front_ids(nov_raw, x_key="x", y_key="y", x_dir="max", y_dir=m_dir)

    comp_pts = [
        {
            "id": it["id"],
            "node": it["id"],
            "label": f"{it['id']}({it['n_wp']}常数)" if (it["id"] in comp_front or len(comp_raw) <= 10) else "",
            "x": it["x"],
            "y": it["y"],
            "group": it["group"],
            "front": it["id"] in comp_front,
        }
        for it in comp_raw
    ]
    nov_pts = [
        {
            "id": it["id"],
            "node": it["id"],
            "label": (
                f"{it['id']}[{_MODE_SHORT.get(it['mode'], '白盒')}]"
                if (it["id"] in nov_front or len(nov_raw) <= 10)
                else ""
            ),
            "x": it["x"],
            "y": it["y"],
            "group": it["group"],
            "front": it["id"] in nov_front,
        }
        for it in nov_raw
    ]

    m0_y = _split_plot_val(m0, auth_sp, m_scale, use_db=is_db)
    if m0_y is None:
        m0_y = _split_plot_val(m0, "valid", m_scale, use_db=is_db)
    base_refs = (
        [{"y": round(m0_y, 5), "label": f"神经网络 M000 ({sp_lbl})", "role": "baseline"}] if m0_y is not None else []
    )
    min_nov = round(float(state["cfg"]["min_leap_novelty"]), 3)

    view_comp: dict[str, Any] = {
        "x": {"label": "白盒奥卡姆复杂度指数 (物理常数 + 0.75·log2 AST)", "direction": "min"},
        "y": {"label": y_lbl, "direction": m_dir, **({"unit": "dB"} if is_db else {"metric": m_name})},
        "points": comp_pts,
        **({"refs": base_refs} if base_refs else {}),
    }
    view_nov: dict[str, Any] = {
        "x": {"label": "AST 结构跳出新颖度 (0..1)", "direction": "max"},
        "y": {"label": y_lbl, "direction": m_dir, **({"unit": "dB"} if is_db else {"metric": m_name})},
        "points": nov_pts,
        "refs": [*base_refs, {"x": min_nov, "label": f"跳框门禁 ≥{min_nov:.2f}", "role": "amber"}],
    }

    return {
        "id": "xai-pareto-novelty",
        "type": "scatter",
        "title": "白盒奥卡姆简洁度 Pareto 前沿与 AST 结构跳出度检验",
        "place": "charts",
        "span": 1,
        "height": 330,
        "order": 30,
        "data": view_comp,
        "views": [
            {"label": "精度 × 白盒奥卡姆简洁度 Pareto 前沿", "data": view_comp},
            {"label": "精度 × AST 结构跳出度", "data": view_nov},
        ],
    }


# ---------------------------------------------------------------------------
# 6. Direction Ranking, Diminishing-Returns Stems, & Mode Distribution: xai-attribution
# ---------------------------------------------------------------------------


def _collect_direction_bar_entries(
    state: Mapping[str, Any],
    done_wb: Sequence[Mapping[str, Any]],
    m0: Mapping[str, Any] | None,
    *,
    auth_sp: str,
    m_dir: str,
    m_scale: str,
) -> list[tuple[str, Mapping[str, Any], float, float | None, float | None]]:
    entries: list[tuple[str, Mapping[str, Any], float, float | None, float | None]] = []
    for row in islands.direction_leaderboard(state):
        did = str(row["id"])
        d_done = [c for c in done_wb if str(c.get("direction_id") or "") == did]
        if not d_done:
            continue
        best_c = max(d_done, key=lambda c: scoring.orient(float(_split_raw(c, "valid") or c["raw_metric"]), m_dir))
        raw_opt = _split_raw(best_c, auth_sp)
        use_sp = auth_sp if raw_opt is not None else "valid"
        raw_v = float(raw_opt if raw_opt is not None else (_split_raw(best_c, "valid") or best_c["raw_metric"]))
        db_v = _split_db(best_c, use_sp, m_scale)
        g_v = _split_gain_vs_m0(best_c, m0, use_sp, m_dir=m_dir, m_scale=m_scale)
        entries.append((did, best_c, raw_v, db_v, g_v))
    return entries


def _direction_bars_view(
    state: Mapping[str, Any],
    done_wb: Sequence[Mapping[str, Any]],
    m0: Mapping[str, Any] | None,
    *,
    champ_id: str,
    m_name: str,
    m_dir: str,
    m_scale: str,
) -> dict[str, Any] | None:
    """Rank every evaluated direction against M000 using non-negative bar geometry."""
    is_db = _is_db_scale(m_scale)
    auth_sp = _authoritative_split(done_wb, m0)
    sp_lbl = "Test" if auth_sp == "test" else "Valid"
    dirs = state.get("directions") or {}

    dir_entries = _collect_direction_bar_entries(
        state, done_wb, m0, auth_sp=auth_sp, m_dir=m_dir, m_scale=m_scale
    )
    if not dir_entries:
        return None

    m0_raw = _split_raw(m0, auth_sp)
    if m0_raw is None:
        m0_raw = _split_raw(m0, "valid")
    m0_db = scoring.to_db(m0_raw, m_scale) if (m0_raw is not None and is_db) else None

    all_neg_db = (
        is_db
        and m_dir == "min"
        and all(db_v is not None and db_v < -0.05 for _, _, _, db_v, _ in dir_entries)
        and (m0_db is None or m0_db < -0.05)
    )

    rows: list[dict[str, Any]] = []
    for did, best_c, raw_v, db_v, g_v in dir_entries:
        cid = str(best_c["id"])
        d_obj = dirs.get(did) or {}
        ret = " [淘汰]" if d_obj.get("status") == "retired" else ""
        lbl = f"{did} · {_direction_short(state, did)}{ret}"
        role = "primary" if cid == champ_id else _direction_role(state, did)

        if all_neg_db and db_v is not None:
            b_val = round(-db_v, 3)
            d_txt = f"NMSE {db_v:.2f}dB ({g_v:+.2f}dB)" if g_v is not None else f"NMSE {db_v:.2f}dB"
        elif is_db and m_dir == "max" and db_v is not None and db_v >= 0.0:
            b_val = round(db_v, 3)
            d_txt = f"{g_v:+.2f}dB vs M000" if g_v is not None else f"{db_v:.2f}dB"
        else:
            lin_v = raw_v if raw_v >= 0.0 else (10.0 ** (db_v / 10.0) if db_v is not None else abs(raw_v))
            b_val = round(lin_v, 6)
            d_txt = _fmt_signed(g_v, is_db=is_db) if g_v is not None else _fmt_num(raw_v, 4)

        row_item: dict[str, Any] = {"label": lbl, "value": b_val, "role": role, "node": cid}
        if d_txt and d_txt != "—":
            row_item["delta"] = {
                "text": d_txt,
                "role": "good" if (g_v is not None and g_v >= 0.0) else ("amber" if g_v is not None else "dim"),
            }
        rows.append(row_item)

    if all_neg_db:
        bar_dir = "max"
        x_lbl = f"{sp_lbl} 重建信噪保真度 -NMSE (dB, 越大越好)"
        base_num = round(-m0_db, 3) if (m0_db is not None and m0_db < 0.0) else None
        base_lbl = f"神经网络 M000 ({m0_db:.2f} dB)" if m0_db is not None else "M000"
    elif is_db and m_dir == "max":
        bar_dir = "max"
        x_lbl = f"{sp_lbl} {m_name} (dB)"
        base_num = round(m0_db, 3) if (m0_db is not None and m0_db >= 0.0) else None
        base_lbl = "神经网络 M000"
    else:
        bar_dir = m_dir
        x_lbl = f"{sp_lbl} 线性 {m_name}"
        base_num = round(m0_raw, 6) if (m0_raw is not None and m0_raw >= 0.0) else None
        base_lbl = "神经网络 M000"

    data: dict[str, Any] = {
        "direction": bar_dir,
        "sort": True,
        "x": {"label": x_lbl, "direction": bar_dir},
        "rows": rows,
    }
    if base_num is not None:
        data["baseline"] = base_num
        data["baseline_label"] = base_lbl
    return data


def _transition_stems_view(
    state: Mapping[str, Any],
    done_wb: Sequence[Mapping[str, Any]],
    m0: Mapping[str, Any] | None,
    *,
    champ_id: str,
    m_name: str,
    m_dir: str,
    m_scale: str,
) -> dict[str, Any] | None:
    if not done_wb:
        return None
    is_db = _is_db_scale(m_scale)
    auth_sp = _authoritative_split(done_wb, m0)
    sp_lbl = "Test" if auth_sp == "test" else "Valid"
    cands = state.get("candidates") or {}

    def y_of(c_obj: Mapping[str, Any] | None) -> float | None:
        v = _split_plot_val(c_obj, auth_sp, m_scale, use_db=is_db)
        return v if v is not None else _split_plot_val(c_obj, "valid", m_scale, use_db=is_db)

    m0_y = y_of(m0)
    rows: list[dict[str, Any]] = []
    for c in done_wb:
        cid = str(c["id"])
        to_y = y_of(c)
        if to_y is None:
            continue
        mode = str(c.get("mode") or "genesis")
        did = str(c.get("direction_id") or "")
        p_id = str(c.get("parent") or c.get("logical_parent") or c.get("git_parent") or "M000")
        from_y = m0_y if p_id == "M000" else (y_of(cands.get(p_id)) if p_id in cands else m0_y)

        if from_y is None:
            rows.append(
                {
                    "x": cid,
                    "from": None,
                    "to": round(to_y, 4),
                    "kind": "root",
                    "role": _direction_role(state, did),
                    "node": cid,
                }
            )
        else:
            improved = scoring.is_better(to_y, from_y, direction=m_dir)
            entry: dict[str, Any] = {
                "x": cid,
                "from": round(from_y, 4),
                "to": round(to_y, 4),
                "kind": "good" if improved else "bad",
                "node": cid,
            }
            if improved and (cid == champ_id or mode in ("paradigm_leap", "synthesis")) and len(done_wb) <= 24:
                entry["label"] = f"{cid}[{_MODE_SHORT.get(mode, '跃迁')}]"
            rows.append(entry)

    if not rows:
        return None
    y_lbl = _split_axis_label(sp_lbl, m_name, m_dir, is_db=is_db)
    return {
        "x": {"label": "白盒候选演化序列 (父节点/基线 → 子节点)"},
        "y": {"label": y_lbl, "direction": m_dir},
        "rows": rows,
    }


def _mode_distribution_view(
    done_wb: Sequence[Mapping[str, Any]],
    m0: Mapping[str, Any] | None,
    *,
    m_name: str,
    m_dir: str,
    m_scale: str,
) -> dict[str, Any] | None:
    is_db = _is_db_scale(m_scale)
    auth_sp = _authoritative_split(done_wb, m0)
    has_m0_ref = _split_raw(m0, auth_sp) is not None or _split_raw(m0, "valid") is not None

    groups: list[dict[str, Any]] = []
    for mode in _MODE_ORDER:
        vals: list[float] = []
        for c in done_wb:
            if str(c.get("mode") or "genesis") != mode:
                continue
            if has_m0_ref:
                gv = _split_gain_vs_m0(c, m0, auth_sp, m_dir=m_dir, m_scale=m_scale)
                if gv is None:
                    gv = _split_gain_vs_m0(c, m0, "valid", m_dir=m_dir, m_scale=m_scale)
                if gv is not None:
                    vals.append(round(gv, 4))
            else:
                yv = _split_plot_val(c, auth_sp, m_scale, use_db=is_db)
                if yv is None:
                    yv = _split_plot_val(c, "valid", m_scale, use_db=is_db)
                if yv is not None:
                    vals.append(round(yv, 4))
        if vals:
            lbl = st.MODE_LABELS.get(mode, mode).split("(", 1)[0]
            groups.append({"label": f"{lbl} (N={len(vals)})", "role": _MODE_ROLES.get(mode, "blue"), "values": vals})

    if len(groups) < 2:
        return None
    dist_mode = "box" if all(len(g["values"]) >= 3 for g in groups) else "strip"
    if has_m0_ref:
        y_lbl = "相对神经网络增益 ΔNMSE (dB)" if is_db else "相对神经网络增益"
        y_dir = "max"
    else:
        y_lbl = "NMSE (dB)" if (is_db and m_dir == "min") else m_name
        y_dir = m_dir
    return {
        "mode": dist_mode,
        "x": {"label": "四类探索算子模式"},
        "y": {"label": y_lbl, "direction": y_dir},
        "groups": groups,
    }


def _attribution_panel(state: Mapping[str, Any]) -> dict[str, Any] | None:
    done_wb = st.evaluated_whitebox_cands(state)
    if not done_wb:
        return None
    m_name, m_dir, m_scale = st.resolved_metric_info(state)
    m0 = st.baseline_cand(state)
    champ = st.authoritative_champion_cand(state)
    champ_id = str(champ["id"]) if champ else ""

    bars_v = _direction_bars_view(state, done_wb, m0, champ_id=champ_id, m_name=m_name, m_dir=m_dir, m_scale=m_scale)
    stems_v = _transition_stems_view(state, done_wb, m0, champ_id=champ_id, m_name=m_name, m_dir=m_dir, m_scale=m_scale)
    dist_v = _mode_distribution_view(done_wb, m0, m_name=m_name, m_dir=m_dir, m_scale=m_scale)

    views: list[dict[str, Any]] = []
    if bars_v is not None:
        views.append({"label": "各正交方向最优精度对比", "type": "bars", "data": bars_v})
    if stems_v is not None:
        views.append({"label": "单步跃迁与局部收益递减诊断", "type": "stems", "data": stems_v})
    if dist_v is not None:
        views.append({"label": "探索模式收益分布", "type": "distribution", "data": dist_v})

    if not views:
        return None
    panel: dict[str, Any] = {
        "id": "xai-attribution",
        "type": views[0]["type"],
        "title": "正交数学方向精度排行 · 单步跃迁幅度与跳框收益归因",
        "place": "charts",
        "span": 1,
        "height": 330,
        "order": 40,
        "data": views[0]["data"],
    }
    if len(views) >= 2:
        panel["views"] = views
    return panel


# ---------------------------------------------------------------------------
# 7. Mathematical Operator X-Ray & Regime Slice Heatmap: xai-operator-heatmap
# ---------------------------------------------------------------------------


def _aux_sort_key(col: str) -> tuple[str, float, str]:
    match = _NUM_SORT_RE.search(col)
    if match:
        prefix = col[: match.start()].rstrip("_=- ")
        return (prefix, float(match.group(0)), col)
    return (col, 0.0, col)


def _extract_cand_aux(cand: Mapping[str, Any], m_name: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for key in ("aux_metrics", "auxiliary_metrics", "slice_metrics", "regime_metrics"):
        sub = cand.get(key)
        if isinstance(sub, Mapping):
            for k, v in sub.items():
                ks = str(k).strip()
                if ks and ks != m_name and ks not in _AUX_SKIP_KEYS and scoring.is_num(v):
                    out[ks] = float(v)
    return out


def _aux_metrics_heatmap_view(
    ranked_wb: Sequence[Mapping[str, Any]],
    m0: Mapping[str, Any] | None,
    *,
    m_name: str,
    m_dir: str,
) -> dict[str, Any] | None:
    pool: list[Mapping[str, Any]] = []
    if isinstance(m0, Mapping) and scoring.is_num(m0.get("raw_metric")):
        pool.append(m0)
    pool.extend(ranked_wb[:14])

    per_cand = [(c, _extract_cand_aux(c, m_name)) for c in pool]
    col_counts: dict[str, int] = {}
    for _, aux in per_cand:
        for k in aux:
            col_counts[k] = col_counts.get(k, 0) + 1

    common_cols = sorted((k for k, cnt in col_counts.items() if cnt >= 2), key=_aux_sort_key)[:12]
    if not common_cols:
        return None

    rows: list[str] = []
    row_nodes: list[str] = []
    values: list[list[float | None]] = []
    for c, aux in per_cand:
        if not any(col in aux for col in common_cols):
            continue
        cid = str(c["id"])
        lbl = (
            "M000 · 神经网络基线"
            if cid == "M000"
            else f"{cid} · {st.clean_tag(c.get('change_tag') or c.get('paradigm_family'), fallback=cid, max_len=10)}"
        )
        rows.append(lbl)
        row_nodes.append(cid)
        values.append([round(aux[col], 4) if col in aux else None for col in common_cols])

    if len(rows) < 2:
        return None
    return {
        "rows": rows,
        "row_nodes": row_nodes,
        "columns": common_cols,
        "values": values,
        "direction": m_dir,
        "annotate": True,
        "color_label": "分场景/信噪比切片实测指标",
    }


def _split_matrix_heatmap_view(
    ranked_wb: Sequence[Mapping[str, Any]],
    m0: Mapping[str, Any] | None,
    *,
    m_dir: str,
    m_scale: str,
) -> dict[str, Any] | None:
    is_db = _is_db_scale(m_scale)
    pool: list[Mapping[str, Any]] = []
    if isinstance(m0, Mapping) and scoring.is_num(m0.get("raw_metric")):
        pool.append(m0)
    pool.extend(ranked_wb[:14])

    active_splits = [
        sp for sp in st.SPLIT_NAMES if any(_split_plot_val(c, sp, m_scale, use_db=is_db) is not None for c in pool)
    ]
    if len(active_splits) < 2 or len(pool) < 2:
        return None

    col_names = {"train": "Train (训练集)", "valid": "Valid (演化集)", "test": "Test (最终验收)"}
    rows: list[str] = []
    row_nodes: list[str] = []
    values: list[list[float | None]] = []
    for c in pool:
        cid = str(c["id"])
        lbl = (
            "M000 · 神经网络基线"
            if cid == "M000"
            else f"{cid} · {st.clean_tag(c.get('change_tag') or c.get('paradigm_family'), fallback=cid, max_len=10)}"
        )
        rows.append(lbl)
        row_nodes.append(cid)
        values.append([_opt_round(_split_plot_val(c, sp, m_scale, use_db=is_db), 3) for sp in active_splits])

    return {
        "rows": rows,
        "row_nodes": row_nodes,
        "columns": [col_names[sp] for sp in active_splits],
        "values": values,
        "direction": m_dir,
        "annotate": True,
        "color_label": "三集精度对比 (dB)" if is_db else "三集精度对比",
    }


def _operator_heatmap_panel(state: Mapping[str, Any]) -> dict[str, Any] | None:
    done_wb = st.evaluated_whitebox_cands(state)
    if len(done_wb) < 2:
        return None
    m_name, m_dir, m_scale = st.resolved_metric_info(state)
    m0 = st.baseline_cand(state)
    ranked = _ranked_whitebox(done_wb, m_dir=m_dir)
    top_wb = ranked[:16]

    op_rows = [
        f"{c['id']} · "
        + st.clean_tag(
            c.get("change_tag") or c.get("paradigm_family"),
            fallback=str(c.get("direction_id") or c["id"]),
            max_len=10,
        )
        for c in top_wb
    ]
    op_nodes = [str(c["id"]) for c in top_wb]
    op_cols = [_concise_op_col(ax) for ax in st.OPERATOR_AXES]
    op_vals = [[_operator_vector(c)[ax] for ax in st.OPERATOR_AXES] for c in top_wb]

    op_data: dict[str, Any] = {
        "rows": op_rows,
        "row_nodes": op_nodes,
        "columns": op_cols,
        "values": op_vals,
        "vrange": [0.0, 1.0],
        "direction": "max",
        "annotate": True,
        "color_label": "数学算子机理激活强度 (0..1)",
    }

    views: list[dict[str, Any]] = [{"label": "7维数学算子机理强度谱", "data": op_data}]
    aux_data = _aux_metrics_heatmap_view(ranked, m0, m_name=m_name, m_dir=m_dir)
    if aux_data is not None:
        views.append({"label": "分场景/切片精度矩阵 (Aux Metrics)", "data": aux_data})
    split_mat = _split_matrix_heatmap_view(ranked, m0, m_dir=m_dir, m_scale=m_scale)
    if split_mat is not None:
        views.append({"label": "Top 候选 × Train/Valid/Test 矩阵", "data": split_mat})

    panel: dict[str, Any] = {
        "id": "xai-operator-heatmap",
        "type": "heatmap",
        "title": "领跑纯白盒算法 × 7维数学算子机理强度与多场景切片归因矩阵",
        "place": "charts",
        "span": 2,
        "height": 340,
        "order": 50,
        "data": op_data,
    }
    if len(views) >= 2:
        panel["views"] = views
    return panel


# ---------------------------------------------------------------------------
# 8. Overview Academic Knowledge Cards: xai-strategic-review & xai-problem-anatomy
# ---------------------------------------------------------------------------


def _strategic_fallback_markdown(state: Mapping[str, Any]) -> str:
    cfg = state["cfg"]
    act_dirs = islands.active_directions(state)
    ret_dirs = islands.retired_directions(state)
    taboos = list(state.get("taboo_approaches") or ())
    elites_n = len(state.get("map_elites") or {})
    critic_n = len(state.get("critic_runs") or ())

    lines = [
        "### 防局部最优跳框机制与禁忌盆地台账",
        (
            f"- **硬防微调门禁**：单节点 `deepen` 上限 `{cfg['max_deepen_streak']}` 代 · "
            f"方向停滞容忍 `{cfg['stagnation_patience']}` 轮 · "
            f"跳框最低 AST 新颖度 `≥ {cfg['min_leap_novelty']:.2f}`"
        ),
        (
            f"- **生态位发散态势**：活跃正交方向 **{len(act_dirs)}** 个 · "
            f"已淘汰局部最优方向 **{len(ret_dirs)}** 个 · "
            f"MAP-Elites 占领结构格 **{elites_n}** 个 · Critic 审视 **{critic_n}** 轮"
        ),
    ]

    if taboos:
        lines.extend(["", "#### 已封禁局部最优结构盆地 (`taboo_approaches`)"])
        for item in taboos[-8:]:
            if not isinstance(item, Mapping):
                continue
            fam = str(item.get("family") or "unknown")
            src = str(item.get("cand_id") or item.get("direction_id") or "—")
            ceil = (
                _fmt_db(item["ceiling_db"])
                if scoring.is_num(item.get("ceiling_db"))
                else _fmt_num(item.get("ceiling_metric"))
            )
            reason = str(item.get("reason") or "渐近收益递减，已强制封禁局部微调")
            lines.append(f"- **`{fam}`** (源自 `{src}` · 精度天花板 `{ceil}`)：{reason}")
    elif ret_dirs:
        lines.extend(["", "#### 已淘汰停滞方向"])
        lines.extend(
            f"- **`{d['id']}` {d['title']}**：{d.get('retire_reason') or '连续停滞触发淘汰重开'}"
            for d in ret_dirs[-6:]
        )
    else:
        lines.extend(
            [
                "",
                "> 当前各正交数学方向处于发散冲顶期；一旦某结构盆地连续无显著 dB 突破，"
                "Critic 将自动封禁该局部最优并开辟正交新方向。",
            ]
        )

    notes = list(state.get("notes") or ())
    if notes:
        lines.extend(["", "#### 研究员在线指导 (`grove_note`)"])
        lines.extend(f"- {_clip(n, 140)}" for n in notes[-4:])
    return "\n".join(lines)


def _strategic_review_panel(ctx: ContextProtocol) -> dict[str, Any]:
    review_path = Path(ctx.paths.work_dir) / "commons" / "strategic_review.md"
    file_md = _read_doc_excerpt(review_path)
    live_md = _strategic_fallback_markdown(ctx.state)

    panel: dict[str, Any] = {
        "id": "xai-strategic-review",
        "type": "markdown",
        "title": "Critic 瓶颈审视 · 局部最优禁忌表与新方向挖掘",
        "place": "overview",
        "span": 1,
        "order": 15,
        "data": {"text": file_md or live_md},
    }
    if file_md:
        panel["views"] = [
            {"label": "Critic 瓶颈审视 (strategic_review.md)", "data": {"text": file_md}},
            {"label": "实时禁忌表与防停滞状态", "data": {"text": live_md}},
        ]
    return panel


def _anatomy_fallback_markdown(state: Mapping[str, Any], work_dir: Path) -> str:
    cfg = state["cfg"]
    contract = state.get("contract") or {}
    m_name, m_dir, m_scale = st.resolved_metric_info(state)
    is_db = _is_db_scale(m_scale)
    m0 = st.baseline_cand(state)
    ops_file = work_dir / "commons" / "whitebox_ops.py"

    editable = contract.get("editable_paths") or cfg["editable_paths"] or ["(由 Stage-0 scout 自动锁定算法实现层)"]
    fixed = contract.get("fixed_paths") or cfg["fixed_paths"] or ["(评测脚本与数据加载器只读保护)"]
    hidden = contract.get("hidden_test_paths") or cfg["hidden_test_paths"] or ["(Test 测试集全程物理隔离)"]

    lines = [
        "### 信号物理模型 · 三集隔离契约与参考神经网络误差画像",
        (
            f"- **主评测契约**：`{m_name}` (`direction={m_dir}`, `scale={m_scale}`) "
            "— **Valid 无偏选优，Test 最终权威验收**"
        ),
        f"- **可编辑白盒实现路径**：`{editable}`",
        f"- **只读保护 / 密封测试路径**：`fixed={fixed}` · `hidden_test={hidden}`",
        f"- **共享已验证白盒算子库**：`{ops_file}` ({'已建立' if ops_file.is_file() else '待沉淀'})",
    ]

    if isinstance(m0, Mapping) and scoring.is_num(m0.get("raw_metric")):
        tr_s = _fmt_db(_split_db(m0, "train", m_scale)) if is_db else _fmt_num(_split_raw(m0, "train"))
        va_s = _fmt_db(_split_db(m0, "valid", m_scale)) if is_db else _fmt_num(_split_raw(m0, "valid"))
        te_s = _fmt_db(_split_db(m0, "test", m_scale)) if is_db else _fmt_num(_split_raw(m0, "test"))
        gap = _cand_gen_gap(m0, m_scale)
        gap_s = _fmt_signed(gap, is_db=is_db) if gap is not None else "—"
        nn_p = m0.get("n_neural_params") or contract.get("n_neural_params")
        p_txt = f" · 参数量 `{int(float(nn_p)):,}`" if (scoring.is_num(nn_p) and float(nn_p) > 0) else ""
        lines.extend(
            [
                "",
                "#### 参考神经网络基线 `M000` 三集误差基准",
                f"- **Train / Valid / Test**：`{tr_s}` / `{va_s}` / **`{te_s}`** (泛化差 `{gap_s}`){p_txt}",
            ]
        )
    else:
        lines.extend(["", "> Stage-0 `scout` 正在逆向剖析仓库数据张量物理特征与参考神经网络 `M000` 残差分布…"])
    return "\n".join(lines)


def _problem_anatomy_panel(ctx: ContextProtocol) -> dict[str, Any]:
    work_dir = Path(ctx.paths.work_dir)
    anatomy_path = work_dir / "commons" / "problem_anatomy.md"
    file_md = _read_doc_excerpt(anatomy_path)
    live_md = _anatomy_fallback_markdown(ctx.state, work_dir)

    panel: dict[str, Any] = {
        "id": "xai-problem-anatomy",
        "type": "markdown",
        "title": "问题物理机理与参考神经网络误差解剖 (problem_anatomy.md)",
        "place": "overview",
        "span": 1,
        "order": 16,
        "data": {"text": file_md or live_md},
    }
    if file_md:
        panel["views"] = [
            {"label": "信号与机理逆向解剖 (problem_anatomy.md)", "data": {"text": file_md}},
            {"label": "三集评测契约与 M000 基线档案", "data": {"text": live_md}},
        ]
    return panel


# ---------------------------------------------------------------------------
# 9. Academic Tables (Directions & 3-Split Candidates) + Per-Node Detail Pages
# ---------------------------------------------------------------------------


def _directions_table_panel(state: Mapping[str, Any]) -> dict[str, Any]:
    m_name, m_dir, m_scale = st.resolved_metric_info(state)
    is_db = _is_db_scale(m_scale)
    m0 = st.baseline_cand(state)
    done_wb = st.evaluated_whitebox_cands(state)
    dirs = state.get("directions") or {}

    unit_lbl = "dB" if is_db else m_name
    cols = [
        "方向 ID",
        "正交数学方向",
        "范式族 / 认识论路径",
        "状态",
        "已评/总计(在途)",
        "停滞/跳框",
        "领跑候选",
        f"Valid 最优 ({unit_lbl})",
        f"Test 最终验收 ({unit_lbl})",
        f"ΔTest vs M000 ({'dB' if is_db else 'Δ'})",
    ]
    rows: list[list[Any]] = []
    row_nodes: list[str | None] = []
    any_test = False

    for item in islands.direction_leaderboard(state):
        did = str(item["id"])
        d_obj = dirs.get(did) or {}
        epist = _EPIST_SHORT.get(str(d_obj.get("epistemology") or ""), "正交探索")
        ret_rsn = _clip(item["retire_reason"] or "局部最优", 18)
        status_txt = "活跃探索" if item["status"] == "active" else f"已淘汰 ({ret_rsn})"

        d_done = [c for c in done_wb if str(c.get("direction_id") or "") == did]
        best_c = (
            max(d_done, key=lambda c: scoring.orient(float(_split_raw(c, "valid") or c["raw_metric"]), m_dir))
            if d_done
            else None
        )
        va_v = _opt_round(_split_plot_val(best_c, "valid", m_scale, use_db=is_db), 3 if is_db else 6)
        te_v = _opt_round(_split_plot_val(best_c, "test", m_scale, use_db=is_db), 3 if is_db else 6)
        if te_v is not None:
            any_test = True
        g_sp = "test" if (te_v is not None and _split_raw(m0, "test") is not None) else "valid"
        g_v = _opt_round(_split_gain_vs_m0(best_c, m0, g_sp, m_dir=m_dir, m_scale=m_scale), 3 if is_db else 5)

        rows.append(
            [
                did,
                str(item["title"]),
                f"{item['family']} ({epist})",
                status_txt,
                f"{item['evaluated_n']}/{item['proposed_n']} ({item['inflight_n']})",
                f"停{item['stagnant_streak']} / 跳{item['leap_count']}",
                item["best_cand_id"] or "—",
                va_v,
                te_v,
                g_v,
            ]
        )
        row_nodes.append(item["best_cand_id"])

    hi_col = 8 if any_test else 7
    return {
        "id": "xai-directions-table",
        "type": "table",
        "title": "正交数学方向生态位台账（Valid 无偏选优 · Test 最终验收 · 停滞淘汰追踪）",
        "place": "tables",
        "span": 2,
        "order": 60,
        "data": {
            "columns": cols,
            "rows": rows,
            "row_nodes": row_nodes,
            "highlight": hi_col,
            "direction_col": hi_col,
            "direction": m_dir,
        },
    }


def _cand_table_row(
    cid: str,
    cand: Mapping[str, Any],
    state: Mapping[str, Any],
    m0: Mapping[str, Any] | None,
    *,
    m_dir: str,
    m_scale: str,
) -> list[Any]:
    is_db = _is_db_scale(m_scale)
    is_m0 = cid == "M000"
    did = str(cand.get("direction_id") or "")
    dir_txt = "基线 (参考NN)" if is_m0 else f"{did} · {_direction_short(state, did)}"

    mode = "baseline" if is_m0 else str(cand.get("mode") or "genesis")
    stage = str(cand.get("stage") or ("done" if scoring.is_num(cand.get("raw_metric")) else "proposed"))
    n_state = _cand_node_state(stage)
    mode_lbl = _MODE_SHORT.get(mode, mode)
    if n_state != "done":
        mode_lbl = f"{mode_lbl} [{_cand_stage_info(stage)['label']}]"

    fam = "参考神经网络 (Black-Box Baseline)" if is_m0 else str(cand.get("paradigm_family") or "")
    eq = str(cand.get("equation_summary") or cand.get("change_tag") or cand.get("rationale") or "—")
    eq_cell = _clip(f"[{fam}] {eq}" if (fam and fam not in eq) else eq, 72)

    has_wp = not is_m0 and cand.get("n_white_params") is not None
    n_wp: int | None = int(cand["n_white_params"]) if has_wp else None
    nov = None if is_m0 else _opt_round(cand.get("ast_novelty"), 3)
    raw_va = _opt_round(_split_raw(cand, "valid"), 6)

    ndig = 3 if is_db else 6
    tr_v = _opt_round(_split_plot_val(cand, "train", m_scale, use_db=is_db), ndig)
    va_v = _opt_round(_split_plot_val(cand, "valid", m_scale, use_db=is_db), ndig)
    te_v = _opt_round(_split_plot_val(cand, "test", m_scale, use_db=is_db), ndig)

    if is_m0:
        d_te = 0.0 if te_v is not None else None
    elif te_v is not None and _split_raw(m0, "test") is not None:
        d_te = _opt_round(_split_gain_vs_m0(cand, m0, "test", m_dir=m_dir, m_scale=m_scale), 3 if is_db else 5)
    else:
        d_te = _opt_round(_split_gain_vs_m0(cand, m0, "valid", m_dir=m_dir, m_scale=m_scale), 3 if is_db else 5)

    gap_v = _opt_round(_cand_gen_gap(cand, m_scale), 3 if is_db else 5)
    return [cid, dir_txt, mode_lbl, eq_cell, n_wp, nov, raw_va, tr_v, va_v, te_v, d_te, gap_v]


def _candidates_table_panel(state: Mapping[str, Any]) -> dict[str, Any]:
    m_name, m_dir, m_scale = st.resolved_metric_info(state)
    is_db = _is_db_scale(m_scale)
    cands = state.get("candidates") or {}
    m0 = st.baseline_cand(state)

    ordered_ids: list[str] = []
    if "M000" in cands:
        ordered_ids.append("M000")
    for raw_cid in state.get("cand_order") or ():
        cid = str(raw_cid)
        if cid in cands and cid not in ordered_ids:
            ordered_ids.append(cid)

    rows = [
        _cand_table_row(cid, cands[cid], state, m0, m_dir=m_dir, m_scale=m_scale)
        for cid in ordered_ids
    ]
    any_test = any(r[9] is not None for r in rows)
    hi_col = 9 if any_test else (8 if is_db else 6)
    unit_s = "dB" if is_db else m_name

    cols = [
        "候选 ID",
        "所属方向",
        "探索模式",
        "数学范式与核心闭式方程摘要",
        "物理常数",
        "AST 跳出度",
        f"原始指标 ({m_name})",
        f"Train ({unit_s})",
        f"Valid ({unit_s})",
        f"Test 最终验收 ({unit_s})",
        f"Δ vs M000 ({'dB' if is_db else 'Δ'})",
        "泛化差 (Test-Valid)",
    ]
    return {
        "id": "xai-candidates-table",
        "type": "table",
        "title": "纯白盒候选算法全景台账（Train / Valid / Test 三集分离 · 物理常数 · 闭式方程与泛化差）",
        "place": "tables",
        "span": 2,
        "order": 70,
        "data": {
            "columns": cols,
            "rows": rows,
            "row_nodes": ordered_ids,
            "highlight": hi_col,
            "direction_col": hi_col,
            "direction": m_dir,
        },
    }


def _const_val_and_meaning(entry: Mapping[str, Any]) -> tuple[str, str]:
    raw_v = entry.get("value")
    val = _fmt_num(raw_v, 6) if scoring.is_num(raw_v) else str(raw_v or "—")
    meaning = str(
        entry.get("meaning") or entry.get("physical_meaning") or entry.get("description") or "显式标定物理常数"
    )
    return val, meaning


def _parse_physical_constants(raw_consts: Any) -> list[tuple[str, str, str]]:
    """Normalize ``physical_constants`` (list of mappings or name->val/mapping dict) into table tuples."""
    out: list[tuple[str, str, str]] = []
    if isinstance(raw_consts, Sequence) and not isinstance(raw_consts, (str, bytes)):
        for idx, item in enumerate(raw_consts, start=1):
            if isinstance(item, Mapping):
                name = str(item.get("name") or item.get("symbol") or f"c_{idx}")
                val, meaning = _const_val_and_meaning(item)
                out.append((name, val, meaning))
            else:
                out.append((f"c_{idx}", str(item), "显式标定物理常数"))
    elif isinstance(raw_consts, Mapping):
        for k, v in raw_consts.items():
            if isinstance(v, Mapping):
                val, meaning = _const_val_and_meaning(v)
                out.append((str(k), val, meaning))
            else:
                val = _fmt_num(v, 6) if scoring.is_num(v) else str(v)
                out.append((str(k), val, "训练集闭式/解析标定物理常数"))
    return out


def _fmt_split_stat(val: float | None, *, is_db: bool, empty: str) -> str:
    if val is None:
        return empty
    return _fmt_db(val) if is_db else _fmt_num(val, 5)


def _node_stats_card(
    cid: str,
    cand: Mapping[str, Any],
    m0: Mapping[str, Any] | None,
    *,
    m_name: str,
    m_dir: str,
    m_scale: str,
) -> dict[str, Any]:
    is_db = _is_db_scale(m_scale)
    is_m0 = cid == "M000"
    te_v = _split_db(cand, "test", m_scale) if is_db else _split_raw(cand, "test")
    va_v = _split_db(cand, "valid", m_scale) if is_db else _split_raw(cand, "valid")
    tr_v = _split_db(cand, "train", m_scale) if is_db else _split_raw(cand, "train")
    g_te = None if is_m0 else _split_gain_vs_m0(cand, m0, "test", m_dir=m_dir, m_scale=m_scale)
    g_va = None if is_m0 else _split_gain_vs_m0(cand, m0, "valid", m_dir=m_dir, m_scale=m_scale)
    gap = _cand_gen_gap(cand, m_scale)

    te_disp = _fmt_split_stat(te_v, is_db=is_db, empty="待测/未划分")
    va_disp = _fmt_split_stat(va_v, is_db=is_db, empty="待测")
    tr_disp = _fmt_split_stat(tr_v, is_db=is_db, empty="—")

    if is_m0:
        nn_p = cand.get("n_neural_params")
        comp_val = f"{int(float(nn_p)):,} 参数" if (scoring.is_num(nn_p) and float(nn_p) > 0) else "黑盒神经网络"
        comp_sub = "参考深度学习基线 (Reference NN)"
    else:
        n_wp = int(cand.get("n_white_params") or 0)
        ast_n = int(cand.get("ast_nodes") or 0)
        nov = f"{float(cand['ast_novelty']):.2f}" if scoring.is_num(cand.get("ast_novelty")) else "—"
        comp_val = f"{n_wp} 个物理常数"
        comp_sub = f"AST 跳出度 {nov}" + (f" · AST {ast_n} 节点" if ast_n > 0 else "")

    return {
        "id": f"node-stats-{cid}",
        "type": "stats",
        "title": f"{cid} 三集精度与奥卡姆复杂度核验",
        "span": 2,
        "data": {
            "items": [
                {
                    "id": "test_final",
                    "caption": f"Test 最终验收 ({m_name})",
                    "value": te_disp,
                    "compare": "参考神经网络基准" if is_m0 else f"相对 M000: {_fmt_signed(g_te, is_db=is_db)}",
                },
                {
                    "id": "valid_sel",
                    "caption": f"Valid 演化选优 ({m_name})",
                    "value": va_disp,
                    "compare": f"Raw={_fmt_num(_split_raw(cand, 'valid'), 6)}"
                    + ("" if is_m0 else f" · ΔM000={_fmt_signed(g_va, is_db=is_db)}"),
                },
                {
                    "id": "train_gap",
                    "caption": "Train 拟合与泛化漂移",
                    "value": tr_disp,
                    "compare": f"泛化差 (Test-Valid): {_fmt_signed(gap, is_db=is_db)}",
                },
                {
                    "id": "complexity",
                    "caption": "参数规模与结构新颖度",
                    "value": comp_val,
                    "compare": comp_sub,
                },
            ]
        },
    }


def _node_operator_bars(cid: str, cand: Mapping[str, Any]) -> dict[str, Any]:
    op_vec = _operator_vector(cand)
    rows = [
        {
            "label": st.OPERATOR_LABELS.get(ax, ax),
            "value": round(op_vec[ax], 3),
            "role": "primary" if op_vec[ax] >= 0.5 else ("blue" if op_vec[ax] >= 0.2 else "dim"),
        }
        for ax in st.OPERATOR_AXES
    ]
    return {
        "id": f"node-ops-{cid}",
        "type": "bars",
        "title": f"{cid} 7维纯白盒数学算子机理强度谱 (0..1)",
        "span": 1,
        "data": {
            "direction": "max",
            "sort": False,
            "domain": [0.0, 1.0],
            "dec": 2,
            "x": {"label": "算子机理构成权重 (0..1)", "direction": "max"},
            "rows": rows,
        },
    }


def _node_split_grouped(
    cid: str,
    cand: Mapping[str, Any],
    m0: Mapping[str, Any] | None,
    *,
    m_name: str,
    m_dir: str,
    m_scale: str,
) -> dict[str, Any] | None:
    if cid == "M000":
        return None
    is_db = _is_db_scale(m_scale)
    active_sps = [
        sp
        for sp in st.SPLIT_NAMES
        if _split_plot_val(cand, sp, m_scale, use_db=is_db) is not None
        or _split_plot_val(m0, sp, m_scale, use_db=is_db) is not None
    ]
    if not active_sps:
        return None
    c_vals = [_opt_round(_split_plot_val(cand, sp, m_scale, use_db=is_db), 4) for sp in active_sps]
    if not any(v is not None for v in c_vals):
        return None

    sp_names = {"train": "Train (训练)", "valid": "Valid (演化)", "test": "Test (最终验收)"}
    sp_roles = {"train": "teal", "valid": "blue", "test": "good"}
    groups: list[dict[str, Any]] = []
    if isinstance(m0, Mapping) and scoring.is_num(m0.get("raw_metric")):
        m0_vals = [_opt_round(_split_plot_val(m0, sp, m_scale, use_db=is_db), 4) for sp in active_sps]
        if any(v is not None for v in m0_vals):
            groups.append({"label": "M000 (参考神经网络)", "values": m0_vals})
    groups.append({"label": f"{cid} (纯白盒)", "values": c_vals})

    return {
        "id": f"node-splits-{cid}",
        "type": "grouped",
        "title": f"{cid} vs M000 三集 (Train / Valid / Test) 精度对账",
        "span": 1,
        "data": {
            "y": {"label": "NMSE (dB)" if (is_db and m_dir == "min") else m_name, "direction": m_dir},
            "series": [{"label": sp_names[sp], "role": sp_roles[sp]} for sp in active_sps],
            "groups": groups,
        },
    }


def _node_markdown_card(
    cid: str,
    cand: Mapping[str, Any],
    state: Mapping[str, Any],
    m0: Mapping[str, Any] | None,
    *,
    m_name: str,
    m_dir: str,
    m_scale: str,
) -> dict[str, Any]:
    is_db = _is_db_scale(m_scale)
    is_m0 = cid == "M000"
    did = str(cand.get("direction_id") or "")
    mode = "baseline" if is_m0 else str(cand.get("mode") or "genesis")
    fam = "参考黑盒神经网络" if is_m0 else str(cand.get("paradigm_family") or "纯白盒解析算子")
    tag = str(cand.get("change_tag") or cand.get("title") or cid)
    eq = str(cand.get("equation_summary") or "（待提交或为黑盒神经网络基线）")

    lines = [
        f"### `{cid}` · {tag}",
        (
            f"- **探索方向**：`{did or 'baseline'}` ({_direction_short(state, did)}) · "
            f"**模式**：`{st.MODE_LABELS.get(mode, mode)}` · **算子范式族**：`{fam}`"
        ),
        f"- **父节点 / 借鉴源**：`parent={cand.get('parent') or cand.get('git_parent') or 'HEAD'}`"
        + (f" · `inspired_by={cand['inspired_by']}`" if cand.get("inspired_by") else ""),
        "",
        "#### 闭式数学方程与算法结构摘要 (`equation_summary`)",
        f"```text\n{eq}\n```",
        "",
        "#### Train / Valid / Test 三集定量对账表",
        f"| 数据集切分 | `{cid}` 原始 `{m_name}` | `{cid}` 学术 dB | `M000` 基线 dB | 相对 `M000` 增益 |",
        "|---|---:|---:|---:|---:|",
    ]
    split_rows = (
        ("train", "Train (训练集)"),
        ("valid", "Valid (无偏选优集)"),
        ("test", "**Test (最终权威验收)**"),
    )
    for sp, sp_zh in split_rows:
        r_v = _fmt_num(_split_raw(cand, sp), 6)
        d_v = _fmt_db(_split_db(cand, sp, m_scale)) if is_db else "—"
        m_v = _fmt_db(_split_db(m0, sp, m_scale)) if is_db else _fmt_num(_split_raw(m0, sp), 6)
        raw_g = _split_gain_vs_m0(cand, m0, sp, m_dir=m_dir, m_scale=m_scale)
        g_v = "0.00 dB" if is_m0 else _fmt_signed(raw_g, is_db=is_db)
        lines.append(f"| {sp_zh} | `{r_v}` | `{d_v}` | `{m_v}` | **{g_v}** |")

    if not is_m0:
        consts = _parse_physical_constants(cand.get("physical_constants"))
        lines.extend(["", "#### 显式命名物理常数表 (`physical_constants`)"])
        if consts:
            lines.extend(["| 常数名称 / 符号 | 标定数值 (仅由 `train` 拟合) | 物理与统计含义 |", "|---|---:|---|"])
            for c_name, c_val, c_mean in consts[:32]:
                safe_n = c_name.replace("|", "/")
                safe_v = c_val.replace("|", "/")
                safe_m = c_mean.replace("|", "/")
                lines.append(f"| `{safe_n}` | `{safe_v}` | {safe_m} |")
        else:
            lines.append("> **零可调常数纯闭式解 (`0` explicit constants)** — 完全由输入信号统计量与解析算子直接求解。")

    rationale = str(cand.get("mechanism_rationale") or cand.get("rationale") or "").strip()
    if rationale:
        lines.extend(["", "#### 物理机理推导与派发依据", rationale])

    refs = [str(r) for r in (cand.get("inspired_references") or ()) if str(r).strip()]
    if refs:
        lines.extend(["", "#### 参考文献与理论来源", *[f"- {r}" for r in refs[:8]]])

    diag_parts = [
        f"**{lbl}**: `{cand[key]}`"
        for key, lbl in (
            ("gate_error", "门禁拦截诊断"),
            ("last_error", "最近执行错误"),
            ("gate_rejections", "门禁打回重写次数"),
            ("avoid_ids", "强制规避的旧局部最优节点"),
        )
        if cand.get(key)
    ]
    if diag_parts:
        lines.extend(["", "#### 门禁审计与自愈诊断记录", *[f"- {p}" for p in diag_parts]])

    return {
        "id": f"node-detail-{cid}",
        "type": "markdown",
        "title": f"{cid} 闭式数学方程 · 物理常数释义与门禁档案",
        "span": 2,
        "data": {"text": "\n".join(lines)},
    }


def build_node_panels(state: Mapping[str, Any], cid: str) -> list[dict[str, Any]]:
    """Build per-candidate detail panels for ``ctx.publish_node(cid, ...)``."""
    m_name, m_dir, m_scale = st.resolved_metric_info(state)
    cands = state.get("candidates") or {}
    m0 = st.baseline_cand(state)
    cand = cands.get(cid) or {"id": cid, "mode": "baseline" if cid == "M000" else "genesis", "stage": "pending"}

    split_grp = _node_split_grouped(cid, cand, m0, m_name=m_name, m_dir=m_dir, m_scale=m_scale)
    op_bars = _node_operator_bars(cid, cand)
    if split_grp is None:
        op_bars = {**op_bars, "span": 2}

    panels: list[dict[str, Any]] = [_node_stats_card(cid, cand, m0, m_name=m_name, m_dir=m_dir, m_scale=m_scale)]
    if cid != "M000" or cand.get("operator_profile"):
        panels.append(op_bars)
    if split_grp is not None:
        panels.append(split_grp)
    panels.append(_node_markdown_card(cid, cand, state, m0, m_name=m_name, m_dir=m_dir, m_scale=m_scale))
    return panels


# ---------------------------------------------------------------------------
# 10. Public Entrypoint: publish_all(ctx)
# ---------------------------------------------------------------------------


def build_panels(ctx: ContextProtocol) -> list[dict[str, Any]]:
    """Assemble all run-level overview, process-canvas, chart, and table panels for XAI."""
    state = ctx.state
    panels: list[dict[str, Any]] = [
        _stats_panel(state),
        _graph_panel(state),
        _strategic_review_panel(ctx),
        _problem_anatomy_panel(ctx),
        _nmse_progress_panel(state),
    ]
    opt_candidates = (
        _split_generalization_panel(state),
        _pareto_novelty_panel(state),
        _attribution_panel(state),
        _operator_heatmap_panel(state),
    )
    panels.extend(opt_p for opt_p in opt_candidates if opt_p is not None)
    panels.extend([_directions_table_panel(state), _candidates_table_panel(state)])
    return panels


def publish_all(ctx: ContextProtocol) -> list[dict[str, Any]]:
    """Build and publish all run-level XAI panels plus per-candidate node detail pages."""
    state = ctx.state
    panels = build_panels(ctx)
    _issues = ctx.publish(panels)

    pub_node = getattr(ctx, "publish_node", None)
    if callable(pub_node):
        seen: set[str] = set()
        for raw_cid in ("M000", *(state.get("cand_order") or ())):
            cid = str(raw_cid).strip()
            if not cid or cid in seen:
                continue
            seen.add(cid)
            pub_node(cid, build_node_panels(state, cid))

    return panels


__all__ = ["DIRECTION_PALETTE", "build_node_panels", "build_panels", "publish_all"]
