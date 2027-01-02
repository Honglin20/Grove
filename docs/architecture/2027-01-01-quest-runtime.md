# Quest · 研究协作、后台实验与长程记忆

2027-01-01　｜　[研究目标、自动接入、独立探索与交付](2027-01-01-quest-design.md)　｜　方法目录 `methods/quest/`　｜　Grove 现状核对基于本地 `bdc1f6d`

**一个进程跑两天，不应占用两天的 Agent 名额。** Agent 选择问题、分析证据并作出判断。Quest 直接注册在 `methods/quest/` 下，用现有的 Grove 能力串起工单和实验，对核心基座（`src/grove/**`）零改动。

本文记录 `methods/quest/` 的运行期定案设计。研究在宿主在线驱动期间进行，沿用 Grove 现有恢复能力；宿主断开后持续派工不在范围内。

| 谁负责 | 定案职责 |
|---|---|
| 研究 Agent | `scout` 完成运行内 Phase-0 自适应接入与双起点建立；`Researcher` 制定全局方向、维护带条件备选与软预算预留、卡忙时调度 CPU 实验；`Explorer` 独立求解、实时广播转向并直接裁决训练复查（`review_train`）；`Critic` 审视共同盲点；`Verifier` 仓外沙箱核验独立性与冻结复测；`Reporter` 汇总证据与交付清单 |
| Quest (`methods/quest/`) | `flow.py` 驱动状态机、校验动态 `locked_paths` 与 `adapt_watch_argv`、按确认事件原子重绘 `work/` 只读视图与学术看板；仅附一个 100% 任务无关的训练包装脚本 `scripts/train_wrap.py` 与全局最多一个合并定时脚本 `review_tick` |
| 原项目或 Phase-0 适配 | 在不删除（`git rm`）原仓已有文件的前提下提供参考起点与空白起点，外部检查点与大权重统一落入 `work/attempts/<attempt_id>/` |
| Grove 与在线宿主 | 运行工单和后台脚本、管理工作树快照与设备租约、采集日志与曲线进度、推进事件、渲染面板并支持 `grove apply` 检出快照（`src/grove/**` 零修改） |

**对基座零侵入，全部机制在方法层闭环。** 读懂项目、跟踪假设、定向早停和沉淀跨范式记忆均由 `methods/quest/` 组织完成。

| 想了解的问题 | 直接阅读 |
|---|---|
| 谁确认起跑，谁直接复查，`train_wrap.py` 怎样安全停训让卡 | 第 1 节的训练包装、合并唤醒与 Explorer 直接复查 |
| 多名研究者怎样分工，转向后原问题怎么记账，卡忙时做什么 | 第 2 节的 `question_outcome`、CPU 补位、软预算预留与 `latency_opt` 衔接 |
| 并发 Agent 怎样避免写乱 `work/`，跨周交接如何追溯权重 | 第 3 节的双区 `work/` 内存架构，第 4 节的工作树裁剪免疫与 SHA256 清单 |
| 学术多范式看板展示哪些视图，如何零基座改动验收 | 第 5 节的面板契约与被动 Pareto 前沿，第 6 节的源码依据，第 7 节的验收清单 |

## 1. 先把一条长实验跑清楚

### 1.1 Explorer 确认启动，`train_wrap.py` 托管进程组，Explorer 直接复查

```mermaid
sequenceDiagram
    participant R as Researcher
    participant E as Explorer
    participant Q as Quest (flow.py)
    participant G as Grove
    participant W as train_wrap.py / 训练进程组
    R->>E: 自主开题或挑战给定假设
    E->>Q: 代码快照、question_outcome、attempt 配置与复查条件
    Note over E,Q: 交单后释放 Agent 名额；途中转向提前写 work/live/{cand_id}.md
    Q->>G: 派出独立脚本任务运行 train_wrap.py，按需挂单例合并 review_tick
    G->>W: 独立进程组启动，产物写 work/attempts/{attempt_id}/ 并流式透传日志
    W-->>Q: 阶段进度或单例 review_tick 到期事件
    loop 有复查信号或合并定时器到期
        G-->>Q: 交付 review_tick 或训练阶段完成事件
        Q->>E: 直接派发 Explorer 短工单 review_train（无需等待 Researcher 审批）
        E-->>Q: 结构化裁决 (continue / early_stop / diagnose)
        opt 裁决 early_stop
            Q->>W: 写入 work/attempts/{attempt_id}/stop.request (QUEST_STOP_FILE)
            W-->>G: 协同宽限期 + 进程组清理后干净退出（零崩溃误报，立即归还 GPU 租约）
        end
    end
    W-->>G: 终态退出与外部权重产物
    G-->>Q: 作业终态事件，计算权重 SHA256 与字节大小记入清单
    alt 正常完成且产物符合评测要求
        Q->>G: 派出独立验证脚本
        G-->>Q: 评分回执（高潜已验好解记入 deployment_candidates）
    else early_stop 或工程故障
        Q->>Q: 区分研究早停与故障（diagnose 派修复工单，早停归档反例）
    end
    Q-->>R: 更新只读视图与未决问题池，触发全局方向调度
```

**仅在涉及长训时给 Explorer**

> 核实有效的训练进展，长计算交给后台。留下本次尝试的标识、证据位置、值得复查的信号和最晚回看时间。尚未确认正式启动时直说。

**起跑确认只回答训练是否正常。** Explorer 用真实样本检查数据、一次有效更新、数值和进度是否正常，按需验证保存与重载。若每轮很短，观察前一两轮很有用。若一轮就要几个小时，首批有效更新与后续进度足以判断启动情况。此时不凭早期分数淘汰方案。

