# Grove 基座规范 v3.1

2026-12-11 ｜ 第三版（定稿修订） ｜ 状态：**拟议定稿，待进入实现** ｜ 配套文档：[methods.md](methods.md)（两个代表性方法的完整定义）、[docs/web/](../web/README.md)（页面规范、绘图风格与面板接口）、[2026-12-10-references.md](../research/2026-12-10-references.md)（外部材料与实测依据）

标〔需求〕的是发起人原话或已确认裁定，标〔拟议〕的是设计，标〔实测〕的有探针或宿主验证依据。

---

## 〇、第一性原理与核心边界

| # | 原则与裁定 |
|---|---|
| 1 | **100% 主会话原生驱动与跨宿主通用**：严禁后台黑盒调用 `claude -p`；全程通过主会话 Skill 原生调度子代理。核心调度零 Hook 强绑定，原生适配 Claude Code、CAC（`.cac`）、Codex CLI、OpenCode。 |
| 2 | **第一性原理原子化**：Grove 只定义**规范**与**操作系统/调度级原子底座**（状态事务、工单队列、进程组监管、字节流阻塞监听、资源令牌租借、Git 快照工作树、读写边界守卫、通用历史看板）。任何特定算法或领域概念（如种群、父代、谱系、Fitness、Notes、Epoch、Loss、Zero-Cost、低保真早停）严禁进入 `grove.runtime` 与 `grove.host`。 |
| 3 | **方法完全自治**：每个方法（`methods/<name>/`）是自包含目录，拥有自己的状态机 `flow.py`、声明 `method.yml`、角色 `agents/*.md` 与辅助脚本。更换或组合算法只需新增一个 `methods/<name>/` 目录，基座一行代码不动。 |
| 4 | **全程零人工介入闭环**：一旦启动，子代理通过 `grove_done` 自交单触发毫秒级状态推进与后台脚本拉起；长耗时等待下沉至 `grove-waiter` 看守子代理或子代理级 `grove_watch` 长轮询阻塞原语，具备四重防断链与崩溃自动续接机制。 |
| 5 | **真实工程无侵入与全链路可回溯**：不改原仓库目录结构、不强迫固定 `eval.py` 契约、不污染原仓库分支/暂存区/`.gitignore`；每一次尝试永久保存 Git 提交与 `git diff` 谱系（DAG）、工单派发链、日志输出与四维耗时/算力记账，Web 界面 100% 可回溯。 |

---

## 一、一句话模型

**（当前状态 `ctx.state`，刚发生的原子事件 `event`）→（新状态 `ctx.state'`，要派的新任务列表 `list[Task]` 或终态信号）**

| 角色 | 管什么（职责边界） | 绝不管什么 |
|---|---|---|
| **方法状态机**（`methods/<name>/flow.py`） | 收到事件后更新 `ctx.state`，决定下一步产出哪些 `agent` 或 `script` 任务、每张工单写什么 | 并发怎么卡、令牌怎么锁、进程怎么保活、不同宿主怎么接入 |
| **Grove 基座**（后台 MCP + 作业监管） | 状态事务落盘、工单认领与交付校验、脱离宿主的脚本进程监管、流式阻塞监听、资源令牌池、Git Worktree 快照与防作弊守卫、历史落库与 Web 服务 | 任何算法逻辑、评分含义、训练策略（低保真/Zero-Cost 等） |
| **主会话**（前台 `/grove` Skill） | 无脑循环调 `grove_next(run_id)`：拿到 `dispatch` 就后台派子代理，拿到 `waiter` 就后台派 `grove-waiter`，拿到 `headline` 就打印单行进度，结束时输出摘要引用 | 不记任务号与派发号、不拼交单结果、不读业务代码、不做算法判断 |
| **子代理与脚本**（工人） | 子代理读 `order.md`、干活、按需调 `grove_watch` 盯子进程、写交付文件、退出前调 `grove_done` 打卡；脚本进程跑完写日志与退出文件 | 自身工单之外的全局调度算法 |

`flow.py` 不是常驻进程，也不是 LLM Agent。基座在每次原子事件交付事务中同步调用它一次，状态由 SQLite 持久化保管，因此宿主客户端随时关闭、重启后均可无缝 `resume`。

---

## 二、仓库与模块布局

```text
grove/
├── pyproject.toml              # 包名 grove，CLI 入口 grove；核心第三方依赖仅 mcp 与 PyYAML；Python >= 3.11
├── README.md
├── docs/
│   ├── spec/
│   │   ├── grove-v3.md         # 基座核心规范（本文）
│   │   └── methods.md          # 方法编写规范与两个代表性方法（prof_opt、evotrias）
│   ├── web/                    # Web 界面细则：pages.md、chart-style.md、panel-contract.md 与原型参考
│   ├── research/               # 外部参考与宿主实测记录
│   ├── architecture/           # ADR 与架构边界记录
│   └── status/
├── src/grove/                  # 基座源码（零算法耦合）
├── methods/                    # 每个方法一个自包含目录
│   ├── prof_opt/               # 顺序/有向图闭环示例
│   └── evotrias/               # 滚动异步搜索示例
├── examples/                   # 可直接运行的最小示例项目
└── tests/                      # 单元、集成、崩溃恢复与架构边界守卫测试（禁止 runtime/host 出现领域词）
```

基座内部模块划分：

