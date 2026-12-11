# 依据：三份外部材料和宿主实测

2026-12-10 ｜ 给 [grove-v3.md](../spec/grove-v3.md) 和 [methods.md](../spec/methods.md) 作依据。本文只记读到的事实和从中取用的东西，不含设计。

标注：**读到**是逐行读过源码或文档；**没运行**是这份代码在本机没有执行过；**实测**是在真实宿主上跑出来的。

## 一、Orca 的 prof-opt（v8）

〔读到，没运行〕`D:\Projects\Orca\workflows\prof-opt\workflow.yaml`（460 行）。只读，不复制实现。

| 事实 | 内容 |
|---|---|
| 节点 | 8 个：7 个 agent 加 1 个脚本（`po_gate`）。入口 `po_flatten` |
| 顺序 | `po_flatten → po_contract → po_baseline → po_propose → po_probe → po_gate`；`po_gate` 的 `loop` 回 `po_propose`，`report` 出环 |
| 失败去向 | 五个执行节点的 catch-all 去 `po_repair`；`po_repair` 的 `rerun` 回出事的节点，其余去 `po_report`；`po_gate` 的 catch-all 去 `po_report`；`po_report` 是唯一终端 |
| 节点输出 | 每个节点输出一个 JSON，带 `output_schema`（必填字段）。路由的 `when` 只引节点的 output |
| 输入 | 12 项：6 项必填（`project_root`、`model_path`、`latency_reduction_min`、`accuracy_budget`、`profile_chip`、`max_rounds`），6 项有默认值 |
| 工作区 | `<project_root>/artifacts/prof-opt/`，跨运行复用 |
| 后台训练 | 节点自己 `setsid` 拉起训练 wrapper 和 watchdog，自己做存活确认（pid 归属、`train.log` 出现），不等训练结束就输出 |
| 选卡 | agent 读设备占用原文选卡，`claim --idx` 加 O_EXCL 锁；满卡时节点原地等 |
| 收尾 | `po_report` 不杀在飞训练，每轮询不超过 60 秒，等全部到终态后判 winner |
| 规模 | 整个工作流 17,317 行：7 个节点 agent、18 个子代理、约 47 个脚本 |
| 平台 | 脚本依赖 bash、`/proc`、`setsid` |

早期记录里的「v5」「`po_full_train`」已经过时：现行是 v8，没有 `po_full_train` 节点，多了 `po_repair`。

## 二、FAST-Evolve

