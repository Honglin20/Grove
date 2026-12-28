# SimBridge 方法架构方案（v2 定稿：七岛全并发树搜索 + 多级训练早停/分层仿真海关 + 跨 Run 基线秒级复用 + 极简全景可视化）

- 日期：2026-12-27（原位升级 v2）
- 状态：**已定稿并实现**（`methods/simbridge/` + `examples/simbridge-synthetic/` + `tests/methods/test_simbridge.py`）
- 方法名称：`simbridge`（遵循 [`docs/spec/grove-v3.md`](../spec/grove-v3.md) Spec v3.2，基座 `src/grove/` 零侵入改动，**7 大异构探索岛默认全开、全资源弹性无上限并发**）

---

## 1. 核心设计哲学与真实工业 Prompt 契合

SimBridge 面向拥有**训练/算法代码仓（`project_dir`）**与**多场景无线通信仿真链路（本地 `sim_dir` 或外部仿真 Skill 如 `dl-sim`）**的完整研发闭环，原生支持如下高并发实战指令：

> `/grove 调用simbridge帮我优化模型结构，所有岛全开，你可以使用mfu-bottlenect测量模型时延，对于模型而言，要求时延下降50%，然后使用dl-sim skill进行仿真，要求比现在的基线，走完整训练流程，所有仿真场景和case增益要高或者持平，白盒算法增益要超过基线模型，增益无上限，摸高极限，你可以已使用XX服务器的GPU，可以使用XX服务器的NPU，也可以调用TRAINMCP来调用远程NPU，不限制卡数，不限制并发数，不限制探索轮次、深度，我只要结果。`

### 1.1 六大核心工程机制
1. **Skill / MCP 与多集群异构算力原生调度（`execution_notes` + `agentic_train`）**：
   - `sim_dir` 与 `train_cmd`/`sim_cmd` 均支持留空并交由外部 Skill/MCP 接管：
     - **时延一次上报免重测**：`architect` 在提案阶段调用 `mfu-bottlenect`（或本地 profiler）测量一次时延并写入 `proposal.json` 的 `latency_ms`（及首次校准的 `baseline_latency_ms`），`cand_check.py` 检测到节点已上报时延后**自动跳过重复测量**，并在流程图节点卡片上直接标注 `1.15ms(-52%)`。
     - **完整训练铁律 + 研究员式中途早停（`train_runner`）**：所有进入仿真的神经网络模型**必须走完完整训练流程（`full_trained == True`）**，严禁拿缩水未收敛权重污染仿真；但 `train_runner` 支持在本地/远程 GPU·NPU 或 `TRAINMCP` 上启动完整数据集+完整 Epochs 训练后**实时巡检训练曲线**——一旦发现梯度爆炸、明显劣于同代轨迹或偏离预期，**当场 Kill 早停（`stage = "early_stopped"`）立刻腾出算力卡**，并把早停观察反哺给 `director`。
     - **两级仿真漏斗（`Stage-1 哨兵 Case 快筛` → `Stage-2 全场景 Full Run`）**：无论是本地 `sim_fast_cmd`/`sim_cmd` 还是 `dl-sim` Skill，`sim_monitor` 先跑 1~2 个高方差瓶颈哨兵场景（`pick_sentinel_cases`）快速淘汰明显掉点方案（`fast_sim_stopped`），胜出者立即晋升全场景全 Case 完整仿真，并逐 Case 校验**“所有仿真场景和 Case 增益高于或持平 `M000`（`all_non_regressing`）”**。
2. **无上限弹性并发与在途投机式树扩展（Speculative Intra-Island Tree Expansion）**：
   - `train_slots: 0`、`sim_slots: 0`、`per_island_sim_queue_cap: 0` 默认代表**不设人为并发上限**，有算力即并发铺开；
   - `islands.select_island_parent` 支持对岛内**尚在训练/评测途中的父节点**直接投机分叉（Speculative Branching），让 `unconstrained`（无限制摸高岛）和 `arch_nas` 像资深研究员一样“启动一批实验后不等跑完，基于阶段发现持续向下长树并发探索”。
3. **跨 Block 共享且持续演进的业务与物理背景节点（`domain_bg` -> `commons/domain_background.md`）**：
   - 开局专设 `domain_analyst` 角色产出跨多个核心 Block 与 7 岛共享的 `<work_dir>/commons/domain_background.md`（含各 Block 物理语义、定点/老化/解调敏感度、时延瓶颈拆解与哨兵 Case 建议），并在流程画布主干泳道专设可点击的 **`domain_bg` 节点**高亮标出该交付文件；随着仿真归因深入，`director` 可随时下发 `"type": "refine_domain"` 迭代升级 `v2/v3`。
4. **跨 Run 双基线秒级缓存复用（`<project_dir>/.grove/simbridge_cache/`）**：
   - 首次跑通的起始基线 `M000`（训练指标、时延、全场景仿真明细与导出 Bundle）、仿真内置白盒基线 `WB_BASE` 以及 `domain_background.md` 自动持久化至 `.grove/simbridge_cache/`；后续重启新 Run 时（`reuse_baseline: true`）`plumb_check.py` **0 秒直接加载复用双基线**，不再重复浪费基线训练和仿真时间。