```text
src/grove/
├── __main__.py                 # python -m grove → cli.main
├── api.py                      # 方法作者唯一可 import 的接口：Method, Task, Finish, Attention 及 5 种事件
├── spec.py                     # 规范版本号（"3.1"）、任务/事件/状态枚举常量
├── cli.py                      # CLI 入口（install/start/next/done/wait/watch/note/status/control/serve/apply/doctor）
├── mcp.py                      # 8 个原子 MCP 工具薄封装（与 CLI 共享同一 runtime 内核）
├── doctor.py                   # 环境自检：解释器、宿主落点、MCP、权限、残留作业与孤儿工作树
├── runtime/
│   ├── store.py                # SQLite 原子存储（runs/events/tasks/dispatches/jobs/leases 6 张表）
│   ├── loader.py               # 发现 methods/<name>、校验 method.yml 与用户输入、按包加载 flow.py
│   ├── run.py                  # 核心推进事务：对账(reconcile) → 交付(deliver) → 执行(launch)
│   ├── schedule.py             # 工单认领、派发号递增、grove_done 即时验货、waiter 单例租约、异常退出秒级回收
│   ├── orders.py               # 生成 tasks/<id>/order.md 与极简派发提示
│   ├── jobs.py                 # 跨平台脱离宿主进程监管统一接口（POSIX setsid/killpg + Windows Job/TaskTree）
│   ├── jobs_posix.py           # Linux/macOS 后端：setsid 进程组、/proc/<pid>/stat 启动时间判活、整树清理
│   ├── jobs_windows.py         # Windows 后端：CREATE_NEW_PROCESS_GROUP + 启动时间判活 + 任务树清理
│   ├── jobrun.py               # 独立作业包装器：写心跳、流式截获输出、正则/静默监控触发、收割 JSON、原子写 .exit.json
│   ├── watch.py                # 服务端字节游标长轮询阻塞引擎（供 grove_watch 与 grove_wait 共用）
│   ├── resources.py            # 通用资源令牌池（静态令牌集 + 动态空闲端口探测，多令牌原子租借与死锁预防）
│   ├── budget.py               # 基座级护栏预算（墙钟、活跃时长、任务数）与四维学术计量统计
│   ├── notes.py                # 人工插入 Note 事件队列
│   ├── workspace.py            # Git Worktree 无侵入快照（临时索引、私有 refs/grove/*、只读挂载、路径隔离）
│   └── guard.py                # 双层物理防作弊守卫（PreToolUse 读写/命令拦截 + 评测前 Git 保护路径校验还原）
├── host/
│   ├── base.py                 # 宿主适配器抽象：目录落点、Agent Frontmatter 编译、权限白名单、后台派发参数名
│   ├── claude.py               # Claude Code（.claude/）
│   ├── cac.py                  # CAC（.cac/，与 Claude 同构但无内置 Monitor，强依赖 grove_watch 原语）
│   ├── codex.py                # Codex CLI（.codex/）
│   ├── opencode.py             # OpenCode（.opencode/）
│   └── templates/              # 主会话 SKILL.md、内置 grove-waiter.md、hook 垫片与配置片段
├── plot/
│   ├── charts.py               # 13 种封闭图型的 Python 原生 SVG 渲染器（网页与导出共用，零外部图表库）
│   └── export.py               # 静态自包含 run-page.html、summary.md、summary.json 导出
└── web/
    ├── server.py               # 脱离 MCP 会话独立存活的只读本地 Web 服务
    └── static/                 # 简洁三栏 + 五标签页面外壳与 SIL OFL 内嵌字体（详见 docs/web/）
```

**架构红线**：`src/grove/runtime/`、`src/grove/host/`、`src/grove/web/` 不得 import 任何 `methods/*`，也不得出现特定方法或特定学科硬编码词汇；由 `tests/test_architecture_boundaries.py` 静态 AST 扫描强制守卫。

---

## 三、方法与基座契约规范（Spec 3.1）

### 3.1 方法包结构（`methods/<name>/`）

```text
methods/<name>/
├── method.yml            # 必填：方法声明（名称、规范版本、入口类、输入 Schema、环境变量模板）
├── flow.py               # 必填：纯状态机（class Xxx(Method)）
├── *.py                  # 可选：该方法自用的算法模块（选父、搜索树、路由表、解析器等）
├── scripts/              # 可选：该方法配套的辅助命令行脚本
├── agents/
│   ├── <role>.md         # 该方法的工单执行角色（正文零模板，Frontmatter 宿主中立）
│   └── <helper>.md       # 可选：角色内部自行派发的子代理
└── references/           # 可选：供角色只读查阅的参考规范文档
```

`method.yml` 字段定义：

| 字段 | 必填 | 含义 |
|---|---|---|
| `name` | 是 | 方法唯一标识，必须与目录名一致（`[a-z0-9_]+`） |
| `spec` | 是 | 遵循的基座规范版本（当前 `"3.1"`，兼容 `"3.0"`；主版本号不一致拒绝启动） |
| `description` | 是 | 一句话说明，`/grove` 列出可用方法及 Web 界面展示用 |
| `entry` | 是 | `<模块文件>:<类名>`，如 `flow.py:Evotrias` |
| `notes` | 否 | `accept`（默认）或 `reject`：运行中是否接收用户通过 `grove_note` 插入指令 |
| `agents` | 否 | 角色文件匹配模式，默认 `agents/*.md` |
| `inputs` | 否 | 方法自定义输入参数 Schema（基座负责启动前校验与交互补齐，不解释业务含义） |
| `env` | 否 | 注入该方法所有任务的环境变量模板，支持 `{{ inputs.x }}`、`{{ run.dir }}`、`{{ work.dir }}`、`{{ project.dir }}`、`{{ method.dir }}`、`{{ task.workdir }}` |

**包隔离规则**：每个方法目录作为独立 Python 包加载，允许内部相对导入（`from . import selection`）；只允许外部导入 Python 标准库与 `grove.api`。要魔改某个方法，直接复制整个目录改名，不做跨方法继承。

### 3.2 状态机运行协议（`grove.api`）

```python
from grove.api import Method, Task, Finish, Attention
from grove.api import Started, TaskDone, TaskFailed, Note, Resumed

class MyMethod(Method):
    def on_event(self, ctx, event) -> list[Task | Finish | Attention]:
        ...  # 读 ctx，修改 ctx.state，可选推面板/进度行，返回新任务或终态信号

    def on_finish(self, ctx, reason: str) -> None:  # 可选：任何途径结束前最后一次刷新面板/摘要
        ...
```