〔读到，没运行〕完整归档在 `D:\Projects\recap\references\upstream\fast-evolve-src\FAST-Evolve-HEAD\`，提交 `8a5842bd6ba5255a684a8dd3fa7f9f6a814d14ba`（2026-12-08）。更早的局部检出在 `references/upstream/fast-evolve/`，修订 `100005c8…`，只有算法核心。

### 2.1 它是什么

| 项 | 内容 |
|---|---|
| 规模 | Python 9,948 行：控制器 3,712、看板 1,347、hooks 1,117、数据层 1,010、安装 933、MCP 283、权限 277、工具函数 240。另有 skill 和 agent 模板 914 行，看板前端 3,685 行 |
| 依赖 | fastmcp、jinja2、ruamel.yaml、textual |
| 用法 | `pip install ./evo_trias`，`evotrias setup`（交互式安装）；任务写成一个 skill 目录，复制到 `.claude/skills/`；会话里 `/evolve evolve <任务>, 2 initial directions, 2 in parallel, 10 tasks` |
| 主会话 skill | 299 行。循环是 `check_convergence → tasks_to_create`，恰好派那么多后台执行者 |
| 执行者 skill | 296 行，18 条 CRITICAL RULES。执行者自己调 7 个 MCP 工具：选父、选参考、取 Notes 提示、取元指导提示，自己跑验证器，每次验证后记账，再蒸馏 Notes |
| MCP 工具 | 11 个 |
| hooks | 在 agent 派生时分配任务号并改写提示；并发闸门；权限（挡住读评测器源码和别人的结果） |

### 2.2 调度的三个阶段

〔读到〕`evo_trias/evotrias/evolve_ctrl/controller.py` 的 `check_convergence` 与 `_in_root_phase`：

1. 根阶段：只派根候选，总数不超过 `lineage_root_number`，在飞数补到并发上限。
2. 根屏障：根都派了、还有没跑完的，什么都不派。这是正常的等待，不是停止信号。
3. 演化阶段：根全部结束后，每完成一个补一个。

根阶段结束时成功和失败的根都算数。根阶段里选父没有父代、不取参考、不带元指导。演化阶段先看有没有指派给这个任务的元指导（锚是当前最优），没有才用谱系感知的选择器；成功池是空的时候父代为空。

### 2.3 算法参数

| 参数 | FE-HEAD | 备注 |
|---|---|---|
| 尝试次数 | 根候选 10 次，演化候选 3 次 | 第 2 次起只调试，不重新生成 |
| `p_migrate` | 0.1 | 旧的局部检出里是 0.2 |
| `max_total_tasks` | 50 | 配置类里写的是 100（`db/config.py`），MCP 工具的签名里是 50（`mcp/public_tools.py`）；用户不指定时生效的是 50 |
| `max_time_seconds` | 不设 | 运行级的时间上限，默认没有。所以上游的预算是任务数加时间两维， Grove 的 evotrias 只带任务数 |
| Notes 提示 | 最近 10 条 error，凑到 5 条 | 与锚相关的 positive 和 negative |
| 迁移池 | 各外谱系精英前 2 条 | |
| 平原检测 | 窗口 5、阈值 0、耐心 4 | 平原不是停止信号 |

完整的 16 项行为清单和逐项对照在 `D:\Projects\recap\docs\plans\issue-batch1\evotrias-parity.md`，使用体验对照在 `fast-evolve-compare.md`。

### 2.4 从它取用什么

- 取：打包安装的方式、可复制的示例任务、终端输出纪律（一条横幅，每 5 个任务一行进度）、确定性的运行总结、界面随运行自动起。这些是照着做，不搬代码。
- 不取：代码。发起人 2026-12-10 定了 evotrias 的算法自己重写，行为以 2.2、2.3 和那份 16 项清单为基准。

## 三、外部示例 grove-v5.1

〔读到，没运行〕`C:\Users\mozzie\Downloads\grove-v5.1.zip`，只读解包在临时目录，没有执行过其中任何代码。

| 项 | 内容 |
|---|---|
| 规模 | 5,161 行，其中测试 822 行。基座约 3,869 行。零第三方依赖 |
| 形态 | `methods/<名字>/{flow.py, manifest.yaml, agents/*.md}`，`step(state, events, ctx)` 返回派发或结束信号。和讨论定下的模型形状一致 |
| 基座 | SQLite 存储；手写的 JSON-RPC MCP 服务器，6 个工具（`init/step/resume/claim/exec/report`）；命令行镜像；`PreToolUse` 边界守卫；一份 agent 文件编译到三个宿主 |
| 与本设计的不同 | 脚本在 agent 的名额里经 `grove_exec` 跑，没有独立的脚本任务；flow 在状态事务之外做副作用；没有人工插入、输入校验、预算规则、等待、界面 |
| 平台 | 只适用 Linux：进程组、`/proc` 判活、冒号拼接的 `PYTHONPATH` |
| 许可 | 压缩包里没有 LICENSE 文件，出处没有核实 |

结论（发起人 2026-12-10 认可）：不在它的代码上演进，以我们的规范为准，把它当零件库，逐件读、验证、再移植。

值得逐件移植的：

| 零件 | 用在哪 |
|---|---|
| 资源令牌池：`tokens` 加环境变量模板，`BEGIN IMMEDIATE` 租借，持有者死了自动回收 | prof_opt 的训练选卡（规范 4.6） |
| 作业的等待与对账、监督进程的模式（POSIX 那一半在 Linux 上可用） | 后台作业（规范 4.6） |
| agent 中止的处理（子代理结束却没有报告） | `TaskFailed(aborted)`（规范 4.4） |
| git worktree 适配器：私有 ref、临时索引文件的脏快照、`--detach` | 隔离目录（规范 4.9，不在第一批） |
| `PreToolUse` 边界守卫，认领任务时绑定 | 评测隔离（待发起人定） |
| 一份 agent 文件编译到多个宿主的布局 | 宿主接入（规范 3.9） |
| `$GROVE_OUTPUT_JSON` 约定 | 脚本任务的输出（规范 3.3） |
| 遥测 | 记录（规范 4.10） |

## 四、宿主实测

〔实测，Claude Code 2.1.333，这台 Windows 机器，宿主模型 DeepSeek〕出自旧项目，记录在 `D:\Projects\recap\docs\verification\`：

- 各种 hook 在无头模式 下都会触发。
- 靠 Stop hook 连续续行不稳，取决于宿主模型听不听 skill；官方文档写有连续续行的上限。
- MCP 工具调用的超时默认约 28 小时；stdio 服务器有空闲窗口，约 30 分钟。
- 子代理的 Write 工具拒写文件名以 `REPORT`、`SUMMARY`、`FINDINGS`、`ANALYSIS` 开头的 `.md` 文件。
- 一次真实会话里出现过：工具调用超时后，宿主模型照着过期的预告把工单重派了一遍。

这些是在旧项目的接线方式下测的。新设计的循环换了样子，规范第十节列的 7 条都要重新测。

## 五、没有核实的

- FAST-Evolve 和 grove-v5.1 都没有运行过，行为全靠读代码。
- grove-v5.1 的出处和许可。
- FAST-Evolve 旧版与 FE-HEAD 除上表两处之外还有没有别的参数差异。
- Orca 的 prof-opt 没有在本机运行过，节点内部的脚本行为只读了 `workflow.yaml` 的注释。
