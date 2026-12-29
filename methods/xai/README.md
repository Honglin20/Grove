# XAI 多方向白盒算法搜索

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

## 从第一批假设到首次复盘

1. **Scout** 读仓库和 Train 数据，在 `contract.json` 绑定评测、划定 `editable_paths`，根据任务提出初始方向和 `mechanisms`。每个方向的 `hypothesis` 和各条 `subhypotheses` 都是独立实验。要并行 8 个 Explorer，首批至少需要 8 条可执行假设。M000 展示参考模型分析和实测结果。
2. **Explorer** 在独立工作树验证一项假设，自主决定继续、交稿或证伪。可提出新机理，额外发现写入 `proposal.json` 的 `leads`。交稿用 `grove_done`，空出的编码位可以直接接下一条已有假设。
3. **Verifier** 在交稿后独立检查代码、推导、常数来源和实际机理，给出深化建议。通过后由 `run_eval.py` 正式评测 Train、Valid、Test。明确违规或运行失败才返修，受 `max_repair` 限制。
4. **Critic** 在首个白盒候选拿到正式成绩且仍有候选预算时即可启动，无需等另外 7 人。单次试验、审核通过、M000 出分都不能单独触发首次复盘。之后按储备不足、分支反馈、方向停滞或累计 `critic_every` 个新结果复盘，同一时间至多一个 Critic。可新增方向、跨方向融合、用 `mechanism_aliases` 合并同义机理，保留原始核验记录。所有方向均被证伪时可以直接报告负结果。全是执行失败且无可派假设时会请求干预。
5. **Reporter** 在候选总预算 `max_candidates` 用尽或收到 `[finish]`，且在途工作完成后汇总结果。0 表示不限制候选总数。报告给出 Valid 最佳、Test 冠军和相对 M000 的差距。

## 在同一节点里多次试验

Explorer 工单直接给出 `grove_watch` 的参数。每次改动后用 `run_eval.py --trial C001 --change "改动" --reason "依据"` 做可比验证。只在 Train 上分析原始数据和标定常数。每隔 `trial_review_every` 次（默认 6 次）或收益走低时复盘。只要能提出可验证的新判断，就可以继续任意多轮。收益饱和时交付最佳可复现版本，假设被推翻时写明 `outcome: disproved` 和 `mechanism_rationale`，可提前结束。

系统记录每轮实测值、历史最佳和可编辑文件快照。可用工单里的 `--restore-best C001` 主动恢复当前工单的最佳版本，未评测的修改需先处理。返修另开一段试验记录。Web 总览按节点显示试验进度，节点页显示实测和历史最佳两条曲线、改动与依据。只统计通过该入口执行的试验，私有 Train 探针不计数。正式排名只使用独立复测结果。

## 推荐与跨方向融合

以下是 `review_decision.json` 中的示例。`C007` 是 D02 已测且空闲的节点，`C004` 是另一方向的已测白盒候选。调度器从 C007 的快照派单，C004 只作融合参考。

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

省略 `parent_id` 时由调度器选择可用父节点。跨方向融合由 Critic 显式指定父节点与 `inspired_by`。指定 `M000` 可从头建树。同义标签用 `"mechanism_aliases": {"旧称": "统一名称"}` 表示，后续随时可以提出新机理。

`allow_deepen` 是 Verifier 的投入建议。合法候选照常评测和排名。反对继续的建议会结合相对父节点的正式 Valid 增益复核。连续停滞、收益低或已达到常规子节点数 `max_deepen_streak` 时，默认从 M000 换机理。若有新证据，Critic 可以在推荐中点名已测父节点，并写出 `continue_reason` 继续一次。可反复提出，但须遵守父节点独占、全局候选预算和用户收尾指令。

允许有明确推导的 `torch.fft`、`torch.linalg.solve` 和无权重的 `nn.Module` 接口。禁止暗藏神经网络推理、无物理依据的高维权重连乘或经验查表、篡改评测，以及探测隐藏数据。verifier 做语义审查。对必须禁止写入的文件，请同时配置 `run.workspace.protected_paths`。

## 数据、评测与产物

- **Train** 用于数据探测、残差分析和物理常数标定。`gated` 模式下，第一性原理方向从仓库与训练数据出发，开放文献方向和跳框任务可结合 WebSearch 与 `references/`。`off` 禁用内置参考资料。
- **Valid** 用于选父、方向排名与停滞统计。**Test** 用于最终排名与相对 M000 的结论。三集汇总分数在搜索期间可见，原始 Valid、Test 数据不得用于探测或标定。由于 Test 分数参与了诊断和最终选优，报告应披露这一点。
- `scripts/run_eval.py` 是唯一的子进程脚本。支持一次返回三集的 `eval_cmd`、含 `{split}` 的命令或 `split_eval_cmds`。缺少任一集会报错。若使用一次返回三集的接口，Scout 还需提供独立的 `trial_cmd`，例如 `["$GROVE_PYTHON", "evaluate.py", "--valid-only"]`。也可显式配置 `trial_split: train_holdout`、专用 `trial_cmd` 和 `trial_notes`，固定留出一部分 Train 并从标定中排除。无安全单集命令时须补全契约，禁止回退到三集。基线固定实测。子进程默认 `OPENBLAS_NUM_THREADS=1`、`OMP_NUM_THREADS=1`，保留显式设置。
- `panels.py` 用实测分数和独立审核结果生成三集轨迹、泛化对比、精度与物理常数个数的 Pareto 前沿、开放机理标签和单根多方向白盒演化树。

运行目录位于 `.grove/runs/<run_id>/`。

| 路径 | 内容 |
| --- | --- |
| `work/commons/problem_anatomy.md` | 仓库、训练数据与参考模型分析 |
| `work/commons/ledger.json` | 全量节点、三集分数与增益、审核结论、谱系、提交线索、待派假设及历次复盘 |
| `work/commons/strategic_review.md` | 最近一次 critic 复盘与规划 |
| `tasks/<id>/trials.json`、`work/trials/<候选>.json` | 本工单的试验历史及节点最新一轮工单的看板数据 |
| `tasks/<id>/verification.json` | 独立审核证据和分支潜力判断 |
| `work/evals/<id>/eval_result.json` | 实测的三集原始指标与 dB |
| `work/reports/final_digest.json` | 统计、比较表、最终冠军与 Pareto 前沿 |
| `work/FINAL_WHITEBOX_ALGORITHM.md` | 最终报告 |