`ctx` 提供的原子能力：

| 属性 / 方法 | 语义 |
|---|---|
| `ctx.state` | 方法私有的可 JSON 序列化字典。随交付事务原子落盘到 `runs.state_json`，断电/重启原样恢复 |
| `ctx.inputs` | 经 `method.yml` 校验并补齐默认值后的输入字典（只读） |
| `ctx.env` | 解析后的基础环境变量字典（只读） |
| `ctx.paths` | `run_dir`、`work_dir`（运行共享工作区）、`method_dir`、`project_dir` |
| `ctx.tasks` | 一致性只读查询：`get(task_id)`、`list(status=..., name=...)`（精确反映截至当前交付事件的状态） |
| `ctx.commits` | 查询工作树 Git 快照：`get(task_id)` 返回 `{base_commit, head_commit, diff_stat, patch_path}` |
| `ctx.rng` | 确定性 `random.Random` 实例，种子由 `(run_seed, event_seq)` 唯一决定，保证异常重放绝对幂等 |
| `ctx.publish(panels)` | 全量推送当前时刻的 Web 面板列表写入 `views.json`（详见 [panel-contract.md](../web/panel-contract.md)）：逐张校验，不合格面板丢弃并记录日志，**绝不中断研究运行** |
| `ctx.headline(text, notify=False)` | 更新单行状态摘要；`notify=True` 时随下一次 `grove_next` 吐给主会话终端单行打印（对齐 FAST-Evolve 节流心跳纪律，主会话零上下文膨胀） |
| `ctx.log(text)` | 写入结构化运行日志，随当前事件事务一并提交 |

五种原子事件：

| 事件 | 字段 | 触发时机与携带数据 |
|---|---|---|
| `Started` | — | 运行创建后的第一个事件 |
| `TaskDone` | `task`, `summary`, `output_json`, `exit_code`, `duration`, `log_path`, `commit` | `agent` 任务调 `grove_done(status="ok")` 通过交付检查，或 `script` 任务退出码为 0。支持 `event.json("<文件名>")` 读取任务目录下的 JSON 交付物；若启用了 `workdir`，`event.commit` 携带 `{base_commit, head_commit, patch_path, changed_files}` |
| `TaskFailed` | `task`, `error`, `output_json`, `exit_code`, `log_path`, `commit` | 任务失败。`error.reason` 枚举：`agent_failed`（子代理自报失败）、`agent_aborted`（子代理未交单异常退出且超重试）、`deliverable_missing`、`exit`（脚本非零退出）、`timeout`、`idle_timeout`（日志静默卡死）、`matched_abort`（命中流式中止正则，附 `error.matched_line`）、`killed`、`lost`、`guard_violation`（篡改受保护文件） |
| `Note` | `text` | 用户在运行中通过 `grove_note` 插入的自然语言指令 |
| `Resumed` | `after` | 客户端重连续行，或停滞退避到期唤醒（`after` 为距上一事件的秒数） |

**对 `flow.py` 的三条铁律**：
1. **纯状态无外部副作用**：只通过修改 `ctx.state`、调用 `ctx.publish / headline / log` 和返回值产生效果；严禁在 `flow.py` 内直接写业务文件、起子进程或发网络请求。
2. **非阻塞毫秒级返回**：任何耗时计算、评测或解析一律产出 `Task(kind="script", ...)` 交给基座后台执行。
3. **显式终态**：只有返回 `[Finish(reason, summary=...)]` 才算方法主动结束；只有返回 `[Attention(message)]` 才算主动挂起等人；返回 `[]` 仅表示当前事件下暂不新增任务。

### 3.3 两种原子任务（`Task`）

```python
# 1. Agent 任务：由主会话原生派发子代理执行
Task(
    kind="agent",
    name="implement",
    role="executor",
    brief="基于父代快照修改模型结构……",
    deliverables=["change.json"],
    workdir={"from": "task:t-0017", "parents": ["t-0017", "t-0012"]},
    meta={"cand": "c0007"},
    tag="planned",
)

# 2. Script 任务：由基座脱离宿主直接拉起后台进程监管
Task(
    kind="script",
    name="train",
    argv=["python", "train.py", "--epochs", "50"],
    cwd="task:t-0021",
    resources={"gpu": 2, "port": 1},
    timeout="12h",
    watch={
        "abort_regex": [r"CUDA out of memory", r"loss[\s:=]+nan", r"NCCL error"],
        "idle_timeout": "20m",
        "output_regex": r"val_acc[\s:=]+(?P<val_acc>[0-9.]+)",
    },
    meta={"cand": "c0007"},
)
```

关键原子字段说明：
- **`workdir`（`agent` 与 `script` 均可用）**：申请独立 Git Worktree（见 4.8）。`from` 可取 `"HEAD"`（默认，指运行启动时的根快照 `refs/grove/<run_id>/root`）、任意 Git ref 或 `"task:<task_id>"`。可选 `parents: list[str]` 记录多父代/参考任务号（如交叉变异的 inspiration），基座原样存入 `tasks.ref_task_ids` 供 Git 谱系 DAG 回溯渲染。
- **`cwd`（`script` 专用）**：未申请独立 `workdir` 时，可写 `"task:<task_id>"` 复用指定任务的工作树目录，或留空默认在项目目录/只读快照运行。
- **`watch`（`script` 专用，纯流式监控原语）**：
  - `abort_regex`：stdout/stderr 任意行命中任一正则时，`jobrun.py` 毫秒级终止整棵进程组、释放资源令牌并记 `TaskFailed(reason="matched_abort", matched_line=...)`。
  - `idle_timeout`：连续指定时长无任何新字节输出（应对分布式死锁/挂起），自动终止进程组并记 `TaskFailed(reason="idle_timeout")`。
  - `output_regex`（可选，无侵入工程适配原语）：面向不写 `$OUTPUT_JSON`、也不打 JSON 的原生工程训练脚本（如普通 `train.py`），`jobrun.py` 按命名捕获组提取最后一次匹配的键值并合并入 `output_json`（数值字符串自动尝试转 `float/int`），无需改造原仓库一行代码。
