# XAI 目标导向可解释白盒算法搜索

`xai` 面向已有参考模型 `M000`、数据和离线评测入口的项目。交付目标是**推理过程完全可解释，正式 Test 精度达到用户目标**。探索阶段可自由选方法、换方向、组合方案、使用黑盒模型或任意参考资料。最终候选需通过独立白盒审核和正式评测。

## 快速启动

在 Grove 源码目录执行 `pip install .` 和 `grove install`。进入目标研究仓库，用 `/grove-prepare` 选择 `xai` 或参照下例创建 `grove.yml`，再运行 `/grove`。用 `grove serve` 查看实时看板。发送 `[finish]` 可停止新增候选，等待在途工作结束并生成报告。

```yaml
method: xai
run:
  max_parallel: 12
  workspace:
    protected_paths: [evaluate.py]
inputs:
  goal: "交付满足精度目标的可解释白盒算法"
  primary_metric: nmse
  primary_direction: min
  target_metric: 0.0
  require_beat_baseline: false
  max_whitebox_params: 0
  references_policy: always
  num_directions: 4
  max_concurrent_explorers: 8
  trial_review_every: 6
  max_candidates: 48
  eval_slots: 0
  max_deepen_streak: 100
  stagnation_patience: 3
  min_significant_gain_db: 0.15
  critic_every: 5
  max_repair: 2
```

`max_concurrent_explorers` 限制同时编码的 Explorer，`run.max_parallel` 限制全部 Agent。示例里最多 8 个 Explorer、12 个 Agent，余下的容量可供 Verifier 和 Critic 使用。`eval_slots` 单独约束候选正式评测并发，0 表示方法不另设上限。内部试验和正式评测都应申请 `eval_resources` 中指定的硬件资源。

## 精度验收

`target_metric` 用评测入口输出的主指标原始尺度。非零时，`min` 方向要求 Test 实测值小于或等于目标，`max` 方向要求大于或等于目标。默认值 0 表示未设置数值目标。只写文字目标时，系统不会自动推算阈值。默认不额外要求超越 M000，也不限制显式参数个数。需要时可显式配置 `require_beat_baseline` 和 `max_whitebox_params`。

通过独立审核的纯白盒候选在正式 Test 达标后，停止新增探索并等待在途任务结束。Valid 仅用于搜索。若预算用尽或手工结束，报告仍给出最佳可用候选并说明差距。`work/reports/final_digest.json` 记录 `target_metric` 和 `target_met`，后者为 `true`、`false` 或 `null`，分别表示达标、未达标或未设置数值目标。

## 从起始问题到多轮复盘

1. **Scout** 确认模型接口、评测入口和数据边界，用小批 Train 样本核对输入输出。在 `contract.json` 中用 `hypothesis` 和 `subhypotheses` 分配可独立回答的问题。问题只写要比较的现象，省去预设解法、实测结论和胜负预测。至少有一个问题在主要推测错误时仍有研究价值。要并行 8 个 Explorer，首批至少需要 8 个不同的问题。
2. **Explorer** 自选问题、方法和实现。可以忽略建议、换题、从头推导、微调或组合不同来源的方案，工作树的起始提交用于追溯。报告、共享算子、推荐读物都能跳过。只有遇到具体疑问才查相关条目，采纳关键前提时用另一批 Train 样本或独立对照复核。在 `derivation.md` 分开写实测结果、引用和分歧。能交付候选就提交，证伪且没有可用候选时用 `disproved` 记录证据。额外线索写入 `proposal.json` 的 `leads`。
3. **Verifier** 在交稿后独立检查最终推理代码的可解释性、推导/蒸馏依据、常数来源和实际机理，给出深化建议。通过后由 `run_eval.py` 正式评测 Train、Valid、Test。跳过 Scout 的报告或用证据推翻其判断均可。明确违规或运行失败才返修，受 `max_repair` 限制。
4. **Critic** 在首个白盒候选拿到正式成绩且仍有候选预算时即可启动，无需等另外 7 人。复盘要检查证伪记录和不同路线共用的前提。多个方向依赖同一未经证实的解释时，优先安排能推翻它的对照。之后按储备不足、分支反馈、方向停滞或累计 `critic_every` 个新结果多轮复盘，同一时间至多一个 Critic。每轮审视报告独立归档至 `work/commons/critic_reviews/Rxx.md` 并在总览看板的「历轮审视档案」与流程页里程碑胶囊（`R01 审视`、`R02 审视`…）中完整保留可查。可新增方向、跨方向融合、用 `mechanism_aliases` 合并同义机理，保留原始核验记录。
5. **Reporter** 在达到精度目标、用尽候选总预算 `max_candidates` 或收到 `[finish]` 后，等待在途工作完成并汇总结果。0 表示不限制候选总数。报告给出 Valid 最佳、Test 冠军和相对 M000 的对比。

