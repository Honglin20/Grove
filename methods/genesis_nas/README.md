# Genesis NAS

适合需要同时修改多个模块的神经网络架构实验。默认 `mode: modules` 每轮协作实现一版。需要从同一个主干独立验证多种研究假设时，选 `mode: research`。两种模式共用递归分工、快照和执行资源。可从 [CPU 示例](../../examples/genesis-nas/) 开始。

## 研究模式

可直接使用[三轮研究示例](../../examples/genesis-nas/research.yml)，或在下方配置的 `inputs` 内增加或替换这些字段。CPU 示例中的 `short` 会训练 8 轮，`train` 会训练 80 轮。

```yaml
mode: research
max_branches: 3
try_combination: true
train_top_k: 1
probe_cmd: ["$GROVE_PYTHON", "evaluate.py", "short"]
train_cmd: ["$GROVE_PYTHON", "evaluate.py", "train"]
```

1. **建立对照。** 基线先做短训，在满足参数和延迟约束时保留完整长训成绩。短训门槛只筛研究候选。若基线超出硬约束，仍可从该提交开始研究，首个可行的长训胜者可以接替它。
2. **提出独立假设。** Manager 在 `propose` 读取当前主干、前沿、最近实验和人工指导，给出至多 `max_branches` 个假设或说明停止理由。每个假设从同一个 SHA 独立启动下文的递归分工流程。例如 Attention 和输入特征各为一个假设。互相依赖的形状适配应该放在同一假设下。不同假设允许修改同一文件，失败只影响所属候选。
3. **每个假设做整网短训。** 成功集成并验收后，独立运行 `probe_cmd`。固定数据划分、初始化策略、随机种子和训练步数由评测器负责。按越高越好的 `proxy_score` 比较，可将损失取负并相应设置 `proxy_threshold`。代理指标和长训主指标可不同。
4. **可选组合。** 同轮所有分支结束后，若至少两个通过筛选且还有预算，Manager 在 `select` 选择一对有互补理由的单项或跳过。关掉 `try_combination` 可省略此步。只集成同一主干上改动文件互斥的代码，不合并训练权重。两个单项可能各自更新了根 `CONTEXT.md`，组合从主干的根说明重新验收，由组合 Manager 整理新契约。其他文件按 Git 实际差异检查冲突。组合必须重复局部检查、验收和整网短训。组合失败或被拒，不影响原单项参选。
5. **统一筛选和长训。** 所有通过门槛的单项和组合按短训得分降序取前 `train_top_k` 个，平分按提案顺序，单项优先。候选即使略低于主干短训，也可获得长训机会。需要多复核一个候选时调大名额。长训命令必填，执行失败或违反硬约束会淘汰该候选，不自动递补。
6. **主干晋升。** 等所有长训结束后，先按主指标、再按次指标比较可行长训结果。完全相同保留旧版本。主干和模块说明一起更新。低精度但显著更快的模型可以保留在前沿，精度优先时主干不会随之切换。未长训的单项只进入实验历史。主干、长训 Pareto 前沿、全部整网实验分别在 `state.current`、`state.front`、`state.history`。每轮实际占用由 `run.max_parallel` 和各阶段资源令牌约束。

每轮 `max_nodes` 包括一个协调节点、每项的根 Manager 与执行子树、返工及组合节点。先保证每个假设至少一个 Manager 和一个 Executor。余量允许时预留一个组合节点，其余按提案顺序均分给各假设。至少需要 3 个节点。3 个假设各带 1 个 Executor 并尝试组合，至少需要 8 个节点。节点额度不限制脚本工单数量。

### 谁决定探索方向

每轮的协调节点 `coordinator` 使用 [Manager](agents/manager.md) 角色。它在 `propose` 工单里读取目标、当前主干及测量、版本化模块说明、人工指导、Pareto 前沿和最近的实验结果。默认最多提出 3 个可独立训练的假设，也可以少提或给出理由停止。示例测试固定了假设以便复现，真实运行由 Manager 选题。

