# surrogate

为很慢的仿真器寻找**快速代理器或离线仿真器**。输入包括原始数据、多个 Case 与场景、一个或多个算法及其动作，以及这些组合下已经跑出的仿真输出；**起始仓库既可以已经带有一个基线实现（`M000`），也可以完全从零开始**。技术路线彻底开放——从仿真器源码推导出的解析近似、降保真/向量化/编译加速的离线仿真步、成对/列表排序学习、结构化世界模型、中间隐状态蒸馏、灰盒物理+残差混合或跨分支融合均可。**只看实测结果**：以排序一致性为主（全局优先，兼顾各 Case、最差 10% Case 与各算法），绝对精度为辅。

## 角色与流程

```mermaid
flowchart LR
    subgraph 开局并行
      Scout["Scout 数据/接口/基线探测与阴性对照"]
      Sim["Sim Analyst 仿真器第一性原理剖析"]
      Survey["Surveyor 问题机理文献调研"]
    end
    Scout --> R["Researcher 第一性原理开题与迭代规划"]
    Sim -.因果瓶颈/早期补仿真.-> R
    Survey -.正交方向.-> R
    R -->|"常规迭代 / independent 盲开题"| E["Explorer xN 隔离工作树自由实现"]
    E --> V["Verifier 核验机制和实验依据"]
    V --> S["score.py 受保护正式评测"]
    V -.退回依据.-> R
    S --> R
    V -.train_job.json.-> T["后台训练 脚本任务"]
    T -.定时器到点.-> M["Monitor 训练复查"]
    M -.继续/停止/停止并评测.-> T
    R -.training 决定.-> T
    T -->|结束| S
    R -.sim_jobs.json.-> J["慢仿真作业 后台托管"]
    V -.sim_jobs.json.-> J
    J -.新数据.-> R
    R -->|review 提问 / 周期脉搏| C["Critic 独立复盘与跳框审计"]
    C --> R
    R -->|收尾揭晓保留集| Rep["Reporter 最终学术报告"]
```

- **开局三路并行勘察**：Scout 区分**受保护评测器要求的外部调用契约**与**起始仓库 `M000` 中可能存在（也可能不存在）的现成基线实现**：若 `M000` 自带可运行基线，写出 `baseline.json` 自动触发 `M000` 官方计分并剖析其隐含假设以便后续跳出；若 `M000` 无现成实现（即使误开了 `measure_baseline: true` 也会平滑置回 `idle` 而非报错），直接按接口契约从零构建。Scout 同时用真值与打乱真值运行阴性对照（约 `1.0` / 约 `0.0`）。Sim Analyst 从第一性原理解剖仿真器的耗时内循环、关键中间因果量与固定随机种子结构；Surveyor 围绕问题数学机理调研正交方案。
- **Researcher**：拥有 100% 科研决策自由度（无家族配额、无偏离份额等硬拦截），结合仿真器因果机理、排序目标结构与实测错排规律持续挖掘新方向，并在有潜力的机理上多代深度迭代（`G1 -> G2 -> G3`）。
- **Explorer**：在隔离工作树里自由实现、自测并记录 `work/findings/`；开新方向或 `independent: true` 时只保留评测器要求的外部入口，彻底替换 `M000` 内部既有管线；深化父代时自动获取祖先链收益、同父兄弟成败以及后台训练权重继承（`$SURROGATE_WEIGHTS`）。
- **正式评测**：全方法唯一的脚本 `scripts/score.py`，在临时隔离目录中运行受保护评测器、计算排序与精度指标后立即销毁原始预测文件（防止保留集真值标签落盘泄漏）。Agent 不能自报分数。
- **Monitor & Critic**：Monitor 定时复查后台长训并决定续训或早停；Critic 在 Researcher 提问、自留 `[follow-up]` 或每新增 `review_cadence`（默认 6，设 0 可关）个实测候选时并行介入（无否决权），审计是否被既有基线锚定、是否陷入微调或过早放弃慢热路线，注入正交第一性原理方向。
- **Reporter**：收尾时才首次获得 `report_split`（如 `test`）泛化分数，撰写学术化 `FINAL_REPORT.md`，运行结果交付冠军快照（及训练权重路径）。

