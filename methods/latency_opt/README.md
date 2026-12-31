# latency_opt

在原算法的精度下限上，寻找实测端到端时延最低的实现。可以沿用原算法、换算法、训练或混合参考网络，也可以从头开始。方法不设置技术路线、探索比例、显著增益阈值、复盘频率或停滞早停。

## 运行

在安装了本版 Grove 和 NumPy 的环境里，把 [示例目录](../../examples/latency-opt/) 复制到独立目录，用 Git 提交初始文件。在项目根目录运行下面的命令，可先检查单次测量。

```sh
python evaluate.py --output-dir trial
```

项目准备好后，在支持 Grove 的宿主中运行 `/grove-prepare`、`/grove`。用 `grove serve` 查看运行。运行中可发送指导，也可以发送 `[finish]` 停止新增候选，等待在途工作结束。示例默认持续探索。需要一次短试时，可以自行设置 `max_candidates`。

## 接入项目

```yaml
method: latency_opt
run:
  max_parallel: 6
  workspace:
    protected_paths: [evaluate.py]
inputs:
  goal: "在指定设备上降低 predict(x) 的端到端时延"
  baseline: algorithm.py
  references: [references/network/]
  evaluator: ["$GROVE_PYTHON", "evaluate.py", "--output-dir", "{output_dir}"]
  accuracy_metric: nmse
  accuracy_direction: min
  latency_metric: latency_ms
  max_concurrent_explorers: 4
```

- 运行起始 Git 快照是 M000。`baseline` 告诉 Agent 原始入口在哪里，评测器决定如何调用。给每个工作树提供相同的依赖、数据和运行设备。参考资料不会改变精度下限。
- 评测命令在被测快照根目录运行。将结果写到环境变量 `GROVE_OUTPUT_JSON` 指向的文件，或写到 `{output_dir}/output.json`。文件顶层提供两个有限数值，例如 `{"nmse": 0.025, "latency_ms": 1.8}`。时延必须为正。也可在 argv 中使用 `$OUTPUT_JSON`。换入口时一并设置 `evaluator_path` 为项目内的评测文件或目录，并在 `run.workspace.protected_paths` 保护评测依赖。隐藏验收数据交给独立受控评测环境。
- 环境变量 `LATENCY_STAGE` 和可选命令占位符 `{stage}` 区分 `formal` 和 `confirm`。同阶段的所有版本使用相同样本、硬件、输入分布、批量和计时口径。建议复测使用独立样本。两阶段都必须计入准备输入、必要搬运、同步和输出转换。预热与重复统计由项目评测器负责。
- 同一次运行的正式评测与复测串行。用 `eval_resources` 申请运行配置中的设备令牌。训练和内部试验也要遵守资源租约，避免干扰计时。示例使用合成数据与 CPU，演示如何分离两组样本，依赖受信的本地代码。两组成绩都会进入研究档案，若需要未参与选优的最终测试，请另留一组数据。
- `latency_reduction` 默认为 0，不设目标。指定 0.8 时，合格时延小于等于 M000 的 20% 即停止新增候选。`max_candidates` 默认为 0，不限制总数。指定正整数时，计入所有已派发候选，包括失败和放弃。预算耗尽和目标达成分开报告。

## 搜索与选优

Scout 调查项目、参考实现和测量条件。Researcher 读取实验记录，自主安排并发提案，也可以只请求 Critic 独立调查。Explorer 拿到隔离工作树，可以查阅公开资料、改换思路、融合历史快照及进行任意多次内部试验。网络能力取决于宿主授权。每次交付保留研究记录和代码快照。运行中的建议会随下一张工单传递。

Agent 自报的内部试验结果仅供研究。Grove 在独立工作树直接调用项目评测器，方法没有附带运行脚本。基线先完成首测和复测。每个候选先做首测，精度过线且时延可能刷新纪录时，再在同一代码快照复测。两次精度分别与 M000 同阶段比较，允许相等。`min` 适合误差，`max` 适合准确率。两次时延取较慢值，严格更快才替换冠军。一次测得再快也无法弥补精度下降。

首测掉点、复测失败或未提速的实现保留在档案中，后续可以从它们派生。评测入口被修改的版本不能参评或作为起点。基线不可测时暂停，修复评测环境后恢复同一运行会重试该阶段。

## 查看与交付

- **历史最优解**按候选完成顺序绘制阶梯线，起点为 M000，点关联当时的冠军。两张主图都可以切换时延和加速比。最优曲线以复测后的基准计，前沿图以首测基准计。
- **帕累托前沿**同时比较所有有效首测的精度与时延。红色区域代表精度不合格。前沿解表保留两项指标都相同的不同方案。前沿成员可能无法交付。
- **谱系和记录表**关联节点、研究内容、代码、首测和复测。超过 Grove 单面板显示容量时看板节选，完整历史仍可在运行目录的 `work/ledger.json` 查看。
- **交付**使用运行结束时给出的 `grove apply` 命令，也可用 `grove apply <run_id> <code_task> --branch latency-winner` 导出。若冠军仍为 M000，保留原始项目即可。运行结束后打开 `run-page.html` 可离线查看结果。