例如首轮可以比较局部 Attention、输入多尺度卷积和窄 FFN。若实验显示 Attention 最有希望，下一轮也可以全部探索不同窗口大小或连接方式。代码限制数量和节点预算，拒绝空白与重复文本。对研究方向的差异性由 Manager 判断。需要引导方向时在 `goal` 写明优先级，运行中可通过 Note 补充指导。没有按模块强制分配名额的规则。

Grove 根据提案派发每个假设的 `plan` 工单。每个分支的 Manager 可以选择先调查、按目录继续拆分，或交给一个 Executor 完成。各分支独立推进，允许交叠训练，受并发和资源上限控制。等同轮所有单项结束后，协调节点才可能收到 `select`，判断是否值得组合。训练名额、晋升和归档由方法代码按照指标决定。

### 看懂流程图

- 每个整网版本只有一个节点。实线从实际采用的父版本出发，晋升后下一批实验直接挂在原获胜节点下。长训两项指标都与主干相同时保留原版本。卡片图中，“当前主干”和“曾任主干”共享中间泳道。其他候选放在上下两侧，位置不代表优劣。
- 单项卡片显示与本轮主干的短训分差。组合卡片显示相对本轮通过筛选的最佳单项的分差。两条虚线借用跨分支参考指示实际组合来源，节点名列出来源编号。整网实验表同时保留两种分差和长训成绩。
- 点击实验可查看它的工单。研究调度与模块分工表记录上级、目录和阶段。表格与谱系最多显示最近 1500 条，完整记录保存在运行状态中。

## 一个候选如何产生（默认模块模式）

1. Grove 为基线执行整网 `probe`。通过门槛后，若配置了 `train_cmd`，运行训练并记录比较点。基线超出约束仍可作为第一轮的代码起点，不能进入前沿。
2. 根 Manager 读取目标和当前版本的模块说明。每次规划可先派一次只读 Investigator，再把可独立实现的工作交给 Executor，或委派给严格下级目录的 Manager 继续拆分。
3. 同批任务从同一提交创建独立工作树。每个 Executor 只修改分配到的目录。Grove 保存快照后，脚本检查 Git 实际差异，验证增删、重命名两端与冻结路径，然后运行 `check_cmd`。
4. 同层全部成功后，在临时 Git 索引上按计划顺序应用二进制差异，写入带有基准和各个子提交的临时集成版本。私有引用 `refs/grove/<run>/integrations/<task>` 用于恢复。子任务完成次序不影响集成顺序。重复写入同一子树的计划会在分发前被拒绝。
5. 集成版本也须通过 `check_cmd`。上级 Manager 根据报告、实际差异和测试验收，可维护本目录的 `CONTEXT.md`。代码修改需要返工。失败时整批从原父版本重新规划，保留上轮子任务记录和原因。重试用尽或明确拒绝会向上级报告失败。
6. 根节点通过后，单独检出最终 SHA 做整网 `probe` 和可选训练。模块通过只代表可参与集成。整网指标决定是否接收为下一轮起点。达到轮次上限后，按主指标、次指标依次择优，推荐对应的 Grove 工单快照。推荐基线或没有可行解时无需执行 apply。

## 接口

在已有 Git 提交的项目中准备配置。模型代码与可训练组件放入同一目录树，固定数据、评测器和训练入口放在树外。以下配置采用 CPU 示例的命令。

```yaml
method: genesis_nas
run:
  max_parallel: 4
  workspace:
    protected_paths: [evaluate.py, grove.yml]
inputs:
  goal: "提升验证集准确率，保持两个模块间的接口"
  module_root: model
  check_cmd: ["$GROVE_PYTHON", "evaluate.py", "check"]
  probe_cmd: ["$GROVE_PYTHON", "evaluate.py", "probe"]
  train_cmd: ["$GROVE_PYTHON", "evaluate.py", "train"]
  max_rounds: 3
  max_depth: 3
  max_children: 4
  max_nodes: 40
  max_retries: 2
  primary_metric: accuracy
  primary_direction: max
  secondary_metric: params
  secondary_direction: min
```