5. **双基线分轨达标体系（神经网络时延减半 & 全 Case 不退化 vs 纯白盒超越 `M000`/`WB_BASE` vs 无限制摸高天花板）**：
   - 模型约束轨（`block_fit` / `arch_nas` / `data_feature` / `loss_calib` / `graybox_hybrid`）：追踪 `latency_ms <= M000 * (1 - latency_reduction)` 且全 Case `>= M000`；
   - 免训白盒轨（`whitebox_algo`）：零神经网络训练，冲击超越 `M000` 与 `WB_BASE`；
   - 无限制极限轨（`unconstrained`）：不设时延上限，探索真实仿真增益最高天花板。

---

## 2. Web 可视化与流程图四大痛点彻底根治（仅在 `simbridge` 内闭环优化）

| 历史痛点 | SimBridge v2 解决方案 |
|---|---|
| **`evoresearch` 节点摘要含大量先验套话**（如“复现 W0003”“基于 M001 验证假设…”） | `proposal.json` 强制要求 `change_tag` / `delta_vs_base` ≤ 16 字极简短语，且 `state.clean_change_tag()` 在代码层用正则自动剥离一切“复现/基于/参考 Mxxx/Wxxxx/Exxx/Hxx”前缀；节点卡片只展示**纯粹改动点 + 上报时延 + 仿真增益**（如 `频时分离深度卷积 · 1.15ms(-52%) · +0.84dB`）。 |
| **`blockfit` 帕累托前沿呈 90° 阶梯折线且所有点杂乱打标** | 弃用 `_scatter.py` 硬编码的直角阶梯折线（`step_d`），改用 `type: "progress"` + 连续数值横轴 `x: {"kind": "number"}` (`latency_ms`) + **`draw: "line"` 平滑直连折线**；被支配候选放入静默空心圆环 `attempts`（零文字噪音），**仅在帕累托前沿解上挂载 `milestones` 标签，直接写明 `Mxxx · <相对基线 M000 改了什么>`**。 |
| **多岛并跑时缺乏全局与分岛总览，两眼一抹黑** | 在 Overview 顶部置顶两张核心总览表：<br/>1. **`simbridge-islands-overview`（七大演化岛实时进展总览）**：一表看清每座岛在途任务、早停/快筛/全仿进度、岛内冠军相对于 `M000` 与 `WB_BASE` 涨跌、时延降幅%、全 Case 是否达标及一句话改动点；<br/>2. **`simbridge-sim-tiers-overview`（训练-仿真多级漏斗与基线/最优解总览）**：集中呈现 `M000`、`WB_BASE`、L0 FullTrain/早停、L1 哨兵快筛、L2 全量仿真，以及“时延达标最优模型 / 纯白盒最优 / 无限制摸高总冠军”。 |
| **跨泳道连线串来串去变成蜘蛛网** | `simbridge-graph` 彻底消除跨泳道斜向飞线：主干泳道（`plumb -> domain_bg -> M000 -> director -> R01 -> R02...`）、7 条独立岛泳道（**仅保留纯粹清晰的岛内父子演化树 `parent -> child`**）、Proxy 实验室泳道（`E -> E` 与 `E -> P`）各司其职，跨岛借鉴关系收敛至节点抽屉详情面板，画布清爽零交叉。 |

---

## 3. 十一大编译期专职角色（`methods/simbridge/agents/*.md`）

1. `plumber`：开局勘察双库或外部测试/仿真 Skill（`mfu-bottlenect` / `dl-sim` / `TRAINMCP`）契约，加载或测量双基线；
2. `domain_analyst`：撰写并持续迭代多 Block 共享业务与物理背景文档 `<work_dir>/commons/domain_background.md`（绑定 `domain_bg` 节点）；
3. `director`：高并发全局总指挥，按资源空闲度与 7 岛 ROI 持续并发铺开在途树分支、Proxy 挖掘与共享背景升级；
4. `scientist`：自由探索与通用离线 Proxy（`Script` 或 `LLM Diagnostic Skill`）锻造科学家；
5. `blind_assessor`：在物理屏蔽仿真真值的盲沙盒中按 `SKILL.md` 对候选导出包执行事前离线盲评；
6. `architect`：7 岛算法与模型演进工程师，按需调用时延工具一次上报 `latency_ms` 并填报极简 `change_tag` / `delta_vs_base`；
7. `train_runner`：完整训练流程调度与实时巡检早停官（支持本地/远程 GPU·NPU 与 `TRAINMCP`，保障进仿模型 100% Full-Trained，同时果断 Kill 无望发散训练释放卡资源）；
8. `sim_gatekeeper`：仿真准入海关审查官（拦截非 Full-Trained 模型、越界改动或时延违规，软准入放行合理创新与证伪探针，驳回自动打回原岛返修）；
9. `sim_monitor`：两级仿真执行监控官（支持 `Stage-1 哨兵 Case 快筛` 与 `Stage-2 全场景 Full Run`，兼容本地脚本与 `dl-sim` 等外部 Skill）；
10. `sim_analyst`：六维深度归因分析官，逐 Case 审计增益与退化并将每次真实仿真（无论涨跌）永久归档至 `benchmark/sim_archive/` 与 `commons/bulletin.md`；
11. `reporter`：基于客观统计脚本撰写阶段性与终版多岛战报及下一步研判（挂载于 `R01, R02...` 汇报节点）。