**唯一极简包装器托管长训，产物脱离工作树持久化。** 在现有 Grove 中，Explorer 通过 `grove_watch` 运行的短试必须收尾后才能交单。正式长训统一交给 `Task(kind="script")` 通过方法内唯一的 100% 任务无关包装器 `methods/quest/scripts/train_wrap.py` 从已确认的代码快照启动：
- **独立进程组与实时日志流**：`train_wrap.py` 在独立进程组中拉起候选训练命令，原样流式转发标准输出与错误流，供 Grove 原生采集心跳与曲线读数。
- **独立尝试目录免疫工作树裁剪**：检查点、曲线日志与最终权重统一写入 `work/attempts/<attempt_id>/`（不写进 `.grove/wt/` 临时工作树），即使工作树完结被裁剪，大权重依然完好保留，并避免把一场活着的训练移交失败后重复启动。
- **协同早停零误报**：`train_wrap.py` 轮询环境变量 `QUEST_STOP_FILE`（即 `work/attempts/<attempt_id>/stop.request`）。一旦收到早停指令，先发协同信号留出安全保存宽限期，超时后清理整个进程组，写出早停回执并以退出码 `0` 干净收尾——立即释放 GPU 租约，且绝不触发崩溃重试或假故障告警。

**短试通过和正式作业正常分开记录。** 尚在排队或初次启动代价很高时，可直接把首批更新放到后台。记录为“待确认”，收到实际作业的有效进度或首次 `review_tick` 到期后，由 Explorer 通过 `review_train` 短工单复核启动。优先沿用作者留下的判断条件，作者已转做其他工作时由同角色接手。只有进程号或心跳不能标成“正常训练”。卡在启动阶段则走 `diagnose` 故障修复。

**结束后校验哈希并直接接评测。** 退出成功仍由 `flow.py` 核对是否为 `early_stop` 回执，并校验权重文件存在性、计算 **SHA256 + 字节大小 + 重放命令** 记入 `work/artifacts_manifest.json`。合格版本直接独立验证主指标；免训练方案跳过训练直接评测。主线全程只验质量，不等时延测量。

**版本对应关系。** 一个研究问题可产生多个代码版本，一个版本可产生不同种子、训练长度和权重。以问题、代码提交（`code_task`）、训练配置及数据版本、种子、`attempt_id` 与权重 SHA256、评测协议区分结果。重试另有新 `attempt_id` 与新目录，复测另有测量号。旧作业晚到仍归旧版本，不能替换新版本的权重或覆盖其状态。

### 1.2 一份只读训练台账，单例合并唤醒与 Explorer 直接复查

**Grove 提供作业事实，`flow.py` 原子重绘，Explorer 直接裁决。** `flow.py` 汇总作业状态、心跳、退出回执与最新曲线读数，原子生成只读视图 `work/training.md`（Agent 只读不写，无需手抄 PID 或修改进程状态）。

| 每个在途尝试只保留必要信息 | 用途 |
|---|---|
| 研究问题、候选 `code_task`、`attempt_id`、日志与 `work/attempts/<attempt_id>/` 位置 | 能找到同一场训练、检查点与权重清单并准确续接 |
| 是否已核实启动、最后读数和时间、上次真实进展、早停或错误回执 | 区分排队、活动、疑似停滞、主动早停、失败和完成 |
| 预期变化、可比对照、上次 `review_train` 裁决及依据、下次复查时间 | 有信号可提前看，信号迟迟不来时按期核查，避免无人回看 |

**全局最多一个合并定时器（coalesced `review_tick`）。** 无论后台同时运行多少场训练，`flow.py` 在任意时刻最多只维护**一个**在途的轻量级 `review_tick` 定时脚本（不申请 GPU 租约、不占业务 Agent 名额），对齐所有在途训练中最早到期的复查时间戳。定时器返回或任一作业终态事件到达时，`flow.py` 统一扫描各尝试的最新增量，按尝试和已处理进度去重，合并同类复查需求后再按需重设下一拍 `review_tick`，彻底消除每场训练各挂一个轮询脚本的开销。

**训练复查由 Explorer 短工单直接拍板，不卡在 Researcher。** 一旦某场或几场在途训练到达复查条件或出现异常静默，`flow.py` 直接派发一张高优先级的 Explorer 短工单 `review_train`，**无需等待 Researcher 介入签字**。`review_train` 直接输出结构化动作三选一：
- `continue`：训练正常或仍在预热窗口，约定下一次观察信号与最晚回看时间；
- `early_stop`：有充分证据表明继续算下去难以改善主指标或回答当前假设，附明判据；`flow.py` 立即落盘该尝试的 `stop.request`，由 `train_wrap.py` 安全终止进程组并腾出 GPU；
- `diagnose`：发现数据加载卡死、数值发散或配置错误等工程问题，停训后转入针对性修复工单，不把工程故障误判为求解原理失败。

Researcher 不审批单次停训，只在全局方向规划时读取蒸馏后的复查结果与释放出的设备预算，保持战略层轻量高效。

**只给承担 `review_train` 的 Explorer**

> 继续算下去，什么证据可能改变结论？结合可比阶段、实现是否正确和剩余投入，在 `continue`、`early_stop`、`diagnose` 中作出裁决。不要用启动失败否定研究方向。记录判断依据和下一步。

**只问下一段计算还可能改变什么。** 对照可比训练阶段的 Train 与 Valid、变化趋势、预热和机制生效时机、剩余成本及待补位的备选实验。严禁用 Test、推理时延或统一的硬编码 epoch 分数线一刀切。确认 `train_wrap.py` 终态退出、Grove 归还 GPU 租约后，新实验立即补位。

### 1.3 优先处理故障，合并常规进度

| 观测 | 立即处理 | 何时需要 Agent |
|---|---|---|
| 正常训练，进度持续更新 | 日志、检查点和心跳写入 `work/attempts/<attempt_id>/`，低频更新进度 | 曲线出现需要判断的分歧，或到达 `review_tick` 约定的复查窗口 |
| 初始化失败、进程非零退出、明确致命错误 | 记录退出码、最后有效进度、关键日志、`attempt_id`。按作业终态归还租约并唤醒 `flow.py` | 确定性错误直接安排 `diagnose` / 修复工单，排在下一个可用名额，其他方向继续 |
| 训练有心跳但疑似不再推进 | 对照预期静默期、最近训练步与检查点时间戳，在 `review_tick` 到期时标出疑点 | 派 `review_train` 核实是否卡死（转 `diagnose`），不因单次静默盲杀正常长步长任务 |
| 主动早停（`early_stop`）退出 | `train_wrap.py` 凭 `stop.request` 协同清理进程组并写早停回执、退出码 `0` | 无需排障或重试；立即释放 GPU 租约，保留反例与已存阶段权重 |
| 返回成功但权重缺失、指标无效或样本不全 | `flow.py` 校验 `work/attempts/<attempt_id>/` 与评测回执失败，拒绝记入有效成绩与排名 | 只修损坏环节；已有合格权重（SHA256 校验通过）时优先重跑评测，避免重训 |
| 故障影响公共数据、评测器或共享设备 | 合并相同根因，暂停受影响的派发，标出受污染的读数 | 独立核查并修复公共依赖；无法自动恢复时返回 `Attention` 请求用户处理阻塞项 |

