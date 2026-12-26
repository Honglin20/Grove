# BlockFit 方法架构设计（零预设先验 · 代码逆向业务挖掘 × 芯片亲和原创演化）

- 日期：2026-12-25
- 状态：**已定稿并升级零先验业务创新门控**（`methods/blockfit/` + `examples/blockfit-synthetic/` + `tests/methods/test_blockfit.py`）
- 规范遵循：`docs/spec/grove-v3.md` Spec v3.2（`flow.py` 纯状态机；仅 import 标准库与 `grove.api`；分数与时延仅来自脚本/工具实测；全部角色提示词与工单为英文）

---

## 1. 设计哲学：零预设先验 + 全仓代码挖掘业务背景 + 业务贴合原创硬门控

无线通信任务形态极多（信道估计、检测译码、CSI 压缩反馈、波束赋形与跟踪、DPD 射频非线性补偿、通感一体 ISAC、定位、链路自适应、调度与干扰消除等）。BlockFit **不提供任何固定的通信先验模板（如预设 OFDM/IDFT 套路）**，所有设计动力全部来自目标代码库与目标芯片的实测真值：

1. **从数据处理与全链路代码逆向还原通信原理与业务背景（`domain_analyst`）**：
   - Agent 逐文件阅读数据生成/读取、信号预处理、归一化/分帧、特征构造、`stem`、目标 Block、`head`、Loss 与评测代码，并用前向 Hook 抓取真实 Batch 与 Block 入口张量跑数值探针（`domain_probe.py`），输出完整的 **`business_context`（无线子领域与系统环节、解决的核心业务问题、数据处理步骤隐含的通信物理线索、原通用 Block 与业务逻辑的冲突点）**、逐轴/逐特征物理谱系（`feature_anatomy`）以及经真实数据验证的推导链（`CONFIRMED` vs `REFUTED`）。
2. **阶段 0 纯诊断型子模块消融，杜绝替代架构锚定（`surveyor` + `calib_plan.py` + `hw_analyst`）**：
   - `surveyor` 在 `blockfit_harness/ablations.py` 中仅实现 **纯诊断型子模块剥离/缩减探针**（如 `no_mixer`、`no_ffn`、`single_head`、`half_ffn_width`、`no_norm`），**严禁放入 ConvMixer/BatchNorm 等替代架构模板**。
   - 这批纯诊断探针仅用于：① 在冷启动期计算多保真度网格的 Kendall 排序相关系数 $\tau$、架构信噪比 SNR 与慢启动保护类别（`slow_start`）；② 在考虑芯片编译器算子融合后，交叉验证基线各子模块的真实墙钟时延占比。
3. **贴合业务背景的原创性硬门控 + 异构加速卡（NPU/GPU/XPU）全兼容 + 全量双 Seed 硬验收**：
   - **算力前业务原创门控**：`reviewer` 在分配加速卡（NPU/GPU/XPU 等）训练前核查代码是否真实兑现机理（`physics_ok`）、是否真正植根于代码挖掘出的业务背景而非套壳通用 CV/NLP 改法（`business_fit`），并打分架构创新度（`novelty: 1..5`，默认硬门槛 `min_novelty = 3`，可调至 `4`）。不贴合业务逻辑或通用微调直接在 `_gate` 拦截，并将驳回原因反馈给该谱系下一代 `architect`。
   - **全加速卡与目标芯片解耦**：训练侧通过 `train_resources`（如 `{"npu": 1}`、`{"gpu": 1}` 或 `{}`）与 `train_slots` 对接任意资源池，脚本层自动识别并同步 `BLOCKFIT_DEVICE` / 昇腾 NPU (`torch_npu`) / MLU / MUSA / XPU / CUDA / MPS / CPU；测时侧支持 NPU/DSP/ASIC/GPU 实测 skill 或 `latency_cmd`（配合可选 `latency_resources`）。
   - **单 Block 芯片实测时延与全量数据硬验收**：只导出并测量目标单 Block 静态 FP32 时延；最终必须在**原始完整数据集上跑满 2 个 seed**，同时满足业务贴合原创门控、2-seed 均值优于最强基线 $\ge \text{acc\_gain}$（单 seed 不差于基线均值）以及单 Block 时延 $\le L_{\text{target}}$。验收前永不停止。

---

## 2. 全流程拓扑

```mermaid
flowchart TD
  S["survey: 自动识别指标/全量入口/epochs + 构建纯诊断型 blockfit_harness"] --> CC["contract_check: 契约校验 + 稳态吞吐实测预估 T_full"]
  CC -->|"并行"| BF["base_full: 基线全量训练 ×2 seed"]
  CC -->|"并行"| DOM["domain -> domain_check: 零先验全仓数据处理与通信业务背景挖掘 + 张量探针验证"]
  CC -->|"并行"| EXP["base_export -> base_lat -> hw_analyst: 单block及诊断探针测时与芯片瓶颈剖析"]
  CC -->|"并行"| CAL["auto_fidelity_plan 自动划分网格 -> calib -> calib_plan -> base_r2"]
  DOM --> DX["diagnose: 汇总业务背景/物理推导/芯片瓶颈/保真协议至 diagnosis.md"]
  EXP --> DX
  CAL --> DX
  DX --> PL["plan: 立项业务机理×芯片亲和互补原创谱系（零预设兜底模板）"]
  PL --> LOOP["search: 多谱系滚动异步演化 + 正交业务机制自动 merge"]
  LOOP -->|"propose -> cand_check ‖ review(business_fit + min_novelty) -> 单block测时"| R1["算力前门控通过 -> rung1 短训配对 Δ"]
  R1 -->|"前沿±1σ / d前1/3 / 慢启动配额"| R2["rung2: lr_scales×seed0 + 最佳lr×seed1"]
  R2 -->|"预测达标(P1) 或 扩展前沿(P2)"| FULL["原始全量数据 ×2 seed（并行反事实机理诊断）"]
  FULL -->|"未达标 / 战役复盘"| CAMP["campaign_lead 复盘与业务原创方向升级（不停机）"]
  CAMP --> LOOP
  FULL -->|"业务原创达标 + 全量2-seed精度达标 + 单block时延达标"| DRAIN["drain: 等待在飞全量收尾 -> final_report -> Finish(accepted)"]
```
