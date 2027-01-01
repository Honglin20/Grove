# surrogate

为很慢的仿真器寻找**快速代理器或离线仿真器**。输入包括原始数据、多个 Case 与场景、一个或多个算法及其动作，以及这些组合下已经跑出的仿真输出。技术路线完全开放：白盒规则、降保真或向量化重写的仿真器、世界模型、表格学习、排序学习、物理 + 残差的混合模型、蒸馏和集成都可以。**只看结果**：排序一致性为主，绝对精度为辅。

## 角色与流程

```mermaid
flowchart LR
    subgraph 开局并行
      Scout["Scout 数据/契约/平凡基线"]
      Sim["Sim Analyst 仿真器解剖"]
      Survey["Surveyor 公开方法调研"]
    end
    Scout --> R["Researcher 自主选题"]
    Sim -.报告/早期仿真.-> R
    Survey -.报告.-> R
    R --> E["Explorer xN 隔离工作树自由实现"]
    E --> S["score.py 受保护正式评测"]
    S --> R
    E -.train_job.json.-> T["后台训练 脚本任务"]
    T -.定时器到点.-> M["Monitor 训练复查"]
    M -.继续/停止/停止并评测.-> T
    R -.training 决定.-> T
    T -->|结束| S
    R -.sim_jobs.json.-> J["慢仿真作业 后台托管"]
    E -.sim_jobs.json.-> J
    J -.新数据.-> R
    R -->|review 提问 / 周期脉搏| C["Critic 独立复盘"]
    C --> R
    R -->|收尾| Rep["Reporter 最终报告"]
```

- **开局三个勘察角色并行**。Scout 报告后 Researcher 立即开始规划，不等另外两个；Sim Analyst 和 Surveyor 的报告陆续进入后续工单。Sim Analyst 可以在开局就申请慢仿真，尽早补数据；Surveyor 按五类异质机理（解析白盒、降保真离线仿真、表格+排序学习、结构化深度/世界模型、灰盒物理+残差）给出一快一慢的候选路线；Scout 会用真值当预测、打乱真值当预测做阴性对照，确认评分链路本身可靠（约 1 / 约 0）。
- **Researcher** 读取账本、根分支收益轨迹、各 Case/各算法指标、发现、复盘、仿真数据和后台训练进展，自主平衡广度与深度，决定下一批探索、仿真作业、训练去留和复盘问题。`family`（模型族标签）、`strategy` 与 `frontier`（待探新方向池）可选。
- **Explorer** 在隔离工作树里自由实现，用工单给出的私有试评命令按官方同一套指标自测，可随时把中途发现写进 `work/findings/`。需要长时间训练时交给后台（见下文），名额立即释放。
- **正式评测**是方法唯一的脚本 `scripts/score.py`：在候选快照里运行受保护的项目评测器，读取预测 CSV，计算全部指标。Agent 不能自报分数。
- **Monitor** 在后台训练到了复查时间时查看进展，决定继续（并设下次复查间隔）、停止或停止并评测。
- **Critic** 在 Researcher 提出 `review` 问题、自己要求 `[follow-up]`、或每新增 `review_cadence`（默认 6，设为 0 可关闭）个正式实测候选时并行介入，无否决权、不阻塞探索，专门审计广度/深度失衡、共同盲区与跨分支融合机会。
- **Reporter** 在收尾时撰写 `FINAL_REPORT.md`，运行结果交付冠军快照（`grove apply`），有训练权重时一并给出位置。

## 自由度与广度/深度平衡：不靠硬脚本，靠透明全景图与角色制衡

调度器不做任何模型族配额、偏离份额或停滞强拦的硬校验：不同路线成熟速度不同（白盒公式几分钟见分晓，深度世界模型或降保真仿真往往需要后台长训与 2–3 轮迭代），死板阈值会把搜索带偏。方法通过**客观搜索全景图 + 三线并行组合策略 + 独立 Critic 周期制衡**来持续产生异质新方向并平衡广度与深度：

- **三线并行组合（Researcher 自主调配）**：明确区分“机理层面的新方向”（从 `M000` 开辟解析白盒、降保真离线仿真、表格排序学习、图/序列深度世界模型、灰盒物理+残差等新根分支）与“分支深挖”（沿已有分支做有针对性的诊断迭代）：
  1. **深挖领跑分支**：在冠军分支边际收益（`gain_curve`）仍在爬坡时持续推进；
  2. **保护并培育慢热挑战者**：深度模型、世界模型或降保真仿真极少在 `gen=1` 就击败调好的表格基线；账本显式标出尚未拿到有效分数的 `unmeasured_branches` 和只试过一次的 `shallow_branches`，避免把早期报错或粗糙初版误判成方向证伪；
  3. **持续拓荒与跨路融合**：通过 `frontier` 持久维护待探异质方向池，结合 `independent: true` 盲开题打破既有特征/管线锚定，并在分支边际收益趋平时转向新机理与跨分支融合（`sources`）。
