# XAI v2 多方向白盒算法搜索

`xai` 面向无线接收机和科学信号处理等已有参考网络、数据和离线评测入口的项目。目标是在同一评测协议下找到可解释的数学算法，报告它与参考网络 M000 的实测差距。最终按 Test 选出白盒冠军，未超过 M000 时如实报告。

## 快速启动

在 Grove 源码目录执行 `pip install .` 和 `grove install`。进入目标研究仓库，用 `/grove-prepare` 选择 `xai` 或参照下例创建 `grove.yml`，再运行 `/grove`。用 `grove serve` 查看实时看板。发送 `[finish]` 可停止新增候选，等待在途工作结束并生成报告。

```yaml
method: xai
run:
  max_parallel: 12
  workspace:
    protected_paths: [evaluate.py]
inputs:
  goal: "推导可解释的信道估计方法，比较三集 NMSE 和相对 M000 的增益"
  primary_metric: nmse
  primary_direction: min
  references_policy: gated
  num_directions: 4
  max_concurrent_explorers: 6
  max_candidates: 48
  eval_slots: 0
  max_deepen_streak: 100
  stagnation_patience: 3
  min_significant_gain_db: 0.15
  critic_every: 5
  max_repair: 2
```

`max_parallel` 是宿主总并发上限。六个 explorer 同时编码时，给 verifier、critic 和评测留出额外槽位。`eval_slots: 0` 表示方法不另外限制候选评测数。实际吞吐取决于宿主与硬件。`max_candidates: 0` 表示不设候选总数上限。

## 谁决定做什么

1. **scout** 先读代码和 Train 数据，分析 M000 残差，在 `contract.json` 中绑定三集评测。`seed_directions` 中的每个 `hypothesis` 是一项实验，`subhypotheses` 是额外的独立实验列表。四个方向同时派六单时，至少要提供六项不同的假设。建议预备两轮，并让一半方向按第一性原理推导，另一半结合文献。
2. **调度器** 按在途任务数、已派数量和方向顺序补位。每个假设只用一次，优先处理可执行的 critic 推荐。派单时固定代码父节点、方向、单项假设及融合来源。非基线父节点在编码、审核、候评和评测期间独占。首批建树、独立备选实验与强制跳框可共享干净 M000，分别使用独立工作树。
3. **explorer** 只验证分到的一个假设。在 `proposal.json` 自检五项，提交 `derivation.md`。在 `leads` 字符串数组中记录额外线索、Train 证据与可验证的下一步。无需自行选父、协商或挂牌。交稿即释放编码槽，审核和评测独立进行。返修保留原假设与提交快照。
4. **verifier** 读取完整 Git 差异、推导、父链、同方向公式及历史得分，在 `verification.json` 中逐项核验推理是否透明、是否更换机理、是否针对残差、是否跳出平台、是否仅用 Train 标定。列出每个物理常数及七维算子强度。明确违规才交回 explorer 返修。审核材料格式错误则重派 verifier。
5. **critic** 在候选储备不足、分支潜力耗尽、方向停滞或每满 `critic_every` 次评测时复盘。读取 `commons/ledger.json` 的全部节点和线索，比较各实验的误差来源、数学算子和预期观测，排除实质重复，补充新方向或点名下一批任务。调度器只做确定性去重、配额与资格检查。
6. **reporter** 读取 `flow.py` 从内存导出的 `reports/final_digest.json`，分列 Valid 最佳与 Test 冠军，在 `milestone.md` 说明三集结果、完整公式、每个常数的物理含义及证据局限。Grove 将报告保存为 `work/FINAL_WHITEBOX_ALGORITHM.md`，最终交付指向 Test 冠军代码快照。

## 推荐与跨方向融合

以下是 `review_decision.json` 中的示例。`C007` 是 D02 已测且允许深化的节点，`C004` 是另一方向的已测白盒候选。调度器从 C007 的快照派单，C004 只作融合参考。

```json
{
  "recommendations": [
    {
      "direction_id": "D02",
      "parent_id": "C007",
      "inspired_by": ["C004"],
      "hypothesis": "把 C004 的后验方差用于 C007 的加权子空间求解，验证边缘残差是否下降。",
      "reason": "Train 边缘位置的误差方差更高。"
    }
  ]
}
```

省略 `parent_id` 时由调度器在本方向选择可用父节点，并可按七维算子画像选择互补来源。指定 `M000` 可从头尝试新机理。停滞时强制回到 M000，提供 `avoid_ids`。已占用、已封锁或来源不合法的推荐不能绕过约束。critic 应同时储备独立的干净起点方案。

## 微调与继续投入

| verifier 结论 | 后续行为 |
| --- | --- |
| 明确违规 | 给出文件、公式或数据来源证据，最多返修 `max_repair` 次。返修后重新审核完整差异。 |
| 合法微调且 `allow_deepen=true` | 照常评测。存在可信的高收益空间时保留深化资格，结合历史收益安排后续验证。 |
| 合法但 `allow_deepen=false` | 照常评测并参与排名，停止沿该分支深化，通知 critic 并安排干净跳框。 |

`is_micro_tweak` 只描述机理变化。`allow_deepen` 回答再投入一个探索槽是否值得。连续多次微调仍有小幅提升时，verifier 应要求更强的 Train 消融、稳定性或剩余误差证据。`max_deepen_streak` 是每个父节点的兜底次数，默认 100。`min_significant_gain_db` 用于统计方向停滞，单次增益较小不会单独封锁分支。

允许有明确推导的 `torch.fft`、`torch.linalg.solve` 和无权重的 `nn.Module` 接口。禁止暗藏神经网络推理、无物理依据的高维权重连乘或经验查表、篡改评测，以及探测隐藏数据。verifier 做语义审查。对必须禁止写入的文件，请同时配置 `run.workspace.protected_paths`。

## 数据、评测与产物

- **Train** 用于数据探测、残差分析和物理常数标定。`gated` 模式下，第一性原理方向从仓库与训练数据出发，开放文献方向和跳框任务可结合 WebSearch 与 `references/`。`off` 禁用内置参考资料。
- **Valid** 用于选父、方向排名与停滞统计。**Test** 用于最终排名与相对 M000 的结论。三集汇总分数在搜索期间可见，原始 Valid、Test 数据不得用于探测或标定。由于 Test 分数参与了诊断和最终选优，报告应披露这一点。
- `scripts/run_eval.py` 是唯一的子进程脚本。支持一次返回三集的 `eval_cmd`、含 `{split}` 的命令或 `split_eval_cmds`。缺少任一集会报错。基线固定实测。子进程默认 `OPENBLAS_NUM_THREADS=1`、`OMP_NUM_THREADS=1`，保留显式设置。
- `panels.py` 用实测分数和独立审核结果生成三集轨迹、泛化对比、精度与物理常数个数的 Pareto 前沿、七维算子热力图和方向泳道。

运行目录位于 `.grove/runs/<run_id>/`。

| 路径 | 内容 |
| --- | --- |
| `work/commons/problem_anatomy.md` | 仓库、训练数据与参考模型分析 |
| `work/commons/ledger.json` | 全量节点、三集分数与增益、审核结论、谱系、提交线索、待派假设及历次复盘 |
| `work/commons/strategic_review.md` | 最近一次 critic 复盘与规划 |
| `tasks/<id>/verification.json` | 独立审核证据和分支潜力判断 |
| `work/evals/<id>/eval_result.json` | 实测的三集原始指标与 dB |
| `work/reports/final_digest.json` | 统计、比较表、最终冠军与 Pareto 前沿 |
| `work/FINAL_WHITEBOX_ALGORITHM.md` | 最终报告 |