## 第一性原理挖掘新方向与广度/深度平衡

新根默认独立开题，不能带同伴快照。需要借鉴时显式给出 `sources`，不要设置 `independent: true`。独立工单减少已有方案提示，起始仓库仍可读。每份候选交单后立即释放编码名额，独立 Verifier 结合真实代码和实验依据返回 `direction.json`。用 `new` 登记独立机制，用 `deepen` 继续已核验父代的机制并沿用其机制名，用 `reject` 退回基线微调和重复开题。每个结论都须附证据。只有核验通过后才派发候选提交的训练、仿真或评测，并允许从该快照派生。退回计入尝试预算，不计入已核验方向。

在 `decision.json` 的 `backlog` 中列出已准备好的提案，格式同 `proposals`，槽位空出就会补位。`frontier` 仍用于保存待论证的想法。确有依赖才提交空计划，用 `wait_for` 指名在途候选、训练或仿真 ID。`ledger.json` 的 `load` 汇总可分配空槽秒、已分配槽秒与已完成任务的排队和运行时长。排队包括宿主派发开销，无法据此计算 GPU 硬件利用率。

- **兼容有无基线，坚决跳出既有方向**：无论 `M000` 是否提供现成基线实现，都不预设固定模型清单。新根方向要说明改变了什么假设，怎样验证。`family` 标签由 Researcher 自由命名。
- **多轮迭代培育慢热机理**：全景账本（`branches` 与 `search_map`）实时统计每条根分支的演化深度 `depth`、得分轨迹 `gain_curve`、最新状态摘要，并显式标出尚未拿到有效分的 `unmeasured_branches` 与仅拿到一次有效测量的 `shallow_branches`，避免把首版报错或未校准误判为机理证伪。
- **跨轮战略记忆、盲开题与互补融合**：`decision.json` 可通过 `strategy` 与 `frontier` 跨轮维护战略与待探新机理储备池；`"independent": true` 让 Explorer 在查阅同伴结果前自行推导假设和验证方案；`contrast` 统计各候选在冠军最差 10% Case 上的胜场（`worst_wins`），直接驱动跨分支 `sources` 融合。

## 后台运行与复查

研究范围由目标和证据决定。初步结果可以指导下一步，关键结论须经足够验证。评测、训练和仿真默认没有方法级截止时间。需要限制时可设置 `eval_timeout`、`train_timeout`、`sim_timeout`（例如 `"12h"`），已有显式配置继续生效。复查只唤醒 Agent 判断进展。宿主资源限制、停止指令和收尾策略仍然有效。长作业若无进展，需要结合日志判断是否终止。

- **后台托管长训（`train_job.json`）**：Explorer 可把产出待评测解法的长期计算一并交给后台。提交代码并写 `train_job.json`，名额立即释放；训练在持久目录 `work/training/T###/`（`$SURROGATE_RUN_DIR`）后台运行，按 `review_every` 定时唤醒 Monitor（Researcher 也可随时通过 `training` 介入）执行 `continue`、`stop` 或 `stop_and_evaluate`（写 `$SURROGATE_STOP_FILE` 优雅存盘退出）。训练完成后自动携 `$SURROGATE_WEIGHTS` 进入正式评测；候选总预算 `max_candidates` 满额时也会等在途探索与后台训练完成后再进入收尾。
- **后台慢仿真（`sim_jobs.json`）**：勘察、规划及探索角色可提交 `sim_jobs.json` 在后台补跑反事实动作或欠覆盖场景标签；`holdout_cases` 按词边界严格拦截，严禁进入仿真或训练命令。

## 学术化 Web 可视化看板

