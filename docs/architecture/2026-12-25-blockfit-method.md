# BlockFit 方法架构设计（定稿：轻量引导型单 Block 物理 × 硬件协同演化）

- 日期：2026-12-25
- 状态：**已定稿并实现**（`methods/blockfit/` + `examples/blockfit-synthetic/` + `tests/methods/test_blockfit.py`）
- 规范遵循：`docs/spec/grove-v3.md` Spec v3.2（`flow.py` 纯状态机；仅 import 标准库与 `grove.api`；分数与时延仅来自脚本/工具实测；全部角色提示词与工单为英文）

---

## 1. 设计哲学：轻量引导 + 关键点校验（拒绝机械死板的繁琐校验）

BlockFit 是一个**引导 Agent 持续深度挖掘的轻量 Harness**，严格区分“开放引导”与“硬性底线”：

1. **用户零负担，任务理解与工程分档全自动完成**：
   - **无需用户手写公式、特征说明或工况分档**：用户只需给出目标 `block_target`（如 `model.py::TransformerBlock`）、期望精度提升 `acc_gain`、block 时延降低比例 `latency_reduction` 以及 `research.md` 中硬件测量 skill 的路径。
   - **6 维引导式逆向挖掘（`domain_analyst`）**：Agent 自行阅读数据加载、预处理、stem/block/head、损失与评测代码，并用探针脚本探测真实 batch 与 block 入口张量，理清：① 模型解决什么无线问题与为什么这样设计；② 每个张量轴与每个特征通道的物理意义；③ 局部相关性（如相干带宽/时间/相邻天线）；④ 变换域稀疏性与低秩子空间（如 IDFT 时延 tap 集中度）；⑤ I/Q 复数代数结构；⑥ 背后信号/信道/噪声方程与物理工况切片（未定义分档时，`train.py` 自动按输入功率分位与局部序列平滑度/选择性生成物理工况 breakdown）。
   - **全自动耗时预估与多保真度实验划分（`auto_fidelity_plan` + `calib_plan.py`）**：`surveyor` 自动识别评测主指标、完整训练命令与 `EPOCHS_FULL`；`contract_check.py` 预热后实测稳态单步耗时与验证耗时，预估完整训练总时长 $T_{\text{full}}$，自动平衡优化器最小更新步数与墙钟成本划分 `rung1` / `rung2` 数据比例与 epoch 网格，无需人工指定。
2. **绝不把中间步骤写死**：
   - `domain_analyst`、`hw_analyst`、`planner`、`architect`、`reviewer`、`campaign_lead` 不设教条式的枚举/字段名打回重试，分类标签与物理假设均作为启发式视角，鼓励 Agent 自由挖掘和组合新结构。
3. **只在关键真值锚点做硬校验**：
   - **边界与公平性（`cand_check.py`）**：只允许改目标 block 范围，非 block 模块树与层数指纹不变，block 输入输出张量形状不变，FP32 前反向数值稳定，单 block 可静态导出测时。
   - **单 Block 实测时延（`export_block.py` + `profiler` / `latency_cmd`）**：前向 hook 抓取第一个目标 block 的真实输入，仅导出并测量该单 block 的时延与算子流水。
   - **原始全量数据硬验收（`scoring.acceptance`）**：最终必须在**原始完整数据集上跑满 2 个 seed（FP32）**，满足「2-seed 均值优于最强基线 $\ge \text{acc\_gain}$ 且每个 seed 不差于基线均值」**且**「单 block 时延 $\le L_{\text{target}}$」。反事实实验作为机理诊断证据写入报告与最优排序，不作机械门槛卡死有效结构。验收前永不停止（战役到期仅复盘升级），同时在 `src/grove/host/templates/SKILL.md` 加入全局 **Run-to-completion rule**。

---

## 2. 全流程拓扑

```mermaid
flowchart TD
  S["survey: 自动识别指标/全量入口/epochs 并构建 blockfit_harness"] --> CC["contract_check: 契约校验 + 稳态吞吐实测预估 T_full"]
  CC -->|"并行"| BF["base_full: 基线全量训练 ×2 seed"]
  CC -->|"并行"| DOM["domain -> domain_check: 6维任务/特征/公式逆向挖掘 + 数据探针"]
  CC -->|"并行"| EXP["base_export -> base_lat -> hw_analyst: 单block导出测时与瓶颈剖析"]
  CC -->|"并行"| CAL["auto_fidelity_plan 自动划分网格 -> calib -> calib_plan -> base_r2"]
  DOM --> DX["diagnose: 汇总 diagnosis.md"]
  EXP --> DX
  CAL --> DX
  DX --> PL["plan: 规划互补搜索谱系"]
  PL --> LOOP["search: 多谱系滚动异步演化 + 正交收益自动 merge"]
  LOOP -->|"propose -> cand_check ‖ review -> 单block测时"| R1["rung1 短训配对 Δ"]
  R1 -->|"前沿±1σ / d前1/3 / 慢启动配额"| R2["rung2: lr_scales×seed0 + 最佳lr×seed1"]
  R2 -->|"预测达标(P1) 或 扩展前沿(P2)"| FULL["原始全量数据 ×2 seed（并行可选反事实诊断）"]
  FULL -->|"未达标 / 战役复盘"| CAMP["campaign_lead 复盘与阶梯升级（不停机）"]
  CAMP --> LOOP
  FULL -->|"全量2-seed精度达标 + 单block时延达标"| DRAIN["drain: 等待在飞全量收尾 -> final_report -> Finish(accepted)"]
```