### 一个分工示例

Scout 在一批样本上发现边缘误差较大，把批次、量级、测量方法和可能的原因写入可选报告。一份可选问题是“控制到最近导频的距离后，误差还随位置变化吗？”，另一个研究“采样密度相同时，改变观测范围对重建误差有什么影响？”。两人都能直接从仓库开工。即使第一项发现位置效应消失，第二项仍有独立价值。

工单直接给出目标、起始快照、可改路径、分集限制和试验入口。起始问题和推荐读物分开存放，只展示文件路径。即便旧的假设含有强结论，Explorer 也可以完全跳过。尚在运行或等待审核的同方向任务不作为停滞证据。

## 在同一节点里多次试验

Explorer 工单直接给出 `grove_watch` 的参数。每次改动后用 `run_eval.py --trial C001 --change "改动" --reason "依据"` 做可比验证。只在 Train 上分析原始数据、模仿/蒸馏参考模型和标定常数。每隔 `trial_review_every` 次（默认 6 次）或收益走低时复盘。只要能提出可验证的新判断，就可以继续任意多轮。收益饱和时交付最佳可复现版本，假设被推翻时写明 `outcome: disproved` 和 `mechanism_rationale`，可提前结束。

系统记录每轮实测值、历史最佳和可编辑文件快照。可用工单里的 `--restore-best C001` 主动恢复当前工单的最佳版本，未评测的修改需先处理。返修另开一段试验记录。Web 总览按节点显示试验进度，节点页显示实测和历史最佳两条曲线、改动与依据。只统计通过该入口执行的试验，私有 Train 探针不计数。正式排名只使用独立复测结果。

## 推荐、多白盒集成与渐进式去黑盒

以下是 `review_decision.json` 中的示例。`C007` 是已测且空闲的白盒精英节点（可来自本方向或跨方向全局最强候选），`C004` 是互补的已测白盒候选。调度器从 `C007` 的快照派单，并在工单中附带 `C004` 的精确提交哈希以便构建**多白盒精度加权集成、分段门控融合、多级残差级联（Residual Boosting）**或内部算子融合。

```json
{
  "recommendations": [
    {
      "direction_id": "D02",
      "parent_id": "C007",
      "inspired_by": ["C004"],
      "hypothesis": "在不同信噪比下，C007 和 C004 的误差是否互补？",
      "reason": "两方案在边界与内部子载波上的误差互补。"
    }
  ]
}
```

省略 `parent_id` 时由调度器选择可用父节点。跨方向或同方向互补融合/残差级联均可由 Critic 显式指定 `parent_id` 与 `inspired_by`。指定 `M000` 可从头建树。同义标签用 `"mechanism_aliases": {"旧称": "统一名称"}` 表示，后续随时可以提出新机理。

`allow_deepen` 是 Verifier 的投入建议。合法候选照常评测和排名。反对继续的建议会结合相对父节点的正式 Valid 增益复核。连续停滞、收益低或已达到常规子节点数 `max_deepen_streak` 时，默认从 M000 换机理。若有新证据，Critic 可以在推荐中点名已测父节点，并写出 `continue_reason` 继续一次。可反复提出，但须遵守父节点独占、全局候选预算和用户收尾指令。

- **高表达力结构化白盒算子**：除闭式解析算子（`torch.fft`、`torch.linalg.solve`）与标量常数外，允许在 `Train` 上提取具有明确数学/统计含义的结构化显式算子（如经验协方差收缩 Wiener 矩阵、SVD/KLT 正交基底、1D/2D 样条与有理曲线 GAM、显式分段规则与决策树、多白盒集成与残差级联），可在 `physical_constants` 中按 `shape` + `count`（有效自由度）或 `values` 登记。
- **非白盒中间方案** 可以采用任意技术路径。如实声明 `is_stepping_stone: true`、`checklist.pure_whitebox: false` 和 `remaining_blackbox` 后，可以评测和继续派生。只有最终推理完全透明、不依赖黑盒层和神经网络权重的候选可以交付。
- 严禁把未经机理化简的黑盒多层神经网络权重直接硬编码进 NumPy 伪装白盒、篡改评测或探测隐藏数据。对必须禁止写入的文件，请同时配置 `run.workspace.protected_paths`。