- **广度与深度全景图（`branches` + `search_map`）**：`flow.py` 在内存里确定性统计每个根分支的深度（`depth`）、尝试与实测数、得分轨迹（`gain_curve`），以及当前在途任务在冠军分支、挑战者分支、全新根方向与跨分支融合上的实时分布，随每张工单和 `ledger.json` 呈现。
- **逐 Case 对比（`contrast`）**：每个实测候选与冠军逐 Case 比较 Kendall τ，统计赢/输的 Case 数，以及在冠军最差 10% Case 上赢了几个（`worst_wins`），直接指示哪些互补分支值得跨树融合或路由集成。
- **独立盲开题（`independent: true`）**：从 `M000` 起步且在 Explorer 完成自己第一次私有试评前隐藏冠军、账本与同伴发现，防止所有探索收敛到同一套特征和假设。
- **非阻塞独立复盘（`Critic`）**：Researcher 可随时用 `review` 提问，此外每积累 `review_cadence`（默认 6）个新实测自动并行唤醒一次 Critic（无否决权），从第一性原理审视是否陷入单一分支微调或遗漏高潜力机理，持续注入正交新方向。

调度器只退回物理上无法执行的工单（如提案数超过空闲名额、引用不存在的快照、触碰保留 Case，或全空闲时交空计划）。同一次规划只纠正一次，再失败就请求人工关注。

## 后台训练：交出去跑，定时回顾

Explorer 确认训练确实能跑通（数据能读、loss 在动、检查点能保存和重载）后，提交代码并在任务目录写 `train_job.json`：

```json
{"argv": ["$GROVE_PYTHON", "train.py", "--out", "{run_dir}"],
 "resources": {"gpu": 1}, "timeout": "24h", "review_every": "2h",
 "signals": "热身约 3 个 epoch 后 valid case-Kendall 应超过 0.6；train loss 不动说明数据有问题",
 "watch": {"metrics_regex": ["valid_kendall=(?P<value>[0-9.]+)"]}}
```

- 训练在交稿后从 Explorer 的快照以**脚本任务**运行，不占 Agent 名额。`{run_dir}` 与 `$SURROGATE_RUN_DIR` 指向持久目录 `work/training/T###/`。除 `argv` 外各字段都可省略，缺省取 `train_resources`、`train_timeout`（默认 48h）和 `review_interval`（默认 1h）。并发上限为 `max_concurrent_trainings`（默认 2）。
- 训练代码需要：把检查点、最终权重和可读的进度日志写进 `$SURROGATE_RUN_DIR`；在安全点检查 `$SURROGATE_STOP_FILE`，文件出现时保存最佳检查点并以 0 退出；不使用保留 Case。argv 中出现保留 Case 会被拒绝。
- 每个训练有一个只会睡眠的定时脚本，到点后把训练交给 Monitor。Monitor 写 `training_review.json`：`{"decisions": [{"training": "T001", "action": "continue | stop | stop_and_evaluate", "next_review": "2h", "reason": "..."}]}`，没提到的训练按原间隔继续。Researcher 也可以在 `decision.json` 的 `training` 字段做同样的决定。
- 停止就是写 STOP 文件。训练正常结束或 `stop_and_evaluate` 后，候选自动进入正式评测，评测器通过 `$SURROGATE_WEIGHTS` 读取这次训练的权重；`stop` 的训练不评测，候选记为“提前结束”。
- 收尾时，排队中的训练被取消，运行中的训练收到 STOP 并有 `closing_grace`（默认 15m）时间保存退出，按时退出的会被评测，超时的不再等待。

## 慢仿真：额度不限，但要用得高效

- 任何角色都可以在任务目录写 `sim_jobs.json` 申请仿真：`{"jobs": [{"argv": [...], "cases": [...], "purpose": "...", "snapshot": "M000 或候选号"}]}`。作业在交稿后以**脚本任务**的形式后台运行，不占 Agent 名额，也不阻塞编码。argv 中的 `{out_dir}` 替换为持久数据目录，完成后写入账本的 `sims`。
- Explorer 申请的作业默认在它自己的代码快照上运行，所以可以先改算法，再看动作改变之后仿真输出如何变化。
- 并发上限为 `max_concurrent_sims`，资源令牌为 `sim_resources`，单次超时为 `sim_timeout`（默认 72h）。
- 作业的 `cases` 或 argv 中出现 `holdout_cases` 会被拒绝。保留 Case 的原始输入和标签请同时放进 `hidden_paths`。
- 收尾时，仍在运行的仿真作业会被终止。

