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
    Scout --> R["Researcher 发散选题"]
    Sim -.报告/早期仿真.-> R
    Survey -.报告.-> R
    R --> E["Explorer xN 隔离工作树自由实现"]
    E --> S["score.py 受保护正式评测"]
    S --> R
    R -.sim_jobs.json.-> J["慢仿真作业 后台托管"]
    E -.sim_jobs.json.-> J
    J -.新数据.-> R
    S -->|首个实测/停滞/提问| C["Critic 误差归因与跳出局部最优"]
    C --> R
    R -->|收尾| Rep["Reporter 最终报告"]
```

- **开局三个勘察角色并行**。Scout 报告后 Researcher 立即开始规划，不等另外两个；Sim Analyst 和 Surveyor 的报告陆续进入后续工单。Sim Analyst 可以在开局就申请慢仿真，尽早补数据。
- **Researcher** 读取全量账本、各 Case/各算法指标、发现、复盘和仿真数据，决定下一批探索、仿真作业和复盘问题。每个提案都要写 `family`（模型族标签）。
- **Explorer** 在隔离工作树里自由实现，用工单给出的私有试评命令按官方同一套指标自测，可随时把中途发现写进 `work/findings/`。
- **正式评测**是方法唯一的脚本 `scripts/score.py`：在候选快照里运行受保护的项目评测器，读取预测 CSV，计算全部指标。Agent 不能自报分数。
- **Critic** 在首个候选实测后复盘一次，之后在 Researcher 提问、冠军停滞或自己要求 `[follow-up]` 时再介入。
- **Reporter** 在收尾时撰写 `FINAL_REPORT.md`，运行结果交付冠军快照（`grove apply`）。

## 保持发散，不在一个方向卡住

调度器只做三条确定性检查，违反时把具体原因退回给 Researcher 改正：

1. **开局广度**：第一批 k 个提案至少覆盖 `min(k, min_families)` 个不同模型族。已尝试的模型族不足 `min_families`（默认 4）时，每批至少包含一个新模型族。
2. **偏离冠军的份额**：在途探索与新提案中，至少 `min_divergent_share`（默认 0.34）的比例要从冠军所在分支之外起步（从 M000 或其他分支出发）。单个补位时按在途总量计算，所以仍然可以深挖冠军。
3. **停滞处理**：冠军连续 `stagnation_window`（默认 6）个实测候选未被刷新时，自动派 Critic 专门找跳出方向，偏离份额提高到至少 0.5。

模型族组合（每族尝试数、在途数、最佳分）与停滞计数都写进每张 Researcher 工单和看板。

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

综合分默认为 `0.4·global_spearman + 0.3·case_kendall_mean + 0.1·case_kendall_p10 + 0.1·algo_spearman_min + 0.1·top1_hit`，多目标取平均，可以用 `score_weights` 修改。Case 内预测为常数时，一致性按 0 计，不会白拿分。冠军按 `select_split`（默认 `valid`）选出，`report_split`（默认 `test`）只用于报告。由于选择集参与了选优，报告中会说明这一点。

Explorer 可以用同一套定义给任意 CSV 打分：

```sh
python methods/surrogate/scripts/score.py --predictions preds.csv --targets tput,jain --unit-keys alpha,seed
```

## 接入项目

```yaml
method: surrogate
run:
  max_parallel: 7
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
```

可以直接运行 [合成示例](../../examples/surrogate-synthetic/)：一个玩具调度仿真器，40 个 Case，3 个算法（pf 有 3 个动作），2 个固定随机种子；M000 是按算法取均值的平凡基线。运行期间可以发送指导，发送 `[finish]` 停止新增候选，等在途工作结束后出报告。

## 运行产物

| 路径 | 内容 |
|---|---|
| `work/ledger.json` | 全部候选、指标、模型族组合、仿真作业、复盘与日志 |
| `work/findings/<候选>.md` | Explorer 的中途发现 |
| `tasks/<id>/scout.md`、`sim_anatomy.md`、`survey.md` | 开局勘察报告 |
| `tasks/<id>/predictions.csv`、`output.json` | 正式评测的原始预测与指标 |
| `tasks/<id>/artifacts/` | 慢仿真作业的输出数据 |
| `tasks/<id>/FINAL_REPORT.md` | 最终报告 |