看板（`panels.py`）按双栏学术网格组织，所有数据点与表格行均绑定可点击的候选**锚点节点（Node Anchors）**：
- **Overview 总览**：4 项核心学术 KPI + 科学态势与复盘多标签简报 + **双图并列主视图**（左：含全部实测/失败候选散点锚点、全局与各根分支阶梯前沿、`M000`/目标参考线及突破胶囊的**多视图演进曲线**；右：含 `M000` 菱形基线、帕累托前沿与 $y=x$ 泛化对角线的**多维排序散点图**）。
- **Process 谱系**：按 G1 根方向分泳道聚类的演化谱系图（`G0..Gk` 代际列标、跨分支融合虚线、得分归一化节点尺寸、相对 `M000` 增益及勘察/复盘里程碑栏）。
- **Charts 深度诊断**：双栏并列的「机理模型族 / 根分支最佳综合分对比条形图（含 `M000` 基线与 $\Delta$）」+「根分支广度×深度分组图 / 父子单步跃迁 $\Delta S$ 棒棒糖图 / 族内得分分布图」，以及底部全宽「候选 × 最难 Case Kendall $\tau$ / 各算法跨场景 Spearman $\rho$ / 核心排序指标矩阵热力图」。
- **Tables 台账**：按官方综合分降序排列、高亮冠亚军与 $\Delta\text{M000}$ 的候选排行榜（多目标时支持分目标标签页），双栏并列的后台训练与慢仿真作业表，以及可点击跳转候选抽屉的研究日志。

## 评分

评测器在候选快照根目录运行，把预测写入 `$SURROGATE_PREDICTIONS`（或 argv 中的 `{predictions}`）CSV，列包含必填的 `case`、`algorithm`、每目标一对 `true_<t>` / `pred_<t>`，以及可选的 `split` 与 `unit_keys`。同一评分单元 `(split, case, algorithm, *unit_keys)` 的多行先取均值。

综合分默认为 `0.4·global_spearman + 0.3·case_kendall_mean + 0.1·case_kendall_p10 + 0.1·algo_spearman_min + 0.1·top1_hit`（常数预测记 0 分，Top-1 与 Regret 对并列预测严格顺序无关；当单算法单动作等场景下某分组在真值中本身不存在时，正权重自动按有效维度归一化，保证真值预测仍为 `1.0`）。研究期间 `report_split` 分数对所有 Agent 严格隐藏，仅在人类 Web 看板与最终 Reporter 阶段呈现。

## 接入项目

```yaml
method: surrogate
run:
  max_parallel: 8
  workspace:
    # 评测器与仿真器源码放入 protected_paths（可读不可改）；保留集数据同时放入 protected_paths 与 hidden_paths
    protected_paths: [evaluate.py, holdout/, sim/]
    hidden_paths: [holdout/]
inputs:
  data_notes: "原始数据、Case、场景、算法、动作与标签的位置和含义"
  sim_dir: sim/
  sim_notes: "如何跑一个 Case、单次耗时、算力与固定随机种子约定"
  targets: [y]
  unit_keys: [scenario, seed]
  holdout_cases: [c101, c102]
  max_concurrent_explorers: 4
  max_concurrent_sims: 4
  sim_resources: {sim: 1}
  max_concurrent_trainings: 2
  train_resources: {gpu: 1}
  review_interval: 1h
  review_cadence: 6
```

可直接运行 [合成示例](../../examples/surrogate-synthetic/)。运行期间可随时发送指导，发送 `[finish]` 触发优雅存盘收尾并生成终稿。

## 运行产物

| 路径 | 内容 |
|---|---|
| `work/ledger.json` | 全部候选、指标（不含保留报告集与评测目录）、根分支轨迹、逐 Case/逐算法信息、仿真与训练台账 |
| `work/findings/<候选>.md` | Explorer 的中途发现与可复用结论 |
| `work/training/T###/` | 后台训练的检查点、最终权重、进度日志与 `STOP` 文件 |
| `tasks/<id>/scout.md`、`sim_anatomy.md`、`survey.md` | 开局三路勘察报告（及可选 `baseline.json`） |
| `tasks/<id>/training_review.json`、`review.md` | Monitor 训练复查决定与 Critic 独立复盘报告 |
| `tasks/<id>/artifacts/` | 慢仿真作业产出的持久化数据 |
| `tasks/<id>/FINAL_REPORT.md` | 最终学术总结报告 |