## 评分

评测器在候选快照根目录运行，把预测写入 `$SURROGATE_PREDICTIONS`（或 argv 中的 `{predictions}`），格式为 CSV：

| 列 | 说明 |
|---|---|
| `split` | 可选，如 `valid` / `test`，缺省为 `all` |
| `case`、`algorithm` | 必填 |
| `unit_keys` 中的列 | 可选，如 `scenario`、`seed`、`alpha` |
| `true_<t>`、`pred_<t>` | 每个目标 `t` 一对 |

同一评分单元 `(split, case, algorithm, *unit_keys)` 的多行（例如逐 TTI 的输出）先取均值。每个 split、每个目标计算以下指标：

| 指标 | 含义 |
|---|---|
| `global_spearman` / `global_kendall` | 全部单元的全局排序一致性 |
| `case_kendall_mean` / `case_spearman_mean` | 每个 Case 内的排序一致性，再对 Case 求平均 |
| `case_kendall_p10` | 各 Case τ 的 10% 分位，反映最差场景 |
| `algo_spearman_mean` / `algo_spearman_min` | 每个算法跨 Case 的排序一致性，取均值与最差值 |
| `pair_acc` | Case 内成对排序的准确率，可用 `tie_rel` 忽略差距过小的对 |
| `top1_hit` / `regret` | 每个 Case 预测的最优方案是否真最优；归一化遗憾 |
| `mae` / `mape` / `r2` | 数值精度 |

综合分默认为 `0.4·global_spearman + 0.3·case_kendall_mean + 0.1·case_kendall_p10 + 0.1·algo_spearman_min + 0.1·top1_hit`，多目标取平均，可以用 `score_weights` 修改。Case 内预测为常数时，一致性按 0 计，不会白拿分。冠军按 `select_split`（默认 `valid`）选出，`report_split`（默认 `test`）只用于报告：研究期间它的分数从账本和所有工单中剔除，只在收尾时交给 Reporter，避免 Agent 间接在测试集上选优。由于选择集参与了选优，报告中会说明这一点。每次正式评测还输出选择集上逐 Case 的 Kendall τ，用于上文的逐 Case 对比。

Explorer 可以用同一套定义给任意 CSV 打分：

```sh
python methods/surrogate/scripts/score.py --predictions preds.csv --targets tput,jain --unit-keys alpha,seed
```

## 接入项目

```yaml
method: surrogate
run:
  max_parallel: 8
  workspace:
    protected_paths: [evaluate.py, holdout/, sim/]
    hidden_paths: [holdout/]
inputs:
  data_notes: "原始数据、Case、算法、动作与标签在哪里、什么含义"
  sim_dir: sim/
  sim_notes: "如何跑一个 Case、单次耗时、算力、随机种子约定"
  targets: [tput]
  unit_keys: [scenario, seed]
  holdout_cases: [c101, c102]
  max_concurrent_explorers: 4
  max_concurrent_sims: 4
  sim_resources: {sim: 1}
  max_concurrent_trainings: 2
  train_resources: {gpu: 1}
  review_interval: 1h
```

可以直接运行 [合成示例](../../examples/surrogate-synthetic/)：一个玩具调度仿真器，40 个 Case，3 个算法（pf 有 3 个动作），2 个固定随机种子；M000 是按算法取均值的平凡基线。运行期间可以发送指导，发送 `[finish]` 停止新增候选，等在途工作结束后出报告。

## 运行产物

| 路径 | 内容 |
|---|---|
| `work/ledger.json` | 全部候选、指标（不含报告集）、模型族组合、逐 Case 对比、仿真作业、后台训练、复盘与日志 |
| `work/findings/<候选>.md` | Explorer 的中途发现 |
| `work/training/T###/` | 后台训练的检查点、权重、进度日志与 STOP 文件 |
| `tasks/<id>/training_review.json` | Monitor 的训练复查决定 |
| `tasks/<id>/scout.md`、`sim_anatomy.md`、`survey.md` | 开局勘察报告 |
| `tasks/<id>/predictions.csv`、`output.json` | 正式评测的原始预测与指标 |
| `tasks/<id>/artifacts/` | 慢仿真作业的输出数据 |
| `tasks/<id>/FINAL_REPORT.md` | 最终报告 |
