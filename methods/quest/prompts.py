"""Role-specific task briefs, evaluator command rendering, and Task builders for Quest."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from grove.api import ContextProtocol, Task

from .research import planning_context

_SHARED_PRINCIPLE = (
    "从第一性原理出发，用原始输入和原评价方式尽可能提高主指标。挑战原项目和当前最优解的共同假设。"
    "方法不限，工程可以重建。鼓励主动搜索网络。追问为什么有效、哪里会失效，用能区分不同解释的证据改变下一步。"
    "主线只排主指标。按目标和证据自主决定研究范围与投入。初步信号用于选路，关键结论要做足验证。"
    "耗时和复杂度本身不构成放弃或缩减实验的理由。独立工作可以并行。"
)


def clean_resources(raw: Any) -> dict[str, int]:
    if not isinstance(raw, Mapping):
        return {}
    return {
        str(k).strip(): int(v)
        for k, v in raw.items()
        if str(k).strip() and not isinstance(v, bool) and isinstance(v, int) and v >= 1
    }


def render_eval_argv(contract: Mapping[str, Any], *, stage: str, artifact_dir: str) -> list[str]:
    base = contract.get("confirm_evaluator") if stage == "confirm" else None
    template = list(base) if base else list(contract.get("evaluator") or ())
    return [
        str(tok)
        .replace("{output_dir}", "$GROVE_TASK_DIR")
        .replace("{stage}", stage)
        .replace("{attempt_dir}", artifact_dir)
        .replace("{output_json}", "$GROVE_OUTPUT_JSON")
        for tok in template
    ]


def scout_brief(ctx: ContextProtocol, *, feedback: str = "") -> str:
    inp = ctx.inputs
    cfg_eval = json.dumps(list(inp.get("evaluator") or ()), ensure_ascii=False)
    cfg_conf = json.dumps(list(inp.get("confirm_evaluator") or ()), ensure_ascii=False)
    sample = {
        "adapted": False,
        "evaluator": ["$GROVE_PYTHON", "evaluate.py", "--output-dir", "{output_dir}"],
        "confirm_evaluator": [],
        "primary_metric": str(inp.get("primary_metric") or "nmse"),
        "primary_direction": str(inp.get("primary_direction") or "min"),
        "locked_paths": [],
        "hidden_test_paths": [],
        "reference_entry": "",
        "blank_entry": "",
        "split_note": "",
        "shared_assumptions": [
            {
                "paradigm": "whitebox",
                "premise": "原项目默认采用的中间表示或分解假设",
                "question": "绕开该中间步骤直接从原始输入建模能否降低误差？",
            }
        ],
    }
    lines = [
        "# Phase-0 准备 · Scout / Adapter",
        "",
        "> 从真实运行入口追到原始观测和最终评分。分清任务要求和原作者的选择。复用现有工具，"
        "交付可以重放的基线，以及移走原模型也能跑通的空白起点。说明无法核实的边界。",
        "",
        f"- **研究目标**: {inp.get('goal')}",
        f"- **期望主指标**: `{inp.get('primary_metric')}`（方向 `{inp.get('primary_direction')}`）",
        f"- **用户预设 `evaluator`**: `{cfg_eval}` ｜ **`confirm_evaluator`**: `{cfg_conf}`",
        f"- **受保护路径 (`evaluator_path`)**: `{inp.get('evaluator_path') or '自动识别'}`",
        "- **重要规则**: 跳过通用准备中的基线推理计时与时延门槛筛选；仅探测 Train/Valid，严禁读取或泄露 Test 样本。",
        "",
        "## 交付物要求",
        "1. `anatomy.md`：记录预测时可观测的原始信息、数据划分口径、参考入口与空白入口用法、以及原项目隐含假设。",
        "2. `contract.json`：按以下 JSON 结构输出：",
        "```json",
        json.dumps(sample, ensure_ascii=False, indent=2),
        "```",
    ]
    if note := str(inp.get("execution_notes") or "").strip():
        lines.extend(["", f"## 运行补充说明\n{note}"])
    if feedback:
        lines.extend(["", f"## 上次契约或等价性核验反馈（请针对性修复）\n```text\n{feedback[:1200]}\n```"])
    return "\n".join(lines) + "\n"


def verify_bootstrap_brief(ctx: ContextProtocol) -> str:
    c_json = json.dumps(ctx.state["contract"], ensure_ascii=False)
    return (
        "# Phase-0 等价性核验 · Verifier\n\n"
        "> 独立重放并查找会让结论失真的差异。接入时核对同一基线的逐样本输出和评分，验证空白起点。"
        "把观察、推断和未排除的解释分开。\n\n"
        f"- **待核验契约**: `{c_json}`\n- **任务解剖文档**: `{ctx.paths.work_dir / 'anatomy.md'}`\n\n"
        "## 核验清单\n"
        "1. 数据与信息边界：确认评测与训练边界清晰，未混入未来值/标签泄漏，未在探索入口暴露隐藏测试集。\n"
        "2. 输出与评分一致性：核对 `evaluator` 能输出合法有限数值的 `primary_metric`，并在扰动预测时评分合理响应。\n"
        "3. 空白起点独立性：若声明了 `blank_entry`，确认不依赖原模型内部耦合即可读入原始输入并完成评分。\n\n"
        '交付 `verification.json`：`{"ok": true, "reason": "核验依据摘要"}`（若存在失真或泄漏则设为 `"ok": false`）。\n'
    )


def researcher_brief(ctx: ContextProtocol, *, open_slots: int, correction: str = "") -> str:
    s, work = ctx.state, ctx.paths.work_dir
    pm, pdir = s["contract"]["primary_metric"], s["contract"]["primary_direction"]
    m0 = s["candidates"]["M000"]
    best = s.get("best")
    b_id, b_val = (best["id"], best["metric"]) if best else ("M000", m0.get("valid_metric"))
    open_qs = [
        f"`{qid}` [{q['status']}] ({q['paradigm']}): {q['question']}"
        for qid in s["question_order"]
        if (q := s["questions"].get(qid)) and q["status"] in ("open", "active")
    ]
    lines = [
        "# 全局研究规划 · Researcher",
        "",
        f"> {_SHARED_PRINCIPLE}",
        "> 你制定全局方向。若原项目和当前最优解都走错了路，还有哪些解法？可考虑白盒推导、灰盒组合、"
        '黑盒学习（如全新神经网络），也可从零重建工程。即使成绩持续提高，也要安排 `start_mode: "blank"` 独立开题。',
        "",
        f"- **研究目标**: {ctx.inputs.get('goal')}",
        f"- **可用 Explorer 槽位**: `{open_slots}`（上限 `{ctx.inputs.get('max_concurrent_explorers', 4)}`）",
        (
            f"- **主指标**: `{pm}` (`{pdir}`) ｜ **M000**: `{m0.get('valid_metric')}` ｜ "
            f"**当前最佳**: `{b_id}` (`{b_val}`)"
        ),
        f"- **活跃后台训练**: `{len(s['training'])}` {s['training']}",
        f"- **方向复盘**: {planning_context(s)}",
        f"- **在途评测**: {s['evaluating']}。先安排不依赖未完成结果的实验，尽量准备可立即补位的候补。",
        f"- **共享记忆**: 态势 `{work / 'research.md'}` ｜ 训练 `{work / 'training.md'}` ｜ "
        f"知识 `{work / 'knowledge' / 'index.md'}` ｜ 资源 `{work / 'RESOURCES.md'}`",
    ]
    if open_qs:
        lines.extend(["", "## 待验证/进行中的前提问题", *[f"- {q}" for q in open_qs[:10]]])
    if s["reviews"]:
        lr = s["reviews"][-1]
        lines.extend(["", f"## 最新 Critic 审视 (`{lr['id']}`)", f"- {lr.get('summary') or '见审视记录'}"])
    if s["notes"]:
        lines.extend(["", "## 用户最新指令", *[f"- {n}" for n in s["notes"][-5:]]])
    if correction:
        lines.extend(["", f"## 调度器修正提醒\n{correction}"])
    lines.extend(
        [
            "",
            "## 交付 `decision.json` 结构",
            (
                "- `proposals`：不超过可用槽位数的提案列表，每项含 "
                '`{"idea": "...", "paradigm": "whitebox|greybox|blackbox|synthesis", '
                '"start_mode": "blank|reference|deepen|synthesis", "parent": "M000|Cxxx", "sources": [], '
                '"question_id": "Qxx", "premise": "..."}`'
                "（blank 仅从 M000 开始，不带 sources。非 M000 来源须已有核验通过的 code_task）。"
            ),
            "- `backlog` 可选 1–2 项就绪候补。结合预期研究价值和实际资源安排优先级，空位按所列顺序补齐。"
            '可附 `"invalidate_if_falsified": "Qxx"`。',
            "- 仅在所有实验都依赖某项在途工作时交空计划，用 `wait_for` 指定候选或训练 ID。",
            '- `new_questions`：可选新增待挑战前提 `[{"paradigm": "...", "premise": "...", "question": "..."}]`。',
            '- `review`：可选字符串，需要独立 Critic 审视某个盲点时填写具体问题，否则留空 `""`。',
        ]
    )
    return "\n".join(lines) + "\n"


def explorer_brief(ctx: ContextProtocol, cand: Mapping[str, Any], *, repair_error: str = "") -> str:
    s, work = ctx.state, ctx.paths.work_dir
    contract = s["contract"]
    cid, start_mode = str(cand["id"]), str(cand.get("start_mode") or "reference")
    qid_p = f"`{cand['assigned_question_id']}` " if cand.get("assigned_question_id") else ""
    lines = [
        f"# 候选探索工单 · {cid} (`{cand.get('paradigm')}` / `{start_mode}`)",
        "",
        f"> {_SHARED_PRINCIPLE}",
        "> 你可以自己选方向。工单里的假设可以推翻，发现更有价值的问题就直接转向，留下依据。",
        "> M000 只作对照。说明替代的核心机制和区分实验。已核验机制可多轮细化，每次写清瓶颈和预期信号。",
        "",
        f"- **研究目标**: {ctx.inputs.get('goal')}",
        f"- **主指标**: `{contract['primary_metric']}`（方向 `{contract['primary_direction']}`）",
        f"- **待验证问题**: {qid_p}{cand.get('assigned_question') or cand.get('hypothesis')}",
        f"- **初始猜想**: {cand.get('hypothesis')}",
        f"- **专属实时笔记**: `{work / 'live' / f'{cid}.md'}` ｜ **后台尝试根目录**: `{work / 'attempts'}`",
        f"- **资源说明**: `{work / 'RESOURCES.md'}`",
        f"- **严禁修改 (`locked_paths`)**: `{contract['locked_paths']}`",
        (
            f"- **严禁访问 (`hidden_test_paths`)**: `{contract['hidden_test_paths']}`"
            "（严禁 `--split test` 或 `QUEST_STAGE=confirm`）"
        ),
    ]
    if contract.get("split_note"):
        lines.append(f"- **数据划分说明**: {contract['split_note']}")
    if start_mode == "blank" and not repair_error:
        lines.extend(
            [
                "",
                "## 独立开题边界 (`start_mode: blank`)",
                f"- **空白起点入口**: `{contract.get('blank_entry') or '见项目原始数据读取接口'}`",
                f"- **原始事实文档**: `{work / 'anatomy.md'}`（请先独立从原始观测与评价目标推导自己的首个方案，"
                f"形成判断后再按需查阅 `{work / 'knowledge' / 'index.md'}`）。",
            ]
        )
    else:
        p_id = str(cand.get("parent") or "M000")
        p_c = s["candidates"].get(p_id) or s["candidates"]["M000"]
        m0, best = s["candidates"]["M000"], s.get("best")
        b_id, b_val = (best["id"], best["metric"]) if best else ("M000", m0.get("valid_metric"))
        ref_ent = contract.get("reference_entry") or "项目默认入口"
        lines.extend(
            [
                "",
                "## 谱系与参考上下文",
                f"- **父节点**: `{p_id}` (valid=`{p_c.get('valid_metric')}`, sha=`{p_c.get('sha')}`)",
                f"- **M000 基线**: `{m0.get('valid_metric')}` ｜ **当前最佳**: `{b_id}` (`{b_val}`)",
                f"- **参考入口**: `{ref_ent}` ｜ **知识索引**: `{work / 'knowledge' / 'index.md'}`",
            ]
        )
        if srcs := [sid for sid in (cand.get("sources") or ()) if sid in s["candidates"]]:
            lines.append("- **跨路借鉴来源 (`sources`)**:")
            for sid in srcs:
                sc = s["candidates"][sid]
                lines.append(
                    f"  - `{sid}` (sha=`{sc.get('sha')}`, valid=`{sc.get('valid_metric')}`): {sc.get('title')}"
                )
    if repair_error:
        lines.extend(
            [
                "",
                "## 故障诊断与返修任务",
                f"上次后台训练/启动诊断异常：\n```text\n{repair_error[:1000]}\n```",
                "请定位并修复工程故障（切勿仅因程序报错就否定科学假设），修复后重新验证启动并交单。",
            ]
        )
    lines.extend(
        [
            "",
            "## 实验、后台长训交接与交付物 (`handoff.json` + `research.md`)",
            (
                "- 短实验可通过 `grove_watch` 在 Train/Valid 上完成（交单前子进程须结束）；"
                "严禁提交 >25 MB 二进制权重进 Git。"
            ),
            (
                '- 需要长时间计算才能得到可评测产物时，在 `handoff.json` 设 `"mode": "train"`，'
                '给出 `"train_cmd": ["$GROVE_PYTHON", ...]`（支持 `{attempt_dir}` 与 `QUEST_ATTEMPT_DIR`）、'
                '`"expected_signal"`、`"review_after_seconds"`、`"expected_weights"`。'
            ),
            (
                '- 若可直接正式评测：设 `"mode": "evaluate"`（外部权重目录填 `"artifact_dir"`）；'
                '若有明确反例：设 `"mode": "disproved"`，用 reason 记录反例。单次落后或工程故障不足以证伪。'
            ),
            '- 若途中主动转向：设 `"pivoted": true`、`"question_outcome": "pivoted_before_test"` 与 `"pivot_reason"`。',
            '- 同时交付 `research.md` 记录改动、观测与可迁移发现（同步填入 `handoff.json` 的 `"findings"`）。',
        ]
    )
    return "\n".join(lines) + "\n"


def review_train_brief(ctx: ContextProtocol, due_attempts: Sequence[Mapping[str, Any]]) -> str:
    s = ctx.state
    pm, m0_val = s["contract"]["primary_metric"], s["candidates"]["M000"].get("valid_metric")
    best = s.get("best")
    b_id, b_val = (best["id"], best["metric"]) if best else ("M000", m0_val)
    p_dir = s["contract"]["primary_direction"]
    lines = [
        "# 后台训练集中复查 · Explorer (`review_train`)",
        "",
        "> 继续算下去，什么证据可能改变结论？结合当前阶段、实现是否正确和可比信号作判断。"
        "复查时间不是截止时间。关键证据尚未出现时，先检查进展。不要用启动失败否定研究方向。",
        "",
        f"- **主指标**: `{pm}` (`{p_dir}`) ｜ **M000**: `{m0_val}` ｜ **最佳**: `{b_id}` (`{b_val}`)",
        (
            f"- **当前墙钟秒数**: `{ctx.wall_seconds:.1f}s`"
            "（仅依据 Train/Valid 可比曲线判断；严禁因推理慢早停，严禁触碰 Test）"
        ),
        "",
        "## 待复查尝试列表",
    ]
    for att in due_attempts:
        cid = str(att.get("cand") or "")
        cand = s["candidates"].get(cid) or {}
        ad, sw = att.get("attempt_dir"), float(att.get("started_wall") or 0.0)
        exp_sig = att.get("expected_signal") or "与当前研究阶段相符的进展"
        last_rd = att.get("last_reading") or "待读日志"
        lines.extend(
            [
                f"### `{att['id']}` · 候选 `{cid}` ({cand.get('paradigm')}) — {cand.get('title')}",
                (
                    f"- **假设**: {cand.get('hypothesis')} ｜ "
                    f"**启动已核实**: `{att.get('startup_verified')}` (`{sw:.1f}s`)"
                ),
                f"- **目录**: `{ad}`（日志 `{ad}/train.log`，状态 `{ad}/attempt_status.json`）",
                f"- **期望信号**: {exp_sig} ｜ **最新读数**: `{last_rd}`",
            ]
        )
    lines.extend(
        [
            "",
            "## 交付 `observations.json` 结构",
            '在 `{"decisions": [...]}` 中对每个 `attempt_id` 给出一条处置：',
            (
                '- `"action": "continue"`：推进正常或预热中，'
                '更新 `"startup_verified": true`、`"last_reading"`、`"next_review_seconds"`；'
            ),
            (
                '- `"action": "early_stop"`：实现无误但可比阶段有充分反证，'
                '填 `"reason"`（写 `stop.request` 停训，不自动重跑）；'
            ),
            '- `"action": "diagnose"`：初始化卡死或工程报错，填 `"reason"`（停掉故障进程并按配额返修，不否定原假设）。',
        ]
    )
    return "\n".join(lines) + "\n"


def critic_brief(ctx: ContextProtocol) -> str:
    s, work = ctx.state, ctx.paths.work_dir
    lines = [
        "# 独立共同前提审视 · Critic",
        "",
        "> 先从原始观测独立推导，再对照已有路线。大家共同假定了什么？哪些现象仍解释不了？"
        "提出能区分不同原因的对照或绕开共同前提的新解法，说明怎样验证。已有证据足够时指出出处。",
        "",
        f"- **研究目标**: {ctx.inputs.get('goal')}",
        f"- **原始事实文档（先读此文独立思考）**: `{work / 'anatomy.md'}`",
        planning_context(s),
        f"- **路线与假设台账**: `{work / 'research.md'}` ｜ **跨路发现索引**: `{work / 'knowledge' / 'index.md'}`",
    ]
    if s["critic_requests"]:
        lines.extend(["", "## 本轮指定审视议题", *[f"- {req}" for req in s["critic_requests"]]])
    lines.extend(
        [
            "",
            "## 交付物要求",
            "1. `review.md`：独立审视已有候选共用的隐含前提、反复出错的未解现象、以及可验证的破局实验。",
            (
                '2. `critique.json`：`{"shared_blindspots": [...], "unexplained_phenomena": [...], '
                '"new_questions": [{"paradigm": "whitebox|greybox|blackbox", "premise": "...", "question": "..."}], '
                '"knowledge_updates": [{"id": "K001", "status": "verified|refuted", "condition": "..."}], '
                '"summary": "..."}`。'
            ),
        ]
    )
    return "\n".join(lines) + "\n"


def reporter_brief(ctx: ContextProtocol) -> str:
    s, work = ctx.state, ctx.paths.work_dir
    pm = s["contract"]["primary_metric"]
    m0 = s["candidates"]["M000"]
    best = s.get("best")
    win_id = str(best["id"]) if isinstance(best, Mapping) else "M000"
    win = s["candidates"].get(win_id) or m0
    return (
        "# 最终研究里程碑与复现交付 · Reporter\n\n"
        "> 先给出主指标最佳版本、相对基线的复测结果和复现入口。列出有依据的机制、反例、"
        "尚未回答的问题及值得接续的方向。只在有独立部署证据或明确要求核实时单列部署状态。\n\n"
        f"- **收尾原因**: `{s.get('closing') or 'completed'}`\n"
        f"- **最佳版本**: `{win_id}` ({win.get('paradigm')}) — Valid `{pm}`=`{win.get('valid_metric')}`, "
        f"Confirm `{pm}`=`{win.get('confirm_metric')}`\n"
        f"- **M000 基线**: Valid `{pm}`=`{m0.get('valid_metric')}`, Confirm `{pm}`=`{m0.get('confirm_metric')}`\n"
        f"- **数据汇总**: `{work / 'final_digest.json'}` ｜ **产物与 SHA256**: `{work / 'artifacts_manifest.json'}`\n"
        f"- **态势与知识库**: `{work / 'research.md'}` ｜ `{work / 'knowledge' / 'index.md'}`\n\n"
        "## 交付物要求\n"
        "1. `milestone.md`：完整最终研究报告（含最佳结果与独立复测对照、复现命令与权重 SHA256、"
        "已证实机制与证伪反例、未决问题与部署候选备注）。\n"
        "2. `digest.json`：结构化交付摘要（含 `winner_id`、`valid_metric`、`confirm_metric`、"
        "`key_mechanisms`、`open_questions`）。\n"
    )


def make_scout_task(ctx: ContextProtocol, *, base_ref: str = "HEAD", feedback: str = "") -> Task:
    return Task(
        kind="agent",
        name="scout",
        role="scout",
        title="Phase-0：恢复原始输入、空白起点与评测契约",
        brief=scout_brief(ctx, feedback=feedback),
        deliverables=["contract.json", "anatomy.md"],
        workdir={"from": base_ref},
    )


def make_verify_bootstrap_task(ctx: ContextProtocol) -> Task:
    return Task(
        kind="agent",
        name="verify_bootstrap",
        role="verifier",
        title="Phase-0：独立核验双起点与评分等价性",
        brief=verify_bootstrap_brief(ctx),
        deliverables=["verification.json"],
        workdir={"from": str(ctx.state["contract"]["base_ref"] or "HEAD")},
    )


def make_eval_task(ctx: ContextProtocol, cid: str, *, task_name: str = "eval", stage: str = "valid") -> Task:
    s = ctx.state
    cand = s["candidates"][cid]
    ref = str(s["contract"]["base_ref"] or "HEAD") if cid == "M000" else f"task:{cand['code_task']}"
    art_dir = str(cand.get("artifact_dir") or "")
    res = clean_resources(ctx.inputs.get("eval_resources"))
    return Task(
        kind="script",
        name=task_name,
        title=f"{'独立复测' if stage == 'confirm' else '客观评测'} · {cid}",
        argv=render_eval_argv(s["contract"], stage=stage, artifact_dir=art_dir),
        workdir={"from": ref},
        resources=res or None,
        env={"QUEST_STAGE": stage, "QUEST_ATTEMPT_DIR": art_dir, "QUEST_CANDIDATE_ID": cid},
        meta={"cand": cid, "stage": stage, "base_ref": ref},
    )


def make_researcher_task(ctx: ContextProtocol, *, open_slots: int, correction: str = "") -> Task:
    return Task(
        kind="agent",
        name="researcher",
        role="researcher",
        title="全局研究规划与共同前提排查",
        brief=researcher_brief(ctx, open_slots=open_slots, correction=correction),
        deliverables=["decision.json"],
        meta={"hidden_test_paths": list(ctx.state["contract"]["hidden_test_paths"])},
    )


def make_explore_task(ctx: ContextProtocol, cand: Mapping[str, Any], *, repair_error: str = "") -> Task:
    s, cid = ctx.state, str(cand["id"])
    if repair_error and cand.get("code_task"):
        parent_ref, parents = f"task:{cand['code_task']}", [str(cand["code_task"])]
    else:
        p_id = cand.get("parent")
        is_base = p_id in (None, "", "M000")
        parent_ref = (
            str(s["contract"]["base_ref"] or "HEAD") if is_base else f"task:{s['candidates'][p_id]['code_task']}"
        )
        parents = (
            [str(s["candidates"][p_id]["code_task"])]
            if (not is_base and s["candidates"][p_id].get("code_task"))
            else []
        )
        for sid in cand.get("sources") or ():
            st_id = (s["candidates"].get(sid) or {}).get("code_task") if sid != "M000" else None
            if st_id and str(st_id) not in parents:
                parents.append(str(st_id))
    label = (
        f"返修 · {cid}"
        if repair_error
        else f"{cid} [{cand['paradigm']}/{cand['start_mode']}] {str(cand['title'])[:36]}"
    )
    return Task(
        kind="agent",
        name="explore",
        role="explorer",
        title=label,
        brief=explorer_brief(ctx, cand, repair_error=repair_error),
        deliverables=["handoff.json", "research.md"],
        workdir={"from": parent_ref, "parents": parents},
        meta={"cand": cid, "hidden_test_paths": list(s["contract"]["hidden_test_paths"])},
    )


def make_train_task(ctx: ContextProtocol, cand: Mapping[str, Any], att: Mapping[str, Any]) -> Task:
    wrap = str(Path(ctx.paths.method_dir) / "scripts" / "train_wrap.py")
    att_dir = str(att["attempt_dir"])
    res = clean_resources(att.get("resources"))
    return Task(
        kind="script",
        name="train",
        title=f"后台训练 · {cand['id']} ({att['id']})",
        argv=["$GROVE_PYTHON", wrap, "--attempt-dir", att_dir, "--attempt-id", str(att["id"]), "--", *att["train_cmd"]],
        workdir={"from": f"task:{cand['code_task']}"},
        resources=res or None,
        env={"QUEST_ATTEMPT_DIR": att_dir, "QUEST_STOP_FILE": str(Path(att_dir) / "stop.request")},
        meta={"cand": str(cand["id"]), "attempt_id": str(att["id"]), "attempt": str(att["id"])},
    )


def make_review_train_task(ctx: ContextProtocol, due: Sequence[Mapping[str, Any]]) -> Task:
    aids = [str(a["id"]) for a in due]
    return Task(
        kind="agent",
        role="explorer",
        name="review_train",
        title=f"集中复查后台训练 ({', '.join(aids)})",
        brief=review_train_brief(ctx, due),
        deliverables=["observations.json"],
        meta={"attempt_ids": aids, "hidden_test_paths": list(ctx.state["contract"]["hidden_test_paths"])},
    )


def make_tick_task(delay: float) -> Task:
    code = "import sys, time; time.sleep(max(0.0, float(sys.argv[1])))"
    return Task(
        kind="script",
        name="review_tick",
        title="后台训练复查计时器",
        argv=["$GROVE_PYTHON", "-c", code, f"{delay:.3f}"],
    )


def make_critic_task(ctx: ContextProtocol) -> Task:
    return Task(
        kind="agent",
        name="critic",
        role="critic",
        title=f"独立共同前提审视 · R{len(ctx.state['reviews']) + 1:02d}",
        brief=critic_brief(ctx),
        deliverables=["review.md", "critique.json"],
        meta={"hidden_test_paths": list(ctx.state["contract"]["hidden_test_paths"])},
    )


def make_reporter_task(ctx: ContextProtocol) -> Task:
    return Task(
        kind="agent",
        name="reporter",
        role="reporter",
        title="撰写最终研究里程碑与复现交付报告",
        brief=reporter_brief(ctx),
        deliverables=["milestone.md", "digest.json"],
    )