- **脚本输出收割优先级**：`$GROVE_OUTPUT_JSON` 文件 > `watch.output_regex` 命名捕获组 > stdout 最后一个合法 JSON 对象 > `{}`。
- **注入环境变量**：`GROVE_RUN_ID`、`GROVE_TASK_ID`、`GROVE_DISPATCH`、`GROVE_TASK_DIR`、`GROVE_RUN_DIR`、`GROVE_WORK_DIR`、`GROVE_METHOD_DIR`、`GROVE_PROJECT_DIR`、`GROVE_WORK_TREE`（如有工作树）、`GROVE_OUTPUT_JSON`，叠加资源令牌渲染出的变量、`method.yml` 的 `env`、`grove.yml` 的 `workspace.env` 与任务级 `env`。
- **交付文件命名守卫**：`deliverables` 文件名不得以 `report`、`summary`、`findings`、`analysis`（不区分大小写）开头（规避 Claude Code / CAC 子代理内置 `Write` 工具文件名拦截限制）。

### 3.4 工单（`order.md`）与 `grove_done` 自交单契约

主会话派发子代理时，提示词固定只有极简两行（`description` 固定填 `<task_id>`）：
```text
grove-work-order: .grove/runs/r-20261211-090000/tasks/t-0021/order.md
Read the work order file above first, execute it, and call grove_done before ending your response.
```

`order.md` 由基座统一生成，头部包含机器可读元数据与清晰边界：
```markdown
# 工单 t-0021
run_id: r-20261211-090000 | task_id: t-0021 | dispatch: 1 | task_name: implement | role: executor
可写目录：代码工作树 .grove/wt/r-20261211-090000/t-0021/ 、本任务目录 .grove/runs/r-20261211-090000/tasks/t-0021/ 、共享区 .grove/runs/r-20261211-090000/work/
受保护只读：宿主项目根目录、挂载数据集目录、受保护裁判路径

## 运行输入与环境
goal: ...
artifact: guess.py

## 要做的事
<flow.py 产出的 brief>

## 必须交付的文件（相对本任务目录，或工作树变更）
- guess.py（必须存在且非空）

## 完工打卡（强制要求）
全部写完并核对无误后，在结束回复前必须调用一次 `grove_done` 工具：
`grove_done(run_id="r-20261211-090000", task_id="t-0021", dispatch=1, status="ok", summary="一句话总结改动")`
若遇不可恢复阻塞无法完成交付，调用 `grove_done(..., status="failed", summary="失败原因")`。
注意：若 `grove_done` 返回缺交付文件或存在未结束受管子进程的报错，必须当场补齐后再重新调用 `grove_done`！
```

### 3.5 项目级配置（`grove.yml`）

位于用户项目根目录（自动写入 `.git/info/exclude`，绝不污染原仓库 `git status` 或 `.gitignore`）：

```yaml
method: evotrias                         # 方法名（methods/<name>）或本地自定义方法目录路径

run:                                     # 基座运行配置段（全段可省，均有安全默认值）
  max_parallel: 4                        # 同时在飞的业务 agent 任务上限（默认 1；grove-waiter 不占此名额）
  resources:                             # 通用原子资源令牌池（名称与环境变量完全由用户定义，基座不硬编码设备名）
    gpu:
      tokens: ["0", "1", "2", "3"]
      env:
        CUDA_VISIBLE_DEVICES: "{tokens}" # 多令牌自动逗号拼接，如 "0,2"；另有 {token}（首令牌）与 {count}（数量）
    port:
      port_range: [29500, 29699]         # 动态探测本机真实空闲 TCP 端口后原子租借，防并发训练端口冲突
      env:
        MASTER_PORT: "{token}"
        GROVE_PORT: "{token}"
  workspace:                             # 无侵入工程与防作弊隔离配置（可选）
    mounts: ["data", "checkpoints"]      # 原仓库未进 Git 的大目录：只读链接进每个 worktree，物理防误删
    env:                                 # 工作树任务自动注入的路径模板（例如解决本地包优先导入）
      PYTHONPATH: "{{ task.workdir }}/src:{{ task.workdir }}"
    python_editable_redirect: true       # 可选：注入轻量 sitecustomize 垫片，将指向原仓库的 PEP 660 可编辑包重定向至当前 worktree
    protected_paths: ["evaluator.py", "tests/"]  # 禁止子代理修改；评测脚本启动前强制从基准快照校验还原
    hidden_paths: ["evaluator.py"]       # 禁止子代理读取或通过 Bash 查看（防读裁判源码作弊）
  budget:
    walltime: 72h                        # 可选：总日历跨度上限
    active_time: 48h                     # 可选：实际活跃运行上限（自动扣除关机离线空窗）
    tasks: 10000                         # 可选：总任务数上限

inputs:                                  # 方法专属输入段，按 methods/<name>/method.yml 严格校验
  goal: ...
```

---

## 四、原子工具集与零人工介入长轮询规范（重点）

### 4.1 MCP 工具全集（8 个纯调度/系统原语）

CLI 子命令（`grove <cmd>`）与以下 8 个 MCP 工具一一镜像，任何不支持子代理继承 MCP 的宿主均可无缝退回 `.grove/bin/grove <cmd>` CLI 调用：

