# SimBridge 在 Claude Code 中研究一个无线通信任务

每次运行专注一个问题。默认七个岛分别探索单个模块、整网 NAS、特征与数据、无时延约束的性能上限、白盒算法、物理损失和灰盒融合。每个候选保留父节点、改动和实验记录。同岛的下一轮设计可以在上一次训练完成前开始。跨岛通过共享资料、预测包和复盘交换信息。

## 启动

在 Grove 源码目录用当前 Python 环境执行 `pip install .` 和 `grove install`。在目标训练仓库中启动已配置训练、仿真 MCP 的 Claude Code。用 `/grove-prepare` 选择 `simbridge`，检查生成的 `grove.yml` 后运行 `/grove`。用 `grove serve` 打开看板。已安装旧版本的项目需要重新生成 Claude 角色文件。

以下配置举例研究一个接收机任务。将资源名、后端调用说明、真实场景标识和版本替换成项目中的值。凭据保留在连接配置中。

```yaml
method: simbridge
run:
  max_parallel: 1
inputs:
  goal: "改进接收机的整网结构，降低时延，核对各信道下的增益"
  agentic_train: true
  train_slots: 0
  sim_slots: 0
  poll_seconds: 60
  simulation_version: "receiver-data-v3-sim-v2"
  case_ids: ["EVA/slow", "EVA/fast", "TDL/slow"]
  execution_notes: >-
    可使用已授权的 GPU 服务器、NPU 集群和训练 MCP。
    从实际空闲且兼容的设备中选择。训练服务支持按标签查询、取日志、取产物和取消。
    仿真通过仿真 MCP 提交和查分，所有场景和 case 只读。
```

- `max_parallel` 控制可同时工作的 Agent 数。一个名额也能交替完成设计、提交和巡检。有多个名额时可并行设计。SimBridge 的 Claude 角色继承父会话已授权的工具与 MCP。宿主权限和项目保护规则仍生效。
- `train_slots: 0` 不给训练设置方法级并发上限。提交前按可用设备、显存、环境和排队情况选后端。直连设备先登记占用，其他运行和外部用户的实际占用仍需查后端。若希望同时使用本机和远程服务，另填 `train_cmd` 并保留 `agentic_train: true`。本地命令用 argv 数组，支持 `{out_dir}`、`{artifact_dir}` 和 `{seed}`。只用本地脚本时也可用 Grove 的资源令牌。
- 仿真代码放在仓库内时，启动前填写 `sim_dir`。其他 case 路径放入 `run.workspace.protected_paths`。外部目录用只读挂载，远程服务只授予读、提交和查询权限。Agent 可以分析代码、数据与场景，禁止改写 case。若未填 `case_ids`，按勘察结果或第一份完整基线锁定。全量结果必须覆盖完全一致的标识，缺项、多项或非有限值均不能入榜。要强制每个 case 不回退，开启 `require_all_cases_non_regression`。
- `sim_slots: 0` 从一个名额开始，白盒基线、哨兵和全量仿真共用。用真实任务探测下一个名额，排队或资源不足时收缩。窗口是下次可尝试的并发数，峰值只统计实际观察到同时运行的远程作业。匹配环境的近期稳定值可用于下一次运行，超过 24 小时重新探测。正整数可指定固定上限。更换数据、评测配置或仿真版本时更新 `simulation_version`。远程仿真缺少版本时重新测量基线。

## 巡检、返修与停训

1. 训练或仿真提交后，Agent 把后端、作业号和状态交还给 Grove。训练返回 `train_result.json`，仿真返回 `sim_monitor.json`。远程服务需支持持久作业号、按提交标签找回、查状态和取结果。训练还需提供日志及定向取消能力。仅支持阻塞调用的远程工具无法实现这一流程。
2. 一个脚本为整次运行计时，不占 Agent 名额。到期后复用训练角色，优先批量检查所有在途作业并写 `observations.json`。Claude 和 Grove 的调度循环需持续运行。远程提交和巡检工单各有 10 分钟操作时限，远程作业可继续运行。默认 60 秒是两轮巡检之间的等待时间，实际响应还受当前工单、可用 Agent 和 MCP 延迟影响。资源全忙时退避重查，仍可做分析、返修、免训练实验和下一步设计。
3. Agent 对照同阶段曲线、基线、目标变化、物理意义、代理指标和剩余成本自主决定早停。只取消本次实验对应的训练，确认退出后才归还设备。取消未确认时保持追踪。回执丢失先按提交标签找回，连续无法核实会请求人工处理。已确认失败的候选从原代码快照建立同岛返修子节点，最多返修 `max_repair` 次。基线失败需检查入口。
4. 只有完成完整训练且带有效指标和产物路径的神经网络候选才可进入仿真。候选可先做哨兵筛选，再做全量仿真。仿真结果和后续复盘分开保存，复盘失败会单独重试，无需重跑仿真。
5. 需要结束时在对话中发送 `[finish]`，让 Grove 等待在途作业并生成报告。强制停止本地调度或关闭 Claude 后，外部作业可能仍在运行，应在后端核对作业号。

## 人工复核

看板中的“资源与在途作业”显示设备池、最近观测、作业号和仿真窗口。岛内树的候选详情展示 case 增益、早停或失败原因、复盘和下一步建议。

每次运行以 `.grove/runs/<run_id>/` 为根目录。

| 路径 | 内容 |
| --- | --- |
| `work/benchmark/public_ledger.json` | 汇总基线及通过校验的全量仿真 |
| `work/benchmark/sim_archive/<model_id>/` | 按候选保存 `sim_record.json`、`sentinel.json`、`attribution.json`、`attribution.md` 及适用的失败和早停记录 |
| `work/commons/` | 共享业务分析、设备占用登记和候选产物索引 |
| `simbridge/models/<model_id>/train-<attempt>/train.log` | 本地训练日志 |
| `tasks/` | 原始工单、提交回执、巡检结果与报告 |

项目级 `.grove/simbridge_cache/` 保存基线和仿真容量。每个独立研究任务均应检查自己的评测版本和场景清单。
