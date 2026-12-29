"""Compute deterministic multi-island milestone statistics, dual-baseline status, and data-driven Next-Step Judgment."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any


def _fmt(val: Any, digits: int = 4) -> str:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return f"{float(val):.{digits}g}"
    return "n/a"


def _scan_lab_assets(work_dir: Path) -> dict[str, list[str]]:
    lab = work_dir / "lab"
    out: dict[str, list[str]] = {"datasets": [], "tools": [], "proxies": [], "notes": [], "commons_bundles": []}
    for key in ("datasets", "tools", "proxies", "notes"):
        sub = lab / key
        if sub.is_dir():
            out[key] = sorted(p.name for p in sub.iterdir() if not p.name.startswith("."))
    b_sub = work_dir / "commons" / "bundles"
    if b_sub.is_dir():
        out["commons_bundles"] = sorted(p.name for p in b_sub.iterdir() if p.is_dir() and not p.name.startswith("."))
    return out


def _derive_next_judgment(snap: dict[str, Any]) -> tuple[str, list[str]]:
    """Provide evidence for the next decision without allocating the simulation budget."""
    sim_n = int(snap.get("simulated_count") or 0)
    best = snap.get("best_model") or {}
    proxies = snap.get("proxies") or []
    cases = snap.get("case_shares") or []
    invs = snap.get("inversions") or []
    wb = snap.get("wb_baseline") or {}
    notes = [f"已完成 {sim_n} 个方案的全量仿真。"]
    suggestions: list[str] = []
    if best:
        notes.append(f"当前实测最优为 `{best['id']}`，增益 {_fmt(best.get('sim_gain'))}。")
    if wb.get("ready") and not snap.get("beats_wb_baseline", True):
        suggestions.append(f"对照白盒基线 `{wb.get('name')}` 的分场景结果，定位增益差距来自哪种机制。")
    if proxies:
        champ = proxies[0]
        ps = champ.get("stats") or {}
        n = int(ps.get("prospective_n") or 0)
        notes.append(
            f"榜首 Proxy `{champ['id']}` 处于 `{ps.get('tier', 'calibrating')}`，"
            f"前瞻样本 {n} 个，高增益召回率 {_fmt(ps.get('top3_recall'), 3)}，"
            f"首选损失 {_fmt(ps.get('top1_regret'), 4)}。"
        )
        if n < 2:
            suggestions.append("积累仿真前已登记预测且完成全量仿真的样本，历史回填仅用于诊断。")
        elif ps.get("tier") != "verified":
            suggestions.append("检查漏掉的高增益候选和预测分歧，判断是否需要不同的离线信号。")
        else:
            suggestions.append("检查新机制的覆盖和漏选风险，保留有明确证据但预测偏低的候选。")
    else:
        suggestions.append("从训练指标、离线行为或物理机制提出能召回高增益候选的 Proxy。")
    if cases:
        suggestions.append(f"检查 `{cases[0]['case']}` 的差异是否能区分相互竞争的假设。")
    if invs:
        iv = invs[0]
        suggestions.append(f"对比 `{iv['train_winner']}` 与 `{iv['sim_winner']}` 的排序反转及对应场景。")
    if not snap.get("is_final"):
        suggestions.append("根据已知缺陷和在途实验判断是否换机制，同时考虑增益上限和时延前沿。")
    return "".join(notes), suggestions


def _render_islands_table(islands_board: list[dict[str, Any]]) -> list[str]:
    if not islands_board:
        return []
    lines = [
        "",
        "## 2. 七大异构方案演化岛战绩与投入产出对比",
        "",
        (
            "| 演化岛 | 训练模式 | 提案/早停/快筛/全仿 | 岛内冠军 | 核心改动 | "
            "最优全量增益 | vs M000 | vs WB_BASE | 冠军时延 | 全Case达标 |"
        ),
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in islands_board:
        dm0 = f"{r['improvement_vs_m000']:+.4g}" if isinstance(r.get("improvement_vs_m000"), (int, float)) else "—"
        dwb = f"{r['improvement_vs_wb']:+.4g}" if isinstance(r.get("improvement_vs_wb"), (int, float)) else "—"
        mode = "FullTrain" if r.get("needs_train") else "免训白盒"
        funnel = (
            f"{r.get('proposed_n', 0)} / {r.get('early_stopped_n', 0)} / "
            f"{r.get('fast_sim_n', 0)} / {r.get('simulated_n', 0)}"
        )
        lat_txt = f"{float(r['best_latency_ms']):.3g}ms" if isinstance(r.get("best_latency_ms"), (int, float)) else "—"
        if isinstance(r.get("best_lat_delta_pct"), (int, float)):
            lat_txt += f" ({r['best_lat_delta_pct']:+.0f}%)"
        ac_val = r.get("best_all_cases_pass") if r.get("best_model_id") else None
        ac_txt = "全达标" if ac_val is True else ("有退化" if ac_val is False else "—")
        lines.append(
            f"| `{r['id']}` {r.get('short', '')} | {mode} | {funnel} | "
            f"`{r.get('best_model_id') or '—'}` | {r.get('rep_change_tag') or '—'} | "
            f"{_fmt(r.get('best_sim_gain'))} | {dm0} | {dwb} | {lat_txt} | {ac_txt} |"
        )
    return lines


def _render_auto_markdown(
    snap: dict[str, Any],
    assets: dict[str, list[str]],
    next_judgment: str,
    next_priorities: list[str],
) -> str:
    rid = snap["milestone_id"]
    title = "终版多岛战役结项报告" if snap.get("is_final") else f"阶段性多岛里程碑报告 {rid}"
    gap = snap.get("raw_gap") or {}
    best_m = snap.get("best_model")
    best_lat_m = snap.get("best_latency_compliant")
    base_m = snap.get("baseline_model")
    wb = snap.get("wb_baseline") or {}
    proxies = snap.get("proxies") or []
    cases = snap.get("case_shares") or []
    invs = snap.get("inversions") or []
    islands_board = snap.get("islands") or []

    sim_n = snap.get("simulated_count", 0)
    fast_n = snap.get("fast_sim_count", 0)
    early_n = snap.get("early_stopped_count", 0)
    tot_n = snap.get("total_models", 0)
    ds_list = assets["datasets"] or ["(暂无)"]
    tl_list = assets["tools"] or ["(暂无)"]
    lines = [
        f"# {title}",
        "",
        f"> **核心态势与下一步战略判断**：{next_judgment}",
        "",
        "## 1. 全局分级漏斗、双基线对标与共享业务背景资产",
        (
            f"- **多级训练-仿真漏斗**：累计提案 `{tot_n}` → 训练中途早停释放算力 `{early_n}` "
            f"→ 哨兵 Case 快筛 `{fast_n}` → 全场景真实仿真闭环 **`{sim_n}`**"
        ),
        (
            f"- **跨 Block 共享业务背景文档**：`commons/domain_background.md` · "
            f"**共享产物包库（`commons/bundles/`）**：`{len(assets['commons_bundles'])}` 个"
        ),
        f"- **离线探针数据集 / 工具脚本**：数据集 `{ds_list}` · 工具 `{tl_list}`",
    ]
    if base_m:
        b_lat = (
            f"，基线时延 `{_fmt(base_m.get('latency_ms'))} ms`"
            if isinstance(base_m.get("latency_ms"), (int, float))
            else ""
        )
        cache_tag = "（缓存秒级复用）" if base_m.get("reused_cache") else ""
        lines.append(
            f"- **起始深度学习基线 `M000`{cache_tag}**：训练指标 `{_fmt(base_m.get('train_val'))}`，"
            f"真实仿真 `{_fmt(base_m.get('sim_gain'))}`{b_lat}"
        )
    if wb.get("ready"):
        wb_status = "已成功超越" if snap.get("beats_wb_baseline") else "尚未超越（重点攻坚中）"
        lines.append(
            f"- **仿真内置传统白盒基线 `{wb.get('name', 'WB_BASE')}`**："
            f"真实仿真 **`{_fmt(wb.get('sim_gain'))}`**（当前状态：**{wb_status}**）"
        )
    if best_m:
        isl_lbl = best_m.get("island") or "baseline"
        c_tag = best_m.get("change_tag") or best_m.get("title") or ""
        lines.append(
            f"- **当前全局无限制最高增益冠军 `{best_m['id']}`**（`{isl_lbl}` · {c_tag}）："
            f"真实仿真 **`{_fmt(best_m.get('sim_gain'))}`**，训练指标 `{_fmt(best_m.get('train_val'))}`"
        )
    if best_lat_m and (not best_m or best_lat_m.get("id") != best_m.get("id")):
        lines.append(
            f"- **当前满足时延目标的最优模型 `{best_lat_m['id']}`**（`{best_lat_m.get('island')}` · "
            f"`{_fmt(best_lat_m.get('latency_ms'))} ms`）：真实仿真 **`{_fmt(best_lat_m.get('sim_gain'))}`**"
        )
    if cases:
        top_c = "、".join(f"`{c['case']}` ({c['variance_share'] * 100:.1f}%)" for c in cases[:5])
        lines.append(f"- **主导增益方差的关键无线仿真场景**：{top_c}")

    lines.extend(_render_islands_table(islands_board))

    lines.extend(["", "## 3. 离线 Proxy 的高增益召回与排序诊断", ""])
    lines.append("召回率与首选损失仅统计仿真前已登记预测的全量结果。混合配对可包含历史回填。")
    lines.append("短名单取前 K 名，K 为 3 与前瞻样本数一半向上取整两者中的较小值。并列按等概率计分。")
    lines.append("")
    lines.append("| 评估器 | 形态 | 等级 | 前瞻数 | 高增益召回率 | 首选损失 | 前瞻 τ | 历史 τ | 历史 ρ | 混合配对准确率 |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    lines.append(
        f"| `RAW_TRAIN` | 基线 | — | — | — | — | — | {_fmt(gap.get('tau'), 3)} | "
        f"{_fmt(gap.get('spearman'), 3)} | — |"
    )
    for p in proxies:
        ps = p.get("stats") or {}
        pp = ps.get("prospective_pairs") or [0, 0]
        lines.append(
            f"| `{p['id']}` {p.get('name', '')} | `{p.get('kind', 'script')}` | `{ps.get('tier', 'calibrating')}` | "
            f"{ps.get('prospective_n', 0)} | {_fmt(ps.get('top3_recall'), 3)} | {_fmt(ps.get('top1_regret'), 4)} | "
            f"{_fmt(ps.get('prospective_tau'), 3)} | {_fmt(ps.get('hist_tau'), 3)} | {_fmt(ps.get('hist_spearman'), 3)} | "
            f"{_fmt(ps.get('prospective_pair_acc'), 3)} ({pp[0]}/{pp[1]}) |"
        )

    lines.extend(["", "## 4. 训练-仿真排序反转与根因探索地图"])
    lines.extend(
        f"- **典型训练-仿真排序反转**：`{iv['train_winner']}` 离线训练优于 `{iv['sim_winner']}` "
        f"(`{_fmt(iv['train_vals'][0])}` vs `{_fmt(iv['train_vals'][1])}`)，但真实仿真反而落后 "
        f"(`{_fmt(iv['sim_gains'][0])}` vs `{_fmt(iv['sim_gains'][1])}`)"
        for iv in invs[:3]
    )
    hyps = snap.get("hypotheses") or []
    if hyps:
        lines.extend(
            f"- **[{h.get('status', 'open')}] {h.get('id', '')}**：{h.get('claim', '')}"
            + (f"（证据：{h['evidence']}）" if h.get("evidence") else "")
            for h in hyps
        )
    elif not invs:
        lines.append("- 可按需查阅 `benchmark/sim_archive/` 中的逐项复盘和 `commons/bulletin.md` 中的重点发现。")

    lines.extend(
        ["", "## 5. 对下一步各岛策略与探索方向的判断（Next-Step Judgment）", f"- **阶段综合判断**：{next_judgment}"]
    )
    lines.extend(f"- **下一步行动 {idx}**：{item}" for idx, item in enumerate(next_priorities, start=1))
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--milestone-id", required=True)
    ap.add_argument("--is-final", type=int, default=0)
    ap.add_argument("--work-dir", type=Path, required=True)
    ap.add_argument("--vault-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    work_dir = args.work_dir.resolve()
    vault_dir = args.vault_dir.resolve()
    snap: dict[str, Any] = json.loads(os.environ["SIMBRIDGE_SNAPSHOT_JSON"])
    snap["milestone_id"] = args.milestone_id
    snap["is_final"] = bool(args.is_final)

    assets = _scan_lab_assets(work_dir)
    next_judgment, next_priorities = _derive_next_judgment(snap)
    snap["lab_assets"] = assets
    snap["auto_next_judgment"] = next_judgment
    snap["auto_next_priorities"] = next_priorities
    stats_path = vault_dir / "reports" / f"stats_{args.milestone_id}.json"
    stats_path.parent.mkdir(parents=True, exist_ok=True)
    stats_path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")

    auto_md = _render_auto_markdown(snap, assets, next_judgment, next_priorities)
    reports_dir = work_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    target_name = "FINAL_REPORT.md" if args.is_final else f"milestone-{args.milestone_id}.md"
    (reports_dir / target_name).write_text(auto_md, encoding="utf-8")
    (reports_dir / "LATEST_REPORT.md").write_text(auto_md, encoding="utf-8")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(
            {
                "ok": True,
                "milestone_id": args.milestone_id,
                "stats_path": str(stats_path),
                "auto_markdown": auto_md,
                "next_judgment": next_judgment,
                "next_priorities": next_priorities,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