命令使用 argv 数组，可使用 `$GROVE_PYTHON` 和 `$OUTPUT_JSON`。脚本从项目根执行，通过环境变量 `GENESIS_SCOPE` 获取本次的项目相对目录，向 `OUTPUT_JSON` 指向的文件写入 JSON 对象，正常退出。日志由 Grove 收集。命令、测量和回执分别位于对应任务目录的 `command.json`、`measurement.json` 和 `output.json`。失败时结合脚本日志诊断。

| 阶段 | 输出示例 | 使用方式 |
|---|---|---|
| check | `{"ok":true,"gradient_finite":true}` | 在叶子和所有合并点验证形状、数值稳定性、梯度或接口。只有布尔 true 通过 |
| probe | `{"proxy_score":0.76,"params":830000,"latency_ms":2.8}` | 对基线和整网快筛，可在这里做短训。始终提供 proxy_score，并提供启用的硬约束指标 |
| train | `{"accuracy":0.91,"latency_ms":2.9}` | 在独立干净检出上训练，须返回主指标。次指标优先用训练实测值，缺失时取 probe。重报的硬约束指标会再次检查 |

- `max_params`、`max_latency_ms` 缺省为 0，表示不设上限。`proxy_threshold` 是最低代理分数，缺省 0。`train_cmd: []` 关闭训练。此时基线 probe 有主指标则后续统一采用该键，否则全程比较 proxy_score。双目标都需给出有限数值，方向可设为 min 或 max。
- `check_resources`、`probe_resources`、`train_resources` 分别申请 Grove 资源令牌，默认均为空。需要 GPU 的阶段显式配置如 `train_resources: {gpu: 1}`，并在 `run.resources` 声明对应池。三个阶段的默认超时分别为 5m、10m、2h，集成使用检查阶段超时。单独的模块检查也可能并发占用资源。
- 基线不占 `max_rounds`。失败和被拒绝的整网轮次均占额度。根深度为 0。`max_children` 限制单批扇出。`max_nodes` 包含单轮根、所有子节点及返工新建节点，原节点重试不重复扣除。并发上限另由 `run.max_parallel` 控制。
- 模块模式下，新候选在任一维占优且未被已有点支配时进入前沿。完全相等的点保留旧版本。可接受较低准确率和显著更小的模型作为下一轮起点，最终推荐仍优先考虑主指标。历史结果和拒绝原因留在 `state.history`，完整前沿见 `state.front`。
- 基线命令异常会进入 Attention，可修复环境后按原 run ID 恢复。改动被冻结的项目文件或配置后应另开运行。运行中的人工 Note 会随下一批工单传递。工单重派时核对 `dispatch`，同一节点的旧阶段结果不会替换新结果。

## 路径和交接

`module_root` 必须是独立目录，例如 `model`，不可用项目根。目录一律使用从项目根开始的正斜杠相对路径。用 `fixed_paths` 补充需要冻结的子文件或目录。同时用 Grove 的 `protected_paths` 保护评测入口。方法在快照交付后核对变更范围，不能替代操作系统沙箱，请只运行可信项目和评测器。

每个工单获得根到当前目录的 `CONTEXT.md` 链，按文件附前 4096 字符。可按指定版本查看完整文件。建议记录职责、张量接口、约束和子目录路由。整网拒收不会改变下一轮读到的说明。Manager 在 review 工单可修改自己目录下的说明文件。各角色的 [英文提示词](agents/) 定义了带派发编号的 `decision.json` 回执。

## 来源和实现范围

参考 [EvoX Genesis 的架构](https://genesis.evox.group/zh-cn/developer/architecture/high-level-design/)、[论文第 3 节](https://arxiv.org/pdf/2608.10450) 和 [上游角色定义 b3c0773](https://gitlab.com/emi-lab/genesis/-/tree/b3c0773561b58856f30e4af76af0f3089e8a590b/apps/evo_git/lib/evo_git/agents)。上游项目使用 AGPL-3.0。这里按 Grove 工单和 NAS 评测协议独立编写提示词及实现。只使用 Grove 调度、持久化、看板和恢复能力，无需运行上游服务。对冲突采用拒绝并重新规划，暂不做重叠目录的自动语义合并。