| 工具 | 调用方 | 参数 | 原子职责与返回 |
|---|---|---|---|
| `grove_start(run_id?)` | 主会话 | 空为新建运行；传 `run_id` 为断点恢复（`resume`） | 校验配置、安装当前方法 Agent、初始化/对账恢复运行、确保独立 Web 服务在线，返回 `{run_id, status, dashboard_url, headline}` |
| `grove_next(run_id?, exited=[])` | 主会话 | `run_id`（单活跃运行时可省）；`exited` 为刚收到宿主结束通知的子代理 `task_id` 列表 | 先执行推进（对账→交付→起后台脚本）并秒级回收 `exited` 中漏调 `grove_done` 的异常任务；返回 `{dispatch: [{task_id, role, order_path}], spawn_waiter: bool, headline?, status, finished?}` |
| `grove_done(run_id, task_id, dispatch, status="ok", summary="")` | 业务子代理 | `order.md` 首行三元组 + `"ok"\|"failed"` + 简短摘要 | **当场验货 + 秒级推进**：检查交付文件非空、检查该任务名下无悬空受管进程、若有工作树立刻生成 Git 提交快照与 `patch.diff`；校验不过**直接返回错误让子代理当场补救**；校验通过立刻在服务端推进状态机并拉起后续 `script` 作业 |
| `grove_wait(run_id, seconds=900)` | `grove-waiter` 看守子代理 | 单次最长阻塞 1200s（安全低于宿主工具超时与 stdio 空闲上限） | 服务端零 Token 阻塞监听该运行的后台脚本完成/异常或退避定时器到期；有状态变化毫秒级返回 `{changed: true, terminal: true}`；窗口到期仍无事件返回 `{changed: false, terminal: false, must_continue: true, instruction: "..."}` |
| `grove_watch(run_id, task_id, job_id?, argv?, cwd?, env?, resources?, from_offset=0, until_regex?, fail_regex?, idle_timeout?, timeout=600, kill=False)` | 业务子代理（替代 CAC 缺失的 `Monitor`） | 首次传 `argv` 拉起脱离宿主的受管进程并开始监听；续调传 `job_id` 与 `from_offset`；中止传 `kill=True` | **CAC/跨宿主通用进程流监控原语**（详见 4.2）：服务端按字节游标阻塞监听实时日志与进程状态，命中 `until_regex` / `fail_regex` / `idle_timeout` / 进程退出时毫秒级返回 `{job_id, event, terminal, matched_line?, exit_code?, next_offset, log_tail, must_continue, instruction?}` |
| `grove_note(run_id, text)` | 主会话 | 用户自然语言插话 | 写入 `Note` 事件并推进一次状态机 |
| `grove_status(run_id?)` | 主会话 | 可选 `run_id` | 返回运行状态、四维计量（墙钟/活跃时长/Agent 时长/各资源卡时）、在飞任务概况与 Web 地址 |
| `grove_control(run_id, action="stop", jobs="wait")` | 主会话 | `jobs`: `"wait"\|"kill"` | 用户显式终止运行（终态不可再 `resume`） |

### 4.2 `grove_watch` 与 `grove_wait` 零人工介入防断链规范（经实测探针验证）

〔协议事实与探针验证〕标准 MCP（stdio JSON-RPC）严格遵循 `Request → Response` 模型：**一旦工具返回且子代理输出最终回复结束回合，MCP 服务端无法主动推送消息唤醒已结束的子代理**。
因此，监控超长任务采用 **“服务端长轮询阻塞（10~20 分钟/窗口，期间 0 Token）+ 未到终态强制跨窗口续调”** 机制，并通过 **四重防断链设计** 物理保证 **全程 0 人工介入**：

1. **工具 Schema 强契约声明（写入 MCP Tool Description 与 `agents/` 规范）**：
   - 明确规定：调用 `grove_watch`（或 `grove_wait`）后，只要返回结果中 `terminal == false`（例如 `event == "window_timeout"` 窗口续期，或 `event == "until_matched"` 阶段性检查后决定继续运行），子代理 **严禁结束当前对话回合**，必须立即携带返回的 `from_offset=next_offset` 发起下一次 `grove_watch` 调用（或调用 `kill=True` 主动终止该进程）。
2. **返回载荷内联自提示（In-Band Self-Prompting）**：
   - 当 `terminal == false` 时，工具返回 JSON 的最后一个字段固定注入强指令：
     `"must_continue": true, "instruction": "PROCESS STILL RUNNING. Do NOT end your response. Immediately call grove_watch(job_id=..., from_offset=<next_offset>) to continue monitoring, or pass kill=true to abort."`
   - LLM 在生成下一个动作前直接看到工具末尾的即时指令，遵从率远高于长系统提示词。
3. **`grove_done` 悬空进程物理闸门**：
   - 若子代理通过 `grove_watch(argv=...)` 拉起了受管作业，在该作业尚未退出且未被 `kill=True` 终止前就尝试调用 `grove_done`，基座拒绝结单并返回报错，强制子代理继续 `grove_watch` 等完或显式清理。
4. **子代理崩溃 / 回合数触顶自动接力（终极零人工兜底）**：
   - 由于 `grove_watch` 拉起的进程同样由脱离宿主的 `jobrun.py` 托管，且最新读取游标 `next_offset` 实时固化在 SQLite `jobs` 表中——即便某次超长训练（如 48 小时）导致看守子代理或 `grove-waiter` 触及宿主的单子代理最大对话轮数上限而强行退出，宿主会向主会话投递 `<task-notification>`，主会话无脑调用 `grove_next(run_id, exited=[...])`：
     - 若是 `grove-waiter` 退出且后台脚本仍在跑：`grove_next` 立即返回 `spawn_waiter: true`，主会话无缝补派一个新的 `grove-waiter` 接力看守；
     - 若是业务子代理未调 `grove_done` 退出且任务下有在途受管作业：基座自动重派该任务，并在重派 `order.md` 中附上仍在运行的 `job_id` 与 `last_offset`，新子代理直接 `grove_watch(job_id=..., from_offset=last_offset)` 无损续接（经字节级探针实测：**零丢行、零重读、训练进程不中断、全程零人工介入**）。

---

## 五、基座核心运行机制

### 5.1 主会话无脑循环与空闲插话

