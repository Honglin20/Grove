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


def _leading_islands_summary(islands_board: list[dict[str, Any]]) -> tuple[str, list[str]]:
    with_sim = [r for r in islands_board if isinstance(r.get("best_sim_gain"), (int, float))]
    untested = [r["short"] for r in islands_board if int(r.get("simulated_n") or 0) == 0]
    if not with_sim:
        return "", untested
    with_sim.sort(
        key=lambda r: (
            float(r["improvement_vs_m000"])
            if isinstance(r.get("improvement_vs_m000"), (int, float))
            else float(r["best_sim_gain"])
        ),
        reverse=True,
    )
    top = with_sim[0]
    return f"{top['short']} (`{top['id']}`, 冠军 `{top['best_model_id']}`={_fmt(top['best_sim_gain'])})", untested


def _derive_next_judgment(snap: dict[str, Any]) -> tuple[str, list[str]]:
    sim_n = int(snap.get("simulated_count") or 0)
    proxies = snap.get("proxies") or []
    cases = snap.get("case_shares") or []
    invs = snap.get("inversions") or []
    islands_board = snap.get("islands") or []
    wb = snap.get("wb_baseline") or {}
    wb_ready = bool(wb.get("ready") and isinstance(wb.get("sim_gain"), (int, float)))
    beats_wb = bool(snap.get("beats_wb_baseline", True))
    top_case = cases[0]["case"] if cases else "高方差恶化无线场景"
    champ = proxies[0] if proxies else None
    lead_isl_txt, untested_isls = _leading_islands_summary(islands_board)

    if snap.get("is_final"):
        champ_txt = f"最优离线 Proxy 为 `{champ['id']}`" if champ else "已完成多轮根因挖掘与全量仿真归档"
        wb_txt = "并成功超越仿真内置白盒基线" if (wb_ready and beats_wb) else ""
        return (
            f"多岛协同战役已完成收口归档（累计实测 {sim_n} 个方案{wb_txt}，{champ_txt}）。",
            [
                "将验证通过的离线 Proxy 与守门冒烟机制固化至日常发版前离线筛选门禁；",
                f"基于 `commons/bulletin.md` 与 `sim_archive/` 中各岛优胜方案"
                f"（领跑岛：{lead_isl_txt or '基线'}）推进工程落地。",
            ],
        )

    priorities: list[str] = []
    if wb_ready and not beats_wb:
        priorities.append(
            f"硬指标攻坚：当前最优方案尚未超越仿真内置白盒基线 `{wb.get('name')}` (`{_fmt(wb.get('sim_gain'))}`)，"
            "优先在纯白盒岛 (`whitebox_algo`)、物理Loss校准岛 (`loss_calib`) "
            "与灰盒跨岛融合岛 (`graybox_hybrid`) 针对性突破。"
        )
    if untested_isls:
        priorities.append(f"补齐多岛覆盖：优先推进尚未取得首个真实仿真锚点的岛（{'、'.join(untested_isls[:4])}）。")

    if sim_n < 3:
        priorities.append(
            f"围绕 `{top_case}` 等关键无线场景构造跨岛多样性候选，"
            "并并行锻造基于统一预测接口的 `Script` / `LLM Skill` Proxy。"
        )
        return (
            f"当前处于多岛冷启动定标期（已实测 N={sim_n}），首要任务是在各异构岛铺开首代锚点并对齐双基线差距。",
            priorities[:4],
        )

    if champ is None:
        priorities.append(
            "从公共阅览室已归档的成败案例切入，"
            f"构建通吃神经网络与白盒算法的交界面行为 Proxy 及 `{top_case}` 离线探针集。"
        )
        return (
            f"已有 N={sim_n} 个跨岛实测样本但尚无有效离线 Proxy 入榜，亟需把仿真复盘归因转化为可量化离线 Proxy。",
            priorities[:4],
        )

    ps = champ.get("stats") or {}
    tier = str(ps.get("tier") or "calibrating")
    p_n = int(ps.get("prospective_n") or 0)
    p_acc = ps.get("prospective_pair_acc")
    kind = str(champ.get("kind") or "script")

    if tier != "verified":
        priorities.append(
            f"向 `{champ['id']}` (`{kind}` · `{tier}`, 盲猜胜率 {_fmt(p_acc, 3)}, N={p_n}) "
            "投喂跨岛高分歧 `falsify` 样本验证泛化力；"
        )
        priorities.append(f"在当前领跑方向（{lead_isl_txt or top_case}）深化岛内树搜索并允许灰盒岛融合各岛优胜产物。")
        return (
            f"榜首离线 Proxy `{champ['id']}` 处于 `{tier}` 阶段，"
            "需通过跨岛异构样本验证事前盲猜稳定性，同时倾斜资源冲击双基线。",
            priorities[:4],
        )

    priorities.append(
        f"以已验证 `verified` 的 `{champ['id']}` 为离线粗筛漏斗，"
        f"将主力仿真配额向高产出岛（{lead_isl_txt or '领跑岛'}）与灰盒跨岛融合倾斜；"
    )
    if kind == "skill":
        priorities.append(f"将高准度 `LLM Skill` (`{champ['id']}`) 的诊断规则蒸馏为高速确定性 `Script Proxy`。")
    if invs:
        iv0 = invs[0]
        priorities.append(
            f"利用排序反转对 `{iv0['train_winner']}` vs `{iv0['sim_winner']}` 的归因结论，"
            "在 `loss_calib` 岛把有效 Proxy 转化为可微训练损失。"
        )
    return (
        f"全局离线 Proxy `{champ['id']}` 已晋升 `verified`（盲猜胜率 {_fmt(p_acc, 3)}），"
        "重心全面转向多岛深层树搜索与跨岛灰盒融合，持续扩大真实仿真增益。",
        priorities[:4],
    )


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

    lines.extend(["", "## 3. 统一离线 Proxy 预测准确率成绩单（通吃神经与白盒产物）", ""])
    lines.append("| 评估器 | 形态 | 可信等级 | 历史 Kendall τ | 历史 Spearman ρ | 事前军令状盲猜胜率 | Top-1 遗憾值 |")
    lines.append("|---|---|---|---|---|---|---|")
    lines.append(
        f"| `RAW_TRAIN` (原训练指标) | baseline | — | {_fmt(gap.get('tau'), 3)} | "
        f"{_fmt(gap.get('spearman'), 3)} | — | {_fmt(gap.get('top1_regret'), 4)} |"
    )
    for p in proxies:
        ps = p.get("stats") or {}
        pp = ps.get("prospective_pairs") or [0, 0]
        lines.append(
            f"| `{p['id']}` {p.get('name', '')} | `{p.get('kind', 'script')}` | `{ps.get('tier', 'calibrating')}` | "
            f"{_fmt(ps.get('hist_tau'), 3)} | {_fmt(ps.get('hist_spearman'), 3)} | "
            f"{_fmt(ps.get('prospective_pair_acc'), 3)} ({pp[0]}/{pp[1]}, N={ps.get('prospective_n', 0)}) | "
            f"{_fmt(ps.get('top1_regret'), 4)} |"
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
        lines.append("- 各岛与分析官归因证据持续沉淀中（详见 `commons/bulletin.md`）。")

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