受控长训一律设 `max_retries=0` 关闭透明自动重试；确需重试时由状态机派发新脚本任务并分配全新 `attempt_id` 与独立目录，杜绝旧 `stop.request` 或残余文件串扰。

**所有 Agent 都忙时的例子。** 四个名额都在开发，后台训练因数据读取失败退出。在线宿主下次推进引擎（或等待器唤醒）时，Grove 核对退出并交付 `TaskFailed` 事件。`flow.py` 记下错误、释放租约供就绪脚本补位，并将 `diagnose` 工单排入就绪队列；首个空出的名额即可接手修复，全程无需常驻监控 Agent 占位。

### 1.4 一次集中复查的例子

假设三条路线同时在跑，单例 `review_tick` 到期后合并派发一张 `review_train` 短工单。以下只演示研究判断，不写成固定规则。

| 本轮台账变化 | 谁处理 | `review_train` 裁决与动作 |
|---|---|---|
| A 初期落后，仍在预热，验证曲线持续改善 | `review_train` Explorer | `continue`：继续训练，更新下次复查时间至关键机制生效阶段 |
| B 在可比阶段长期落后，新增消融与原预测相反 | `review_train` Explorer | `early_stop`：确认实现无误且继续算价值极低，`flow.py` 写 `B/stop.request` 安全停训让卡，归档反例 |
| C 刚交接，进程存活却无有效更新，已超约定启动窗口 | `review_train` Explorer | `diagnose`：确认卡在数据加载，停掉空转进程并派修复工单，保留原研究问题不被误判否定 |

B 与 C 的进程组经 `train_wrap.py` 退出并释放 GPU 租约后，`flow.py` 立即按 Researcher 预留的就绪备选提案派发补位实验，无需等待 Researcher 专门开会审批停训。

## 2. 让研究判断带动分工

**Researcher 专注全局战略，Explorer 拥有现场转向权与训练复查权。** Researcher 不被日常停训审批打断，集中精力审视跨范式盲点、挑战共同前提与统筹资源。为了防止 Explorer 现场转向后原问题不明不白地“被消失”，Explorer 交单时必须显式回报原分配问题的执行结局 `question_outcome`：
- `tested`：原研究问题已完成具有判别力的推导、反例构造或实测对照；
- `pivoted_before_test`：Explorer 在编码或初步探查中发现更有潜力的切口，在真正检验原假设之前已主动改道（同时提前在个人广播分片 `work/live/<cand_id>.md` 声明新方向，避免并发同伴重复转向同一路线）；
- `infra_blocked`：因环境、外部依赖或工程障碍未能完成对原假设的有效检验。

`flow.py` 收到交付后，仅将 `tested` 记入已验问题并关联实测证据；**凡标为 `pivoted_before_test` 或 `infra_blocked` 的原问题一律自动退回未决问题池（open pool）**，留待后续名额继续验证，同时把 Explorer 转向后的实际成果按新问题独立入账。

**资源说明只写一次。** 启动时将用户配置的设备、可用环境、并发限制整理到共享的 `work/RESOURCES.md`，工单只给路径。执行层仍由 Grove 资源池租约严格互斥，Agent 名额与 GPU/NPU 租约分别独立记账。

**让算力与名额时刻用在刀刃上。** Researcher 按以下四条调度机制组织推进，不设僵化打分公式：

- **维护 1–2 个带条件就绪备选（conditional ready-backlog）。** Researcher 每次规划除派发立即可跑的工单外，可额外留下 1–2 个注明前置生效条件（如“若某假设尚未被推翻且空出 1 张 GPU”）的备选提案。一旦 `early_stop` 或自然完结释放资源，`flow.py` 核对前置条件仍成立即可立即兑现派工，既消除空等规划的空窗，又避免静态长队列过期失效。
- **GPU 繁忙时优先派发 CPU 友好实验。** 当全部 GPU 租约均被后台长训占满、而业务 Agent 名额仍有富余时，Researcher 主动转向无需占卡的高价值工作：白盒数学推导与闭式解构造、已有模型在验证集上的残差结构与失败子群探测、灰盒特征/物理算子独立验证以及跨范式融合代码准备，让等卡时间持续转化为新原理和判别证据。
- **避免长训挤压关键短验证。** 若一次短评测能决定多条路线去留，优先保留最近空出的验证窗口。多卡任务长期凑不齐整组设备时，权衡等待整组空出与拆解单卡判别子问题，不靠无限填满单卡微调把新原理永久挤在队尾。
- **执行软预算预留（soft budget reserve）。** 在逼近时间、候选数或算力上限前，Researcher 与 `flow.py` 提前关闭新发散探索与新长训派发，预留安全预算窗口用于最终冻结版本的独立复测（confirm eval / `verifier`）与 `Reporter` 证据打包，防止被 Grove 硬预算截断在半途。