```text
终端初始化（每项目一次）：grove install
会话启动：/grove evotrias <一句话目标与参数>
  → Skill 从自然语言与 grove.yml 提取参数，缺项合并一次确认 → 写 grove.yml → grove_start()
  → 打印唯一启动横幅（含 Web 看板 URL）

主会话极简事件驱动循环：
  调用 grove_next(run_id, exited=[刚结束的子代理 task_id（如有）])
    ├─ 若返回 headline：原样单行打印（否则保持静默，绝不打大段废话）
    ├─ 若返回 finished：打印简短结项引用（summary.md 与 Web 归档页路径），结束循环
    ├─ 若返回 dispatch 非空：对每一项用宿主 Agent 工具并行派发（带 run_in_background: true，description="<task_id>"）
    └─ 若返回 spawn_waiter == true：用宿主 Agent 工具后台派发 grove-waiter（run_in_background: true，description="grove-waiter"）
  结束当前主会话回合（此时后台子代理/grove-waiter 异步运行，主会话处于空闲可交互态！）

唤醒触发源（任一发生即自然进入下一轮）：
  1. 任意后台业务子代理或 grove-waiter 结束 → 宿主自动投递 <task-notification> 唤醒主会话 → 调 grove_next(run_id, exited=[...])
  2. 用户随时直接输入插话（无需按 Esc 打断！） → 主会话调 grove_note(run_id, text) → 调 grove_next(run_id)
```

> [!IMPORTANT]
> **主会话防爆上下文保障**：主会话不保存任务映射表、不接收子代理长文总结、不轮询等待；`grove-waiter` 在 SQLite `runs.waiter_lease` 单例锁保护下全局最多在飞 1 个，既不占 `max_parallel` 业务并发槽，也不计入 `budget.tasks`。在不支持 `run_in_background` 的降级宿主上，`host` 适配器自动切换为“当前回合前台并行派发 `dispatch` + 主会话直接调 `grove_wait`”，后端协议零改动。

### 5.2 推进事务与万次迭代存储模型（`runtime/store.py` & `run.py`）

每次基座入口被触发（`grove_done`、`grove_next`、`grove_wait`、`grove_note`、`grove_start`）均按顺序执行三步：

1. **对账（Reconcile）**：扫描活跃 `jobs` 的 `.exit.json` 与 `.hb` 心跳文件，为已结束或失联的后台脚本生成唯一待交付事件写入 `events` 表（幂等，不提前翻转任务状态）。
2. **交付（Deliver）**：按 `event_seq` 顺序逐条取出未交付事件，每条事件开**单个 SQLite `BEGIN IMMEDIATE` 事务**：
   - 先将该事件归属的 `task` 翻至终态（确保 `ctx.tasks` 精确一致，解决多训练同时结束时的收尾竞态）；
   - 更新四维计时统计并检查基座预算；
   - 调用 `method.on_event(ctx, event)`；
   - 将返回的 `Task` 写入 `tasks` 表，将最新 `ctx.state` **覆盖写入 `runs.state_json`**（可选每 200 个事件写一条稀疏检查点，**严禁在每个事件行重复存储全量 `ctx.state`**，保证 10,000+ 次迭代、`30,000+` 事件下 `grove.db` 体积稳定在几十 MB 以内），若调用了 `ctx.publish` 则经逐张校验后原子覆盖 `views.json`，推进 `runs.event_cursor`，原子提交。
3. **执行（Launch）**：扫描 `status='ready'` 且 `kind='script'` 的任务，在单个 `BEGIN IMMEDIATE` 事务内**按资源名字典序一次性原子租借**所需的全部令牌（如同时租 2 张 `gpu` + 1 个动态空闲 `port`，拿不全则保持排队等待，绝不半租死锁），写入 `jobs(status='starting')`，派生脱离宿主的 `jobrun.py` 进程，确认首个心跳后翻为 `running`。

### 5.3 跨平台进程监管（POSIX 与 Windows 双一等公民）

- **独立包装器 `jobrun.py`**：启动第一件事写 `.hb` 心跳（记录 `pid`、操作系统进程启动时间戳 `create_time`、PGID）；逐行流式写 `jobs/<job_id>.log` 并执行 `watch` 正则/静默检查；进程退出后按优先级收割 `output_json`、释放切面，最后通过临时文件 `os.replace` **原子写入 `.exit.json`**。宿主客户端退出完全不影响后台训练继续运行。
- **POSIX 后端（Linux/macOS，主力多卡训练环境）**：`start_new_session=True`（`setsid` 独立进程组），判活核对 `/proc/<pid>/stat`（macOS 用 `ps -o lstart=`）启动时间防 PID 回绕复用；终止时向 `-pgid` 发送 `SIGTERM → 宽限期 → SIGKILL`，确保 `torchrun` / DDP 多卡子进程树 100% 干净回收无僵尸占卡。
- **Windows 后端**：`CREATE_NEW_PROCESS_GROUP` + 进程创建时间核对 + Job Object / `taskkill /T /F` 整树回收。

### 5.4 无侵入 Git Worktree 与永久谱系 DAG（`runtime/workspace.py`）

1. **原仓库零污染**：
   - `grove install` 自动把 `/.grove/`、`/grove.yml` 及宿主本地配置项追加到 **`.git/info/exclude`**（不触碰 `.gitignore`）。
   - 运行启动时，复制临时索引文件 `GIT_INDEX_FILE=<tmp>` 执行 `git add -A && git write-tree && git commit-tree` 生成根快照 `refs/grove/<run_id>/root`（含用户当前未提交的本地修改），全程**不触碰原仓库 `HEAD`、分支列表 `refs/heads/*` 与暂存区 `.git/index`**。
2. **隔离检出与大目录挂载**：
   - 任务带 `workdir` 时，`git worktree add --detach .grove/wt/<run_id>/<task_id> <base_sha>`；
   - 将 `grove.yml` 声明的 `mounts`（如 `data`、`checkpoints`）以软链（Windows 用 Junction）挂入工作树；
   - 若开启 `python_editable_redirect: true`，自动在工作树注入 `.grove_pyshim/sitecustomize.py` 并置于 `PYTHONPATH` 首位，将 `sys.path` 与 PEP 660 `_EditableFinder` 中指向 `<project_dir>` 的导入前缀透明重定向到当前 `<worktree_dir>`，彻底杜绝可编辑包静默导回原仓库代码的陷阱。
