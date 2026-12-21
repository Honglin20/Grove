# EvoResearch

同一轮研究中，每个 Worker 自己决定何时送审、复测、改代码、回退和交付。Researcher 收到完成报告即可补位，能从任何有正式结果的 Worker 派生新实验，包括分数较差但有研究价值的版本。先试 [CPU 示例](../../examples/evoresearch/)。

## 准备项目

在独立 Git 项目中，把待优化实现、固定评测器、任务文件、基线和 `grove.yml` 一起提交。已有 Pi 项目可从准备好的分支开始。Grove 用运行的根快照作为基线代码，读取 `base_branch` 同名目录中的证据，不切换分支。

1. 按 [research_template.md](upstream/research_template.md) 写研究目标、验收条件、提案策略、限制、实验条件和资源约定。开头用示例中的扁平标量格式。正文中的验收目标交由 Researcher 根据证据判断。
2. 按 [research_spec_example.json](upstream/research_spec_example.json) 定义两份闭合对象 schema 和 `directions`。每个主指标与标量数值辅助指标均必填，方向为 `min` 或 `max`。其他辅助观测在结果中为按实验顺序排列的列表，可选字段缺失时补 null。支持上游模板列出的内联关键字，正则表达式使用 Python 语法。
3. 用固定评测器生成 `<基线目录>/run-1/metrics.json` 等原始数据以及汇总的 `result.json`，写明递增的 `selected_runs`。启动脚本会按所选记录复算、校验并保存副本。基线的实际测量由准备阶段完成，启动时不会重跑。
4. 在 [grove.yml](../../examples/evoresearch/grove.yml) 配置方法、保护路径和资源。运行 `grove prepare` 查看内置目录，在宿主中使用 `/grove`。需要中途指导时用 `grove_note`，恢复时沿用原 run ID。

```yaml
method: evoresearch
run:
  max_parallel: 4
  workspace:
    protected_paths: [research.md, research_spec.json, baseline, evaluator.py]
inputs:
  research: research.md
  spec: research_spec.json
  baseline_dir: baseline
  evaluator: ["$GROVE_PYTHON", "evaluator.py", "--output-dir", "{output_dir}"]
  fixed_paths: ["evaluator.py"]
  guidance: "先排查测量噪声，再考虑改模型。"
```

评测器以受管脚本执行，必须接收单独的 `{output_dir}` 参数并在该目录写入 `metrics.json`。默认值与 CPU 示例一致。需要可选参数时在 argv 中放入单独的 `{profile}`，并设置例如 `profiles: {quick: ["--seeds", "3"], full: ["--seeds", "10"]}`。Worker 只能选择预设组。需要 GPU 时给 `run.resources` 配置对应资源池，再设 `inputs.eval_resources: {gpu: 1}`。

固定评测器、依赖脚本和固定数据应纳入 `fixed_paths` 并受 Git 跟踪。任务、规范和基线目录自动加入版本核验。也建议把这些路径写入 `run.workspace.protected_paths`。使用可信项目与评测器。工单的只读角色遵循提示词约束，文件核验不提供操作系统级沙箱。

## 调度与交接

- `max_concurrent_workers` 统计已被接收且未结束的提案，包含等待审查和排队的 Worker。缺省为 8。`max_parallel_evaluations` 单独限制正式实验，缺省跟随 Worker 上限。`run.max_parallel` 限制同时派发的 Agent 工单。
- `max_proposals` 控制累计提案数。`max_walltime` 使用 `ctx.wall_seconds`，含准备、等待和恢复间隔，接收提案时检查。两者到期均允许在途 Worker 收尾。`evaluation_timeout_seconds` 只限制单次实验。不要用全局 `run.budget.walltime` 代替提案期限。
- 每次派发只使用当前工单。Agent 在任务目录写入带整数 `dispatch` 的回执，通过 `grove_done` 的 summary 交接判断。方法按 run、Worker ID、轮次和提交 SHA 关联证据。Worker 的交接互相独立，子代可见父代交付摘要、报告和实验索引。Reviewer 只收到固定的研究背景、任务、提交与此前审查意见。
- 所有角色由同一 Grove 调度器派发。单个 Worker 每次最多一张在途工单。每次有新结果、调查结论或用户指导时，方法合并唤醒 Researcher。已有决策工单在处理时，后到消息留给下次。恢复由 Grove 重派被打断的工单，继续沿用已经入库的测量。
- Worker 可提交有理由的放弃报告。首版没有定向取消 Worker 的动作。保留 Grove 原有的整轮停止语义。跨工单依赖显式交接，恢复研究需要宿主重新接入。

## 回执和证据

| 角色 | 在任务目录交付 | 方法执行 |
|---|---|---|
| Researcher | `decision.json` 的 mode 为 propose、wait、refresh、attention 或 finish | 逐条校验 launch_worker 和 explore，反馈 ID 或拒绝原因。finish 需处理所有在途工作和新消息 |
| Worker | `decision.json` 的 action 为 request_review、revise、evaluate、rollback 或 complete_worker | 仅 implement 工单编辑工作树并由 Grove 保存快照。decide 阶段根据审查和实验决定下一步 |
| Reviewer | `review.json` 给出确切 commit、approved 或 changes_requested 和 findings | 只为本 Worker 的对应版本授权。代码变动须重新审查，复测可沿用批准 |
| research-explorer | `evidence.json` 提供 findings 和引用 | 调查结果以原问题返回 Researcher |

正式实验在批准的 SHA 上新建工作树，前后检查版本和冻结路径。每次尝试分配一个编号。可在 `.grove/runs/<run_id>/tasks/<task_id>/` 查看 `execution.json` 和 `run-N/` 中的日志、指标及原始产物。失败记录不计分。回退恢复选定成功实验当时的实现及保留集合，后续编号继续递增。交付前逐条重读选中证据，再按当前获批实现的保留成功实验聚合。归档工单保存 `report.md` 和完成者的 `result.json`。

Researcher 获取全部 Worker 的索引和主指标 Pareto 前沿，可以比较并列和前沿附近的候选。选择已完成者时 `grove apply` 指向该实现的快照。推荐 baseline 时保留当前项目，不执行 apply。实验档案独立保存在 run 内。

## 提示词来源和适配范围

根据 ZaberKo 的 pi-evoresearch 修改，见 [MIT 许可](upstream/LICENSE.md)。[upstream](upstream/) 保存四份原始角色、准备指引、任务模板、规范示例和动态消息及摘要源码。来源文件 `pi-evoresearch-main.zip` 的 SHA-256 为 `7a9cfb51dc542f22ccbc7d8cd0b1c6be2e782b869c3e4e87ec796a5f5ca0fce4`。

运行时只加载 [agents](agents/) 中的英文适配版。[生成脚本](../../tools/adapt_evoresearch.py) 从原文提取研究原则、提案策略、分工、审查清单、复测、放弃、报告和摘要指令，将 Pi 的工具调用、分支操作、会话刷新替换成 Grove 工单、版本与交接协议。[prompts.py](prompts.py) 组装动态消息。修改归档或适配规则后，从 Grove 仓库根执行以下命令。

```sh
python tools/adapt_evoresearch.py
python -m pytest tests/methods/test_evoresearch.py tests/methods/test_evoresearch_runtime.py
```
