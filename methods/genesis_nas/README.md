# Genesis NAS

适合需要同时修改多个模块的神经网络架构实验。例如调整编码器内的特征混合器，同时让分类头适应新的特征分布。多个子任务共同产出一份整网候选，每轮只有一个候选进入整网评测。可从 [CPU 示例](../../examples/genesis-nas/) 开始。

## 一个候选如何产生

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
- 新候选在任一维占优且未被已有点支配时进入前沿。完全相等的点保留旧版本。可接受较低准确率和显著更小的模型作为下一轮起点，最终推荐仍优先考虑主指标。历史结果和拒绝原因留在 `state.history`，完整前沿见 `state.front`。
- 基线命令异常会进入 Attention，可修复环境后按原 run ID 恢复。改动被冻结的项目文件或配置后应另开运行。运行中的人工 Note 会随下一批工单传递。工单重派时核对 `dispatch`，同一节点的旧阶段结果不会替换新结果。

## 路径和交接

`module_root` 必须是独立目录，例如 `model`，不可用项目根。目录一律使用从项目根开始的正斜杠相对路径。用 `fixed_paths` 补充需要冻结的子文件或目录。同时用 Grove 的 `protected_paths` 保护评测入口。方法在快照交付后核对变更范围，不能替代操作系统沙箱，请只运行可信项目和评测器。

每个工单获得根到当前目录的 `CONTEXT.md` 链，按文件附前 4096 字符。可按指定版本查看完整文件。建议记录职责、张量接口、约束和子目录路由。整网拒收不会改变下一轮读到的说明。Manager 在 review 工单可修改自己目录下的说明文件。各角色的 [英文提示词](agents/) 定义了带派发编号的 `decision.json` 回执。

## 来源和实现范围

参考 [EvoX Genesis 的架构](https://genesis.evox.group/zh-cn/developer/architecture/high-level-design/)、[论文第 3 节](https://arxiv.org/pdf/2608.10450) 和 [上游角色定义 b3c0773](https://gitlab.com/emi-lab/genesis/-/tree/b3c0773561b58856f30e4af76af0f3089e8a590b/apps/evo_git/lib/evo_git/agents)。上游项目使用 AGPL-3.0。这里按 Grove 工单和 NAS 评测协议独立编写提示词及实现。只使用 Grove 调度、持久化、看板和恢复能力，无需运行上游服务。对冲突采用拒绝并重新规划，暂不做重叠目录的自动语义合并。