3. **完工快照与永久 Git DAG**：
   - 任务结束（`grove_done`）时，先卸载 `mounts` 链接（确保百 GB 数据集软链绝不被提交进 Git），再用临时 `GIT_INDEX_FILE`（`git read-tree <base_sha>` + `git add -A`）将代码快照提交至私有引用 **`refs/grove/<run_id>/<task_id>`**，同时导出统一的 `tasks/<task_id>/patch.diff` 并在 `tasks` 表持久化 `(parent_task_id, ref_task_ids, base_commit, head_commit, diff_stat)`。
   - **磁盘清理与永久回溯兼得**：没有在途任务引用的 `.grove/wt/<run_id>/<task_id>/` 磁盘目录在任务链推进后即时 `git worktree remove --force` 清理（万次迭代不爆硬盘）；但 Git 对象库中的 `refs/grove/<run_id>/*` 与 `patch.diff` **永久保留**（Git Delta 压缩下万次提交仅数 MB），支撑后代子代理跨谱系查阅、Web 检查器随时点开任意历史候选查看完整代码差异与全文，以及 `grove apply <run_id> <task_id>` 一键导出补丁或检出分支。

### 5.5 双层物理防作弊护栏（`runtime/guard.py`）

吸取 FAST-Evolve 仅拦 `Read/Write` 却漏拦 `Bash` 的教训，Grove 采用 **“工具层实时拦截 + 评测前 Git 物理还原”** 双保险：

1. **第一层：`PreToolUse` 边界守卫（支持 Hook 的宿主实时生效）**：
   - 子代理首次读取 `tasks/<task_id>/order.md` 时自动完成 `agent_id → task_id` 无竞态绑定；
   - **写隔离**：`Write / Edit` 仅允许落在当前任务的 `[task_dir, worktree_dir, shared_work_dir]`；任何对**宿主项目根目录**、`mounts` 挂载数据集目录、`protected_paths` 的写入一律 `DENY`；
   - **读与命令隔离**：任何对 `hidden_paths`（黑盒裁判源码/测试集答案）或其他运行目录的 `Read / Glob / Grep` 以及命令参数中包含 `hidden_paths` / 越界写宿主根目录的 `Bash` 调用一律 `DENY`。
2. **第二层：评测前 Git 校验与物理还原（100% 跨宿主生效，不依赖任何 Hook）**：
   - 即便在无 `PreToolUse` Hook 的宿主上，子代理通过 `Bash` 脚本强行篡改了工作树内的 `protected_paths`（如 `tests/`、`evaluator.py`）：基座在启动后续 `script` 评测任务前，强制比对工作树内 `protected_paths` 与 `base_commit` 的 Git Blob Hash；一旦发现被篡改，立即从 `base_commit` 物理强制覆写还原，并按配置直接判该任务 `TaskFailed(reason="guard_violation")` 或在纯净还原态下执行客观计分，同时校验宿主根目录 `git status` 未发生意外漂移。
   - **客观计分与语义汇报彻底分离**：所有评测/训练分数仅从基座托管的 `script` 进程产物收割，子代理 `grove_done` 只允许传文本 `summary`，物理上不存在子代理自报分数的接口。

### 5.6 四维学术对比计量（`runtime/budget.py`）

为支撑多方法（如 EvoTrias vs EoH vs RZ-NAS vs NADER vs `prof_opt`）公平横向消融实验，SQLite `runs` 表及导出的 `summary.json` 统一按相同原子口径记录四维开销：

| 指标字段 | 统计口径 | 学术对比意义 |
|---|---|---|
| `wall_seconds` | `finished_at - created_at` | 总日历跨度 |
| `active_seconds` | 至少有 1 个业务 `agent` 或 `script` 处于运行态的时间区间**并集**长度 | **真实有效运行耗时**（精准扣除周末关机离线等待空窗，且并行任务不重复叠加） |
| `agent_seconds` | `∑ duration`（所有业务子代理派发执行秒数总和） | LLM 思考与编码侧开销 |
| `resource_seconds` | `dict[pool_name, float]`：`∑ (leased_token_count × job_duration_s)`（例如 `{"gpu": 45000.0}` 即 12.5 GPU 卡时） | **纯硬件算力卡时开销**（跨单卡/多卡/异构芯片天然可比） |

---

## 六、跨宿主无感适配（`src/grove/host/`）

方法作者只写一份**零模板、宿主中立**的 `methods/<name>/agents/<role>.md`：
```markdown
---
name: executor
description: 按工单编写或调试候选代码并打卡交付
tools: [read, write, edit, bash, glob, grep]
---
正文写角色做法（严禁出现宿主专属工具名或 {{ 模板变量 }}）……
```

`grove install --host <claude|cac|codex|opencode>`（默认自动探测当前环境已装宿主）在安装方法角色时，**保持 Markdown 正文 100% 原样不动，仅由宿主适配器编译 YAML Frontmatter 并合并宿主权限配置**：