**纯质量探索，提速通过 `deployment_candidates` 直接组合 `latency_opt`。** 现有 Grove [限制同一项目的并行运行](../../src/grove/runtime/_engine_lifecycle.py#L98)，同一运行共享并发上限，且收尾 [`Finish` 会终止仍在跑的作业](../../src/grove/runtime/_engine_deliver.py#L285)。因此 Quest **彻底取消方法内的时延优化支线与跨目录双仓并行方案**，全程 100% 聚焦主指标质量突破。每当产出经独立验证的高质量好解（或兼具优良结构紧凑度的不同范式代表解），`flow.py` 将其记入 `deployment_candidates`（绑定干净 `code_task` 快照与 `work/artifacts_manifest.json` 权重清单），且收尾返回的 [`Finish(task_id=...)`](../../src/grove/api.py#L232) 始终指向优胜候选的 `code_task` 快照。需要推理提速时，用户直接执行 `grove apply` 检出目标快照并运行 Grove 内置的 [`latency_opt`](../../methods/latency_opt/method.yml) 方法。

**协调也有成本。** Researcher 和 Critic 按需分时介入，常规训练复查由 Explorer 短工单直通处理，只在真正需要研究判断时唤醒 Agent。

## 3. 数百次交接后怎样保留记忆：双区 `work/` 内存架构

### 3.1 状态机独占只读视图与单写分片隔离

**范围仅限本次研究，读写边界物理分离。** Grove 的工作区守卫允许活跃 Agent 在 `run_dir/work/` 下写入；若并发工单共同编辑同一份总结或账本，极易发生竞态覆盖。因此 Quest 将 `work/` 严格划分为**状态机独占重绘区**与**单写者可写分片区**，不建外部数据库、向量库或常驻记忆角色。

| 区域与路径 | 唯一写入者 | 读取者与用途 |
|---|---|---|
| **第一区：状态机独占只读视图**（Agent 严禁直接编辑） | | |
| `work/ledger.json` | `flow.py` 按确认事件原子写入 | 机器可读主账本：记录 Phase-0 `locked_paths`、候选谱系、研究问题池及 `question_outcome`、训练尝试、评测回执与 `deployment_candidates` |
| `work/research.md` | `flow.py` 从结构化交付件重绘 | 全局研究态势摘要：当前主指标最高点、已验求解范式、尚未挑战的共同前提、未决问题池与带条件就绪备选 |
| `work/training.md` | `flow.py` 汇总作业事实与复查裁决 | 在途后台训练台账：`attempt_id`、最新曲线读数、下次复查窗口与 `review_train` 结论。终态归档回实验记录 |
| `work/knowledge/index.md` | `flow.py` 从工单交付的发现字段重建 | 跨范式规律、可复用组件、反例与外部文献线索索引（按现象、假设与适用条件检索，不按白盒或网络分库） |
| `work/artifacts_manifest.json` | `flow.py` 校验产物落盘后生成 | 外部大权重与关键产物溯源清单：保存 `work/attempts/<attempt_id>/` 下权重的路径、**SHA256**、字节大小、来源工单与精确重放命令 |
| `work/RESOURCES.md` | Phase-0 初始化生成一次 | 静态环境、设备约定与并发边界，按需查阅，不写易过期的实时占卡状态 |
| **第二区：按候选 / 按尝试隔离的可写分片** | | |
| `work/live/<cand_id>.md` | 当前负责 `<cand_id>` 的单个活跃 Explorer | **实时广播分片**：即时发布早期实验现象与**中途转向声明（mid-order pivot notice）**；并发同伴与 Researcher 只读浏览 `work/live/*.md` 以免重复撞车转向 |
| `work/attempts/<attempt_id>/` | 对应 `attempt_id` 的单次训练脚本及 `stop.request` | **持久化训练产物目录**：存放检查点、训练曲线日志、外部权重及 `flow.py` 下发的 `stop.request`，在 `.grove/wt/` 工作树被裁剪后依然持久存活 |

| 保存内容 | 权威来源与更新方式 | 平时怎样读 |
|---|---|---|
| 任务事实与契约边界 | Phase-0 经 `verifier` 核实的双起点、`locked_paths`、划分协议与用户指令。变更追加版本，保留旧协议 | 每张工单直接带当前契约摘要与锁定文件列表 |
| 当前进展与问题池 | 主指标最佳版本、未决问题池（含因 `pivoted_before_test` / `infra_blocked` 退回的问题）、在途作业与软预算窗口。由 `flow.py` 维护 | Researcher 看全局概览与增量；Explorer 看本工单问题及活跃同伴的 `work/live/*.md` |
| 研究问题与谱系 | 关键假设、已有对照与反例、代码父代（`parent`）与跨范式借鉴源（`insp`）、`question_outcome` 和下一步 | 看哪条求解原理尚缺实证，按需展开祖先、借鉴来源与验证回执 |
| 实验、权重与证据 | `code_task` 提交、环境、命令、种子、`work/artifacts_manifest.json` 中的权重 SHA256 与字节数、原生回执与消融。历史数值不可改写 | 按问题、样本条件、范式、协议和节点回查，需要复核时直接按重放命令复现 |
| 可迁移的发现 | 观察、解释、适用条件、支持与反对证据、外部来源。正结果与负结果同等收录 | 相关时按索引推荐，允许质疑和更正；跨范式迁移后必须在新方案内独立实测 |
| 原始过程 | 每张工单的交付 JSON、详细报告、运行日志和 `work/attempts/<attempt_id>/`。按任务与尝试隔离保存 | 仅在排障、复现实验或核查争议时展开，聊天上下文不承担恢复职责 |

**事实与解释分开。** “`c017` 在固定开发集上把误差降到 −23.5 dB”是带回执和权重 SHA256 的客观事实；“增益来自抑制稀疏导频外推振荡”是可被消融推翻的解释；“暂缓该分支大网络扩增”是特定预算下的调度取舍。三者在结构化交付件中分字段记录，重绘摘要时绝不把未证实的猜想写成硬规则。

### 3.2 写入、无冲突合并与检索

1. **单写者交付，零共享文件锁争用。** Explorer 执行途中只在自己的 `work/live/<cand_id>.md` 广播早期信号与转向提示；正式交稿时将研究结论、`question_outcome`、新增可迁移发现与训练交接写入本工单专属目录（`task.dir`）的结构化交付件，绝不触碰 `work/*.md` 或 `work/*.json` 共享视图。
2. **仅按已确认事件原子重绘。** `flow.py` 在 `on_event` 内以已提交的 `task_id` / `attempt_id` 幂等去重，关联评测回执与权重哈希，先写临时文件再原子替换第一区的五份只读视图。编号、谱系边、耗时与 SHA256 由代码确定性生成；机理归因与证据冲突由研究 Agent 判断。
3. **转向不丢题，失败不销账。** 凡 `question_outcome` 为 `pivoted_before_test` 或 `infra_blocked`，原问题自动回到未决问题池并记录阻塞/转向原因；只有拿到实测或解析判别证据（`tested`）才关闭或派生下一问。
4. **先给紧凑索引，再按需取证。** 新工单首屏只给任务契约、当前要回答的问题、直接相关的正反证据索引和活跃同伴的 `work/live/*.md` 转向摘要。独立开题工单允许先自行推导，提交昂贵训练前再检索 `work/knowledge/index.md` 排查重复工作。
5. **历史可修正。** 新消融推翻旧解释时，在交付件中指明被更正条目，`flow.py` 重绘索引时保留原始实验读数并醒目标注“解释已更正”及反例出处。
6. **限制上下文随轮次膨胀。** 默认工单长度只与当前问题复杂度相关，不随累计工单总数线性增长。删除全部第一区派生视图后，仍可从持久化状态与工单交付件完整重建。

### 3.3 主动检索，选择性共享

鼓励主动搜索网络。检索围绕正在解决的科学或工程问题展开，无命中时继续第一性原理推导与实验。

**实验事实全量保留，外部资料按复用价值入库。** Agent 无需为搜索专门写文献综述；发现有迁移价值的外部推导、算法组件或反例时，在工单交付件中附两三句适用条件、验证方式与来源链接，`flow.py` 自动汇入 `work/knowledge/index.md`。

| 遇到的情况 | 怎样留给后来者 |
|---|---|
| 普通浏览、重复资料或未改变判断的内容 | 不必收录，已有条目直接按 ID 引用 |
| 找到新的问题分解、可用组件或值得检验的反例 | 在交付件登记来源、前提假设与最小判别实验，标记为外部线索供 Researcher 派工 |
| 关键实验采用了外部理论或开源实现 | 在候选交付件中注明出处与所改动的假设，便于独立复核 |
| 本地消融支持、限定或推翻了外部说法 | 关联本地评测回执与反例，明确适用边界；多人引用不会把未验证说法自动升级为事实 |

**同一次研究中的跨范式接力。** 白盒方向验证并提交“局部观测密度决定线性估计方差上界”及对应反例后，`flow.py` 更新 `work/knowledge/index.md`。黑盒或灰盒方向查阅稀疏观测条目即可引用该发现，在工单内声明 `insp` 来源后构造特征或损失消融；消融回执反过来更新原条目的适用边界。

### 3.4 不同工单默认带什么

所有角色默认拿到任务目标、`locked_paths` 修改边界、运行入口及用户最新指令（`Note`）。`work/RESOURCES.md` 与知识库给出路径按需查阅。

| 新工单 | 默认注入首屏 | 按需自行查阅 |
|---|---|---|
| Phase-0 `scout` | 仓库布局、挂载数据位置、静态 `hidden_paths`、非破坏式双起点与同划分开发基线要求 | 原仓训练/推理/评测源码与预训练权重信息 |
| 独立开题 Explorer | 原始问题、空白起点入口与自检、合法样本说明、活跃同伴 `work/live/*.md` 转向提示 | 原模型实现、已有冠军代码、`work/knowledge/index.md` 与网络搜索 |
| 分支深化或跨范式融合 | 待回答问题、父快照（`parent`）及借鉴快照（`insp`）、最近对照与反例、下一步判别条件 | 更早祖先、完整曲线日志、组件细节 |
| `review_train` 直接复查 | 原研究假设、`attempt_id`、可比阶段 Train/Valid 读数、`work/attempts/<attempt_id>/` 位置与预期信号 | 异常日志片段、完整学习曲线、当前就绪备选成本 |
| `diagnose` 故障修复 | 失败阶段、退出码、命令与环境、最小错误现场、最近可用检查点及已试修复 | 全量日志、早期环境差异 |
| Researcher 全局规划 | 最新有效评测与 `review_train` 汇总、未挑战的共同前提、未决问题池、活跃 `work/live/*.md`、GPU 忙闲态势与剩余软预算窗口 | 各分支详细报告、完整知识索引与 `deployment_candidates` |
| Critic / Verifier | 需质疑的共同假设或待核验快照/协议、仓外沙箱验证要求、可信回执与反例 | 作者解释与历史脉络（正式 Test 始终由受控环境隔离保管） |

**一次跨周交接示例（编号仅作说明）：**

> 问题 `Q12`：低信噪比下显式物理估计器能否替代大网络首段特征提取。`c017` 因张量广播错误失败（`infra_blocked`），已在 `c021` 修复。`c021` 在稀疏子群有显著优势（回执 `eval_031`），后台长训 `att_048` 产物位于 `work/attempts/att_048/`（权重 SHA256 已登记在 `work/artifacts_manifest.json`），切勿重复提交。若全量开发集优势成立，核验触发条件在预测时刻是否可观测；若消失，对比 `eval_031` 子群分布。

## 4. 多日运行的恢复与存储

- **分清三种断点。** Grove 运行状态负责哪些工单与脚本在跑、哪些事件已提交；`work/ledger.json` 与工单交付件负责研究问题池、谱系和判据；`work/attempts/<attempt_id>/` 负责数值训练从哪个检查点续跑。
- **外部权重免疫工作树裁剪并全量哈希溯源。** Grove 会及时裁剪已完成任务的 `.grove/wt/` 临时工作树（永久保留 `refs/grove/<run_id>/*` Git 提交图）。因此所有检查点与外部模型权重均落盘于 `work/attempts/<attempt_id>/`；每次训练或生成权重结束时，`flow.py` 强制记录文件的 **SHA256 校验值 + 字节大小 + 精确加载/重放命令** 到 `work/artifacts_manifest.json`，彻底杜绝“有代码快照但找不到对应权重或权重被静默覆盖”。
- **非破坏式代码树与 `Finish(task_id=...)` 直连优胜快照。** 因为 Phase-0 与所有 Explorer 工单均不执行 `git rm` 删除原仓既有文件，并由 `flow.py` 通过 [`CommitInfo.changed_files`](../../src/grove/api.py#L295) 拦截任何针对 `locked_paths` 的修改，每一份候选快照都保持完整的仓库兼容性。运行正常收尾时，[`Finish(task_id=...)`](../../src/grove/api.py#L232) 始终指向优胜候选的 `code_task` 快照，`grove apply` 可无损检出到用户工作区。
- **保存可重建的最小状态，恢复先对账。** `ctx.state` 保持紧凑可序列化；中断恢复时对账在途脚本、未决问题池与 `review_tick` 定时器，活作业继续等待，迟到旧回执不覆盖新状态。
- **控制磁盘增长与防止长期反馈偏差。** 依托 `work/artifacts_manifest.json` 的引用关系保留冠军、`deployment_candidates`、关键反例与活跃尝试权重；追踪开发集反复验证次数，正式 Test 读数与隐藏路径全程不进入任何研究记忆或共享索引。

## 5. 用户能看到什么：学术多范式研究看板

Quest 完全通过 Grove 标准面板接口 [`ctx.publish(panels)`](../../src/grove/api.py#L797) 与节点下钻接口 [`ctx.publish_node(node_id, panels)`](../../src/grove/api.py#L814)（遵循 [`panel-contract.md`](../web/panel-contract.md)）构建干净、克制的学术级多范式研究看板，不写自定义 HTML/JS，所有图表与表格均支持节点穿透审查：

| 面板定位 | 面板类型（`type`） | 核心学术视图与交互内容 |
|---|---|---|
| 核心指标总览条（`overview`） | `stats`（`pin: true`） | 钉住**当前最优主指标**（`best: true`，绑定 `metric` 自动计算相对 `M000` 基线的净增益）、**已验证候选进度**（`progress: true`）、**活跃/已探求解范式与未决假设数**，以及**在途 GPU 长训 / CPU 实验状态** |
| 范式聚类双边谱系图（流程画布） | `lineage` + `ctx.publish_node` | 按求解范式与独立起点划分泳道（`lanes`：`M000 基线`、`白盒推导`、`灰盒分解`、`黑盒学习`、`跨范式融合`）；**实线 `parent` 边**表达 Git 代码演化祖先（`parent_task_id`），**虚线 `insp` 边**表达跨范式机理或反例借鉴（`ref_task_ids` / 知识引用）；节点挂载 `metrics`、`stage`、`activity` 与徽标（`best`、`confirmed`、`deploy-ready`、`pivoted`）。点击任意节点按需加载 `ctx.publish_node` 子面板（消融对照、分组误差、学习曲线与权重 SHA256 清单） |
| 历史最优收敛轨迹（`charts`） | `progress` | 主指标随评测推进的历史最优阶梯线与全部单次尝试散点（`attempts`），自动叠加 `M000` 基线参考线、跨范式突破里程碑胶囊（`marks`）、早期离群极值断轴（`y.tail`）与停滞平台期（`stalls`） |
| 被动观测型 Pareto 前沿与拐点（`charts`） | `scatter`（多 `views`）+ `tradeoff` | 当评测器同时上报模型/计算复杂度（参数量、FLOPs 等）或推理时延时，通过面板 `views` 切换展示 **Primary × Complexity** 与 **Primary × Latency** 前沿散点，并配几何归一化 `tradeoff` 图自动标出权衡拐点（`knee`）。**严格保持被动观测属性**：绝不反向限制主线搜索、早停或主指标排名，仅辅助直观审视结构效率并挑选 `deployment_candidates` 移交 `latency_opt` |
| 范式广度、深度与增益归因（`charts`） | `bars` / `stems` / `distribution` | 前列候选相对 `M000` 的主指标排行对比（`bars`）、子代相对父代的单步净变化（`stems`），以及按求解范式分组的探索深度与得分分布（`distribution`），清晰归因增益来自原理跃迁还是局部精修 |
| 结构化学术台账（`tables`） | `table`（含 `row_nodes`） | 三张穿透式学术表格：① **假设与问题池表**（挑战的共同前提、所属范式、`question_outcome` 四态、判别证据）；② **候选与 `deployment_candidates` 表**（范式、父代与 `insp` 源、Valid 主指标、确认复测值、被动复杂度/时延、是否可直转 `latency_opt`）；③ **训练尝试与权重溯源表**（`attempt_id`、状态、最新读数、`work/attempts/` 路径、**权重 SHA256**、字节大小与重放命令） |

用相同研究预算下的最佳独立复测主指标增益、跨范式原理突破和零泄漏可重放交付衡量研究成效；工单总数、GPU 占卡率与知识库条数不作为成效指标。

## 6. Grove 提供哪些能力，`methods/quest/` 如何零基座改动闭环

### 6.1 可以直接借用的基座机制

以下按本地 `bdc1f6d` 核对。`methods/quest/` 仅导入 Python 标准库与 `grove.api`，对 `src/grove/**` 不做任何修改。

| 能力 | 源码依据 | `methods/quest/` 的利用方式 |
|---|---|---|
| 业务 Agent 并发和独立脚本 | [schedule.py](../../src/grove/runtime/schedule.py#L408) 的 `claim_agent_dispatches`，[脚本启动](../../src/grove/runtime/_engine_launch.py#L356) | `run.max_parallel` 管业务 Agent；后台长训（`train_wrap.py`）、独立评测与单例 `review_tick` 均走 `Task(kind="script")`；GPU 繁忙时空闲 Agent 名额无缝派发 CPU 实验 |
| 活跃子进程的交单限制 | [交单检查](../../src/grove/runtime/_schedule_done.py#L154) | 存在活跃 `subagent_watch` 会拒绝 `grove_done`。Explorer 短试收尾后交单，正式长训交由独立脚本执行 |
| 快照、多父合并与资源互斥 | [工作树及脚本参数](../../src/grove/runtime/_engine_launch.py#L106)、[作业预留](../../src/grove/runtime/_engine_launch.py#L211)、[ResourcePool](../../src/grove/runtime/resources.py#L353) | 从 `task:<id>` 快照启动并支持 `ref_task_ids` 跨分支代码融合（Phase-0 不删原仓文件保证合并无冲突）；脚本按声明整组租用 GPU 令牌 |
| 后台执行、日志流和终态对账 | [jobrun.py](../../src/grove/runtime/jobrun.py#L260)、[WatchSpec](../../src/grove/runtime/_contracts.py#L333)、[终态对账](../../src/grove/runtime/_engine_reconcile.py#L182) | `train_wrap.py` 原样透传实时输出以复用曲线采集；设 `max_retries=0` 由状态机精确区分正常完结、`early_stop` 回执与崩溃故障 |
| 宿主推进和有界等待 | [advance](../../src/grove/runtime/run.py#L250)、[wait_for_change](../../src/grove/runtime/_engine_watch.py#L125)、[Codex 驱动约定](../../src/grove/host/templates/CODEX_SKILL.md#L38) | 引擎推进或等待器唤醒时统一对账、投递 `review_tick` / 脚本完成事件并补位启动新脚本 |
| 状态事务、恢复与快照交付 | [事件事务](../../src/grove/runtime/_engine_deliver.py#L344)、[稀疏检查点](../../src/grove/runtime/store.py#L283)、[恢复运行](../../src/grove/runtime/_engine_lifecycle.py#L491)、[Finish](../../src/grove/api.py#L232) | 软预算预留保证在返回 `Finish(task_id=best_code_task)` 前完成冻结复测与报告，使 `grove apply` 直接落地优胜快照 |
| 保护核验、变更审计与面板发布 | [保护文件核验](../../src/grove/runtime/_guard_verify.py#L397)、[CommitInfo.changed_files](../../src/grove/api.py#L295)、[Method.adapt_watch_argv](../../src/grove/api.py#L930)、[ctx.publish](../../src/grove/api.py#L797) | 宿主静态 `protected_paths` / `hidden_paths` 之外，Phase-0 动态锁定的 `locked_paths` 由 `flow.py` 检查 `commit.changed_files` 严格把关，`hidden_test_paths` 由 `adapt_watch_argv` 拦截命令行访问；看板全量经 `ctx.publish` / `ctx.publish_node` 输出 |

### 6.2 如何根据进展唤醒一次研究判断（单例合并 `review_tick`）

**不改运行时，也不为每场训练派看门狗。** Grove 原生能[展示作业进度](../../src/grove/runtime/_activity.py#L121)与[曲线读数](../../src/grove/runtime/_contracts.py#L342)，并通过[方法事件与动作](../../src/grove/api.py#L586)在任意脚本完成时回调 `flow.py`。Quest 据此采用**全局最多一个合并定时脚本 `review_tick`** 的极简方案：

| 项目训练形态 | `methods/quest/` 的标准安排 |
|---|---|
| 免训练或短时训练 | 直接运行或单次脚本跑完后接独立评测，无需派发 `review_tick` |
| 天然分阶段可恢复训练 | 在约定阶段保存 `work/attempts/<attempt_id>/` 检查点并退出，直接用阶段脚本 `TaskDone` 唤醒 `review_train` 判断是否续训 |
| 连续长时本地训练 | 由 `train_wrap.py` 托管进程组连续运行；`flow.py` 维护全局**至多一个**轻量 `review_tick` 脚本（`resources={}`，零占卡、零占 Agent），按所有在途尝试最早到期的 `next_review_at` 睡眠返回，唤醒 `flow.py` 检查曲线增量并按需直派 Explorer `review_train` 短工单 |

`review_tick` 本身只负责按期产生一次干净的方法唤醒事件，绝不在脚本内写死任何启发式早停阈值——所有科学去留仍由 `review_train` 的 Explorer 综合判断。

### 6.3 谁决定停，怎样只停对应的一次训练（唯一包装器 `train_wrap.py`）

**Explorer 短工单直接决定早停，`train_wrap.py` 精确清理单次进程组。** 现有 [`grove_watch` 停止操作](../../src/grove/runtime/_engine_watch.py#L239)仅限工单内部子进程，[整次运行停止操作](../../src/grove/runtime/_engine_control.py#L463)则会终止全局。Quest 不触碰这两个接口，仅靠方法内唯一的通用脚本 `methods/quest/scripts/train_wrap.py` 即可安全闭环：

- **唯一身份与独立停止文件**：每次训练分配全局唯一 `attempt_id`，通过环境变量注入 `QUEST_STOP_FILE=<work_dir>/attempts/<attempt_id>/stop.request`。重试一律新建 `attempt_id`，旧停止文件绝不波及新作业。
- **协同保存宽限期 + 进程组兜底终止**：当 `review_train` 裁决 `early_stop`（或 `diagnose` 需终止卡死进程）时，`flow.py` 原子写入对应的 `stop.request`。`train_wrap.py` 检测到该文件后，先向其建立的独立训练进程组发送温和终止信号并等待协同保存宽限期（供支持信号或轮询 `QUEST_STOP_FILE` 的训练循环落盘检查点），宽限期满后彻底清理整个进程组（防止多进程 DataLoader 或子进程残留占卡）。
- **干净退出释放租约，零误报重试**：清理完毕后，`train_wrap.py` 在 `work/attempts/<attempt_id>/` 写明结构化早停回执并以退出码 `0` 结束。Grove 立即回收并释放该任务占用的 GPU 租约供就绪备选实验补位，同时 `flow.py` 读取早停回执将其归档为“研究主动早停”，不会误当作训练崩溃重跑，也不会把半截产物误送正式晋级。

### 6.4 零基座改动边界（`src/grove/**` 不动）

**定案结论：`src/grove/**` 零修改。** 宿主静态准备与运行内 Phase-0 自适应引导的切分、`commit.changed_files` 动态 `locked_paths` 审计、`adapt_watch_argv` 隐藏测试集拦截、双区 `work/` 内存、唯一任务无关包装器 `train_wrap.py`、单例合并 `review_tick` 以及通过 `deployment_candidates` 直接衔接内置 [`latency_opt`](../../methods/latency_opt/method.yml)，使 Quest 在 `methods/quest/` 内 100% 闭环落地。

| 未来跨方法演进观察点（非 Quest 前置依赖） | 何时才值得下沉到 `src/grove/` |
|---|---|
| 运行时原生定时唤醒事件 | 未来多个方法均需要周期性低频唤醒状态机，希望省去单例轻量 `review_tick` 脚本记录时 |
| 运行时原生单脚本取消原语 | 未来多个方法均需跨工单优雅停止任意 `Task(kind="script")` 进程组时，可将 `train_wrap.py` 模式提炼为通用原语 |
| 宿主混合负载告警时延 | 业务 Agent 全忙期间若宿主轮询间隔影响故障感知，优先调优宿主驱动有界等待与通知聚合 |

## 7. 验收清单

### 7.1 已核对的基座范围

2027-01-01 在 Windows、本地 Grove `bdc1f6d` 源码上复跑现有 pytest 用例，**49 项通过**。范围包括 [作业存活](../../tests/test_job_liveness.py)、[资源和预算](../../tests/test_resources_budget.py)、[并发安全](../../tests/test_concurrency_safety.py) 三个文件，以及 [核心引擎](../../tests/test_core_engine.py) 的 `TestRuntimeEngineLifecycle` 与 `TestSQLiteStore.test_single_copy_state_overwrite_and_sparse_200_checkpointing`、[等待与进度](../../tests/test_semantic_progress_and_waiter.py) 的 `test_grove_status_and_non_terminal_wait_expose_semantic_active_summary_with_live_progress`。使用工作区内独立临时目录，验证基座原生能力完备。

**补充机制验证。** 使用本地 `RuntimeEngine`、独立临时项目和实际 CPU 脚本进程（业务并发设为 1）实测：唯一业务名额被占满期间，后台脚本完成与报错均准确记账，待派复查工单不丢不重；名额空出后合并派发单张复查，写入单次尝试专属 `stop.request` 后目标进程干净退出并释放资源，旧尝试停止文件不影响新尝试，其余在途作业正常完结。

### 7.2 `methods/quest/` 实现后必须证明的行为

| 场景 | 可观察的通过条件 |
|---|---|
| **零基座改动与 Phase-0 非破坏式双起点** | `git diff src/grove/` 为空；Phase-0 `scout` 建立参考起点与空白起点时未对原仓已有文件执行 `git rm`；后续多父代合并（`ref_task_ids`）与 `grove apply` 检出优胜快照均不破坏原仓文件结构 |
| **仓外干净沙箱证明空白起点独立性** | `verifier` 仅将空白起点入口与最小读取器拷贝到仓外独立临时目录，在干净 `PYTHONPATH` 子进程中用简单预测器 + 负对照跑通读入、预测与计分，零原模型包耦合 |
| **动态 `locked_paths` 与 `hidden_test_paths` 守卫** | 候选若修改 Phase-0 锁定的评测或数据契约文件，`flow.py` 通过 `commit.changed_files` 确定性拦截并拒绝入榜；Agent 通过 `grove_watch` 访问 `hidden_test_paths` 被 `adapt_watch_argv` 拒绝 |
| **仅含 Train + Test 且预训练 `M000` 覆盖内部 Valid** | `scout` 从 Train 划出固定内部 Valid 后，识别重叠并在同一划分上建立干净的同划分 `M000` 开发基线供搜索期公平比较，同时保留原始 `M000` 用于最终正式 Test 确认；无僵化硬编码门控脚本 |
| **识别共同前提并开辟跨范式独立路线** | 原项目与早期方案均依赖同一中间步骤（如固定插值图）时，首批及后续规划实际派出白盒、灰盒或全新结构 Explorer 实测绕开该前提的解法，仅列待办不算完成 |
| **Explorer 中途转向记账（`question_outcome`）与防撞车广播** | Explorer 转向时即时写入 `work/live/<cand_id>.md`，并发同伴不重复转向同一旁支；交单标为 `pivoted_before_test` 或 `infra_blocked` 时，原分配问题自动退回未决问题池而非标为“已试过” |
| **双区 `work/` 并发零冲突与可重建性** | 多名并发 Agent 全程只写各自的 `work/live/<cand_id>.md` 与任务交付件，不直接改动 `flow.py` 独占生成的五份只读视图；500 张工单回放无覆盖丢失，删除只读派生视图后可完整一致重建 |
| **单一名额下的异步长训、单例 `review_tick` 与 Explorer 直接复查** | 后台多场训练在跑时全局至多存在一个 `review_tick` 脚本；需要判断时直接派发 Explorer `review_train` 短工单（`continue` / `early_stop` / `diagnose`），无需卡在 Researcher 审批 |
| **`train_wrap.py` 协同早停、进程组清理与零误报释放 GPU** | `early_stop` 写入 `work/attempts/<attempt_id>/stop.request` 后，`train_wrap.py` 完成宽限期协同与整个子进程组清理，写早停回执并以退出码 `0` 退出，立即释放 GPU 租约且不触发故障重试；旧停止请求不影响新 `attempt_id` |
| **GPU 满载时的 CPU 实验派发与条件备选无缝补位** | 全部 GPU 被长训占满而有空闲 Agent 名额时，Researcher 优先派出白盒推导、残差探测或灰盒组件等 CPU 友好实验；GPU 释放瞬间，条件仍成立的 1–2 项就绪备选自动补位 |
| **外部权重免疫工作树裁剪与 SHA256 全链路溯源** | `.grove/wt/` 任务工作树被裁剪后，`work/attempts/<attempt_id>/` 中的权重依然完好；`work/artifacts_manifest.json` 准确记录每个权重的 SHA256、字节大小与重放命令 |
| **纯质量探索、被动 Pareto 看板与直连 `latency_opt`** | 慢速或未测时延的高分方案照常夺冠并深化；面板完整呈现 KPI、范式双边 `lineage`（实线 `parent` + 虚线 `insp`）、收敛曲线、被动 `Primary × Complexity` / `Primary × Latency` 前沿与三张台账表；`deployment_candidates` 与 `Finish(task_id=...)` 指向优胜 `code_task` 快照，检出后可直接运行 `latency_opt` |
| **软预算预留与防测试污染收尾** | 临近预算上限前自动停止新发散探索，留足资源完成 Valid 冻结版本独立复测与 `Reporter` 归档；正式 Test 全程不进入研究记忆与选型反馈 |

**建议验证顺序。** 先验证零基座改动下的 Phase-0 非破坏式接入、仓外干净 `PYTHONPATH` 空白起点核验与同划分 `M000` 开发基线；再验证跨范式开题、`question_outcome` 转向退池、双区 `work/` 并发无冲突合并、`train_wrap.py` + 单例 `review_tick` + Explorer `review_train` 早停让卡与 GPU 满载转 CPU 派工；最后验证权重 SHA256 跨工作树裁剪重放、学术多范式看板发布，以及从 `Finish(task_id=...)` / `deployment_candidates` 快照无损 `grove apply` 衔接 `latency_opt`。