## 数据、评测与产物

- **Train** 用于数据探测、参考模型分析、蒸馏、拟合和独立对照，须排除保留的验证样本。`references_policy` 只控制推荐入口。默认 `always` 给所有方向提示，`gated` 按方向和重启模式提示，`off` 隐藏内置资料提示。三种策略下均能自主选择参考资料，也能全部跳过。
- **Valid** 用于选父、方向排名与停滞统计。**Test** 用于最终排名与相对 M000 的结论。Explorer 只能使用 Train 和验证反馈，Critic 和看板可见三集汇总，原始 Valid、Test 数据不得用于探测、蒸馏或标定。由于 Test 分数参与了诊断和最终选优，报告应披露这一点。
- `scripts/run_eval.py` 是唯一的子进程脚本。支持一次返回三集的 `eval_cmd`、含 `{split}` 的命令或 `split_eval_cmds`。缺少任一集会报错。若使用一次返回三集的接口，Scout 还需提供独立的 `trial_cmd`，例如 `["$GROVE_PYTHON", "evaluate.py", "--valid-only"]`。也可显式配置 `trial_split: train_holdout`、专用 `trial_cmd` 和 `trial_notes`，固定留出一部分 Train 并从标定中排除。无安全单集命令时须补全契约，禁止回退到三集。基线固定实测。子进程默认 `OPENBLAS_NUM_THREADS=1`、`OMP_NUM_THREADS=1`，保留显式设置。
- `panels.py` 用实测分数和独立审核结果生成独占整行的三集历史最优演化轨迹、泛化对比、方向归因、历轮 Critic 审视档案和单根多方向白盒演化树。
- 看板的「取舍」散点图由基座从节点上报的指标画出，基座不认识任何方法。每个已评测节点上报 Test 精度（带 M000 基线和目标；没有 Test 读数时上报 Valid），纯白盒候选另外上报推理耗时 `latency_ms` 和参数量 `params`（显式常数个数）。基座据此给出可切换的两张图「Test 精度 × 推理耗时」「Test 精度 × 参数量」并标出非支配前沿。M000 只作精度基线，渐进跳板剩余的黑盒不计入参数量，两者都不进这两张图。耗时取自评测输出的 `latency_metric` 键（默认 `latency_ms`；按 split 输出时带 split 前缀；`us`、`s` 自动换算成 ms），评测不输出耗时时只有「精度 × 参数量」一张。M000 与候选须在同一硬件、同一批量、同一预热和重复次数下计时，读数才可比。

运行目录位于 `.grove/runs/<run_id>/`。

| 路径 | 内容 |
| --- | --- |
| `work/commons/problem_anatomy.md` | 按需查阅的接口、Train 抽样观测及待验证解释 |
| `work/commons/whitebox_ops.py` | 可选白盒算子，使用前核对假设和实现 |
| `work/commons/questions/<候选编号>.json` | 可选的起始问题及来源 |
| `work/commons/refs/<方向编号>.json` | 当前方向的可选资料清单，有推荐且允许查阅时生成 |
| `work/commons/ledger.json` | 全量节点、三集分数与增益、审核结论、谱系、提交线索、待派假设及历次复盘 |
| `work/commons/strategic_review.md`、`work/commons/critic_reviews/Rxx.md` | 最近一次及历轮 Critic 瓶颈审视与规划档案 |
| `tasks/<id>/trials.json`、`work/trials/<候选>.json` | 本工单的试验历史及节点最新一轮工单的看板数据 |
| `tasks/<id>/verification.json` | 独立审核证据和分支潜力判断 |
| `work/evals/<id>/eval_result.json` | 实测的三集原始指标与 dB |
| `work/reports/final_digest.json` | 统计、比较表与最终冠军 |
| `work/FINAL_WHITEBOX_ALGORITHM.md` | 最终报告 |