| 宿主 | 落点目录 | Frontmatter 与工具名编译 | 后台派发与免弹窗权限预配置 |
|---|---|---|---|
| **Claude Code** | `.claude/{skills,agents,settings.json}` + `.mcp.json` | `grove-<method>-<role>.md`；自动追加 `mcp__grove__grove_done`、`mcp__grove__grove_watch` | `run_in_background: true`；在 `.claude/settings.json` 自动合并 `enabledMcpjsonServers: ["grove"]` 与 `permissions.allow: ["mcp__grove__*", "Skill(grove)", "Agent(grove-*)"]`（防止后台子代理因无法弹窗授权被静默拒权） |
| **CAC** | `.cac/{skills,agents,settings.json}` + `.mcp.json` | 与 Claude Code 同构；因 CAC 无内置 `Monitor` 工具，子代理监控子进程统一走自动注入的 `mcp__grove__grove_watch` | `run_in_background: true`；同样合并 `.cac/settings.json` 免弹窗白名单与 `SessionStart / Stop / PreToolUse` Hooks |
| **OpenCode** | `.opencode/{skills,agents,plugins}` + `opencode.json` | 编译 `mode: subagent`、小写工具映射表及 `grove_grove_done`、`grove_grove_watch` | `background: true`（注入 `OPENCODE_EXPERIMENTAL_BACKGROUND_SUBAGENTS=true`） |
| **Codex CLI** | `.codex/` + `config.toml` + `.grove/bin/grove` | 编译 Codex 子代理配置与 MCP `grove` 服务；同时就绪 CLI 垫片兜底 | 支持原生 MCP 调用及 `.grove/bin/grove done / watch` 命令行等价调用 |

安装铁律：**只合并、不覆盖**，修改任何已有配置文件前自动备份 `.bak`，所有写入路径同步登记 `.grove/install.json` 与 `.git/info/exclude`。

---

## 七、Web 界面、绘图风格与历史可回溯（细则见 `docs/web/`）

Web 界面的完整规范以 **[docs/web/](../web/README.md)**（[pages.md](../web/pages.md)、[chart-style.md](../web/chart-style.md)、[panel-contract.md](../web/panel-contract.md)）为准，核心原则高度克制、重点突出：

1. **简洁骨架与两层严禁混排**：
   - **主页**：一张干净的表（每行一个项目的一次运行：状态、进展、当前最佳、更新时间），运行中排最前。
   - **运行页（三栏骨架 + 五个固定标签）**：左侧项目/运行导航栏；中间 `总览 ｜ 流程 ｜ 图表 ｜ 表格 ｜ 记录` 五个标签（`1280×800` 下总览核心信息落在前两屏，绝不堆砌事件流或甘特图）；右侧检查器默认收起，点击流程节点或表格行才滑出，点开代码差异时铺满中栏（支持统一/并排视图与打开完整文件）。
   - **公共层与方法层分明**：方法只通过 `ctx.publish(panels)` 全量推送纯 JSON 数据，靠 `stats` 的 `pin: true` 把核心指标钉到总览与主页，靠 `steps` / `lineage` 的 `ref` 关联到右侧通用任务检查器。
2. **只画现状 + 全历史记录点击即查**：
   - **不搞回放条/时间滑块/游标**，画布与图表始终清晰呈现当前最新状态；
   - **每一条历史完整可追溯**：左侧栏保留本项目历次历史运行；在任意运行中点击任意流程步、谱系候选或表格任务，右侧检查器完整呈现其历次派发工单（`dispatches`）、交付产物、日志与基于永久 `refs/grove/<run_id>/<task_id>` 的完整代码改动差异（`patch.diff`）。
3. **Python 原生美观 SVG 绘图与机器确定性验收**：
   - 固化 `evotrias.github.io` 视觉设计令牌（浅/深双主题 CSS 变量 + 内嵌 `Inter` / `Space Grotesk` / `JetBrains Mono` 三种 SIL OFL 字体），13 种封闭图型（含 `steps` 步骤流与 `lineage` 谱系树、支持断轴 `tail`、前沿阶梯、有效/无效尝试标记）全部在 Python 中直接渲染为原生 SVG，网页与离线归档 `run-page.html` 共用同一套实现，且必须通过无头浏览器 DOM 包围盒**零文字重叠、零标签压标记、零无提示截断**的机器检查。
   - Web 服务作为**脱离 MCP 会话的独立只读本地进程**存活，关闭客户端后依然可随时查看实时与历史运行。

---

## 八、分阶段实施路线

1. **Step 1 — 状态内核与原子推进骨架**：`api.py`、`spec.py`、`store.py`（6 张表 + `views.json`，最新状态单份覆盖 + 事件流）、`loader.py`、`run.py`、`schedule.py`、`orders.py`、`mcp.py`、`cli.py`。用最小假方法跑通 `grove_start → grove_next → grove_done` 完整状态机事务。
2. **Step 2 — 双平台后台作业、资源池与 `grove_watch` 监控原语**：`jobs.py`（POSIX `setsid/killpg` + Windows 双后端）、`jobrun.py`（心跳、流式 `watch` 正则中止/静默检测/`output_regex` 提取、`.exit.json`）、`watch.py`（字节游标长轮询阻塞与崩溃续接）、`resources.py`（多卡拼接 + 动态空闲端口探测）、`budget.py`（四维计量）。
3. **Step 3 — 无侵入 Git Worktree、永久谱系快照与双层防作弊守卫**：`workspace.py`（`.git/info/exclude`、临时索引脏快照、`mounts` 只读挂载、Python 可编辑包重定向垫片、`refs/grove/*` 提交与 `patch.diff`）与 `guard.py`（`PreToolUse` + 评测前 Git 校验还原）。
4. **Step 4 — 跨宿主适配器与零人工介入主循环验证**：`host/{base,claude,cac,opencode,codex}.py`、`SKILL.md`、`grove-waiter.md`、权限白名单合并与 `doctor.py`，完成 Claude Code / CAC 落点与长时无人值守循环实测。
5. **Step 5 — 简洁 Web 界面、Python SVG 图表套件与机器视觉验收**：按 [docs/web/](../web/README.md) 实现 `plot/*`（首批 6 种核心渲染器 `steps/stats/progress/lineage/table/markdown` + 设计令牌）与 `web/*`（独立只读服务、主页 + 五标签页 + 检查器/代码差异视图、`run-page.html` 导出与 DOM 零重叠确定性检查）。
6. **Step 6 — 两个代表性方法落盘与端到端回归**：按 [methods.md](methods.md) 落盘 `methods/evotrias/` 与 `methods/prof_opt/`，跑通示例项目与全套崩溃恢复/防作弊/架构边界测试。
