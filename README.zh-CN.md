<p align="center">
  <img src="docs/assets/grove-banner.svg" alt="Grove — 面向编码智能体的第一性原理自动科研与架构寻优底座" width="100%">
</p>

<p align="center">
  <a href="docs/spec/grove-v3.md"><img src="https://img.shields.io/badge/Spec-v3.2-0f766e?style=flat-square" alt="Spec v3.2"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Version-0.3.1-1d4ed8?style=flat-square" alt="Version 0.3.1"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-%E2%89%A53.11-3776ab?style=flat-square" alt="Python >= 3.11"></a>
  <a href="src/grove/mcp.py"><img src="https://img.shields.io/badge/MCP-2.x-059669?style=flat-square" alt="MCP 2.x"></a>
  <a href="#宿主集成"><img src="https://img.shields.io/badge/Hosts-Claude%20Code%20%7C%20CAC%20%7C%20Codex%20%7C%20OpenCode-4f46e5?style=flat-square" alt="Supported Hosts"></a>
</p>

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong>
</p>

<p align="center">
  <a href="#核心特性">核心特性</a> ·
  <a href="#快速上手">快速上手</a> ·
  <a href="#内置寻优方法">内置寻优方法</a> ·
  <a href="#统一实验数据池">统一数据池</a> ·
  <a href="#系统架构">系统架构</a> ·
  <a href="#配置参考">配置参考</a> ·
  <a href="#cli-与-mcp-工具速查">CLI 与 MCP</a> ·
  <a href="#开发自定义方法">自定义方法</a>
</p>

---

**Grove** 是一个面向现代编码智能体（**Claude Code**、**CAC**、**Codex CLI**、**OpenCode**）的自动科研、代码优化与神经网络架构搜索（NAS）运行时底座。

Grove 严格遵循第一性原理，将**搜索调度策略**与**底层执行原语**彻底解耦：所有寻优算法均以纯函数式 Python 状态机插件（`methods/<name>/`）独立演进；Grove 基座保持 100% 领域中立，专注提供**隔离 Git Worktree 沙盒、双层物理防篡改评测、进程组流式监控、无死锁 GPU/端口令牌池、内容寻址（CAS）统一实验数据池与只读实时可视化看板**。

---

## 核心特性

- **纯状态机可插拔方法** — 每个搜索范式仅需实现 `(state, event) -> (state', actions)` 状态转移，仅依赖 Python 标准库与 [`grove.api`](src/grove/api.py)，配合确定性随机数 `ctx.rng` 保证搜索轨迹 **100% 可重放**。
- **宿主原生协同执行** — 直接在当前编码智能体会话内通过 `/grove` 调度后台子代理并发执行，无黑盒嵌套 CLI 守护进程；运行期间可随时直接输入自然语言想法（经 `grove_note` 非阻塞注入下一轮决策）。
- **零污染 Git Worktree 与双层防篡改** — 每个候选任务在独立 `.grove/wt/<run>/<task>/` 中运行并快照至私有引用 `refs/grove/<run>/<task>` Commit DAG，绝不污染用户当前分支与暂存区；宿主 `PreToolUse` 钩子物理拦截 `hidden_paths` 读取，评测前自动校验并还原被篡改的 `protected_paths`。
- **交互式基线校准与沙盒预演** — `/grove-prepare` 自动执行微探针实测基线耗时与测量噪声下界（$\sigma_0$），与用户协商确认训练保真度与时延/精度目标，生成 `research.md`、`research_spec.json` 与 `grove.yml`，并通过 `grove setup-check` 在临时分离工作树中完成端到端预演。
- **Schema 驱动的统一科研数据池** — 配置 `run.dataset` 后，各方法通过 `ctx.collect` 自动将每个候选的代码快照、`root.patch`、性能指标及类型化产物（如 `model.onnx`、Profiling 报告、训练曲线）统一归档至 SHA-256 内容寻址存储（`blobs/sha256/`）+ SQLite（`dataset.db`）+ `index.jsonl`，直接支撑性能预测器（Predictor）与 Zero-Cost NAS 研究。
- **进程组流式监管、GPU 租约与实时看板** — 独立操作系统进程组配合 `grove_watch` 支持正则早停唤醒与 OOM/NaN 流式熔断；无死锁 GPU/端口令牌池精确统计四维耗时（`wall` / `active` / `agent` / `resource` 秒）；内置零外部依赖的原生 SVG Web 看板并支持一键导出离线归档 `run-page.html`。

---

## 快速上手

### 1. 安装

环境要求：**Python >= 3.11**、**Git >= 2.25**（支持 Linux、macOS、Windows）。

```bash
pip install .          # 若需修改 Grove 基座源码可使用 `pip install -e .`
grove install          # 自动识别宿主环境 (claude | cac | codex | opencode)
grove doctor           # 自检 Git Worktree、SQLite WAL、端口与宿主钩子状态
```

### 2. 模型结构优化与 NAS 标准工作流（推荐）

在目标 Git 项目目录下打开 **Claude Code**（或对应宿主）：

1. **交互式基线探测与契约校准** — 在会话中输入 `/grove-prepare`。引导智能体会探测仓库结构、实测基线训练耗时与噪声水平，向你提出训练保真度与目标时延建议，确认后自动生成 `research.md`、`research_spec.json` 与 `grove.yml`。
2. **分离工作树沙盒预检** — 在正式消耗 GPU 算力前，一键校验工作树隔离、数据目录挂载、评测器输出与数据集 Schema：
   ```bash
   grove setup-check
   ```
3. **启动自治搜索** — 在会话中输入 `/grove`（或输入 `/grove 现在有哪些算法适合我的任务？`）。修改 `grove.yml` 中一行 `method:` 即可在 6 种内置搜索范式间无缝切换。
4. **打开实时看板、查看数据池与落地最优候选**：
   ```bash
   grove serve                                       # 启动只读实时 Web 看板
   grove dataset stats                               # 查看跨轮次沉淀的模型样本与 CAS 去重统计
   grove apply                                       # 预览最优候选产物的 Unified Diff
   grove apply --in-place                            # 一键写回工作区（或用 --branch feat/best 导出分支）
   ```

### 3. 开箱即用示例工程

[`examples/`](examples/) 目录下提供了 7 套自包含可运行示例：

| 示例目录 | 演示方法 | 核心演示内容 |
|---|---|---|
| [`examples/evoresearch/`](examples/evoresearch/) | `evoresearch` | 并发科学假设提案、独立代码审查与多次重复可信测量 |
| [`examples/genesis-nas/`](examples/genesis-nas/) | `genesis_nas` | 模块递归拆解（`architect` -> `builder` -> `integrator`）与多保真双目标 Pareto 搜索 |
| [`examples/nas-agent/`](examples/nas-agent/) | `nas_agent` | 可微神经网络多代理搜索、流式失败快筛自愈与 2D Pareto 前沿 |
| [`examples/mcts/`](examples/mcts/) | `mcts` | 动态归一化 UCT + 虚拟损失（Virtual Loss）并行蒙特卡洛树搜索 |
| [`examples/greedy/`](examples/greedy/) | `greedy` | 多样化并发严格单调爬山基线 |
| [`examples/number-guessing-git/`](examples/number-guessing-git/) | `greedy` | 多文件 Git Worktree 演化谱系与 Web 看板逐节点代码 Diff |
| [`examples/number-guessing/`](examples/number-guessing/) | `evotrias` | 极简单文件多谱系异步进化快速体验 |

---

## 内置寻优方法

Grove 内置 **6 套生产级寻优方法**，全部基于 `grove.api` 纯状态机实现，共享统一研究契约（`research_spec.json`）与统一数据池（`run.dataset`）：

| 方法名 (`method`) | 搜索范式 | 核心机制 | 典型适用场景 |
|---|---|---|---|
| **[`evoresearch`](methods/evoresearch/)** | 假设驱动的演化科研 | Researcher 选父代并提出可证伪假设 -> Worker 实现 -> Reviewer 独立审查门控 -> 可信重复测量与按版本证据聚合 | 严谨模型结构优化、消融验证、带噪基准评测与多目标对比 |
| **[`genesis_nas`](methods/genesis_nas/)** | 模块递归分工与多保真 NAS | 模块级拆解与并行构建集成；同主干并行短训快筛、正交改动组合复测、长训晋升主干并维护 2D Pareto 前沿 | 联合演化骨干网络、特征提取器、Neck 与检测/分类头 |
| **[`nas_agent`](methods/nas_agent/)** | 硬件感知多代理 Pareto NAS | `architect` 提案 -> 隔离 `coder` 实现 -> 流式熔断 `probe` 与自动 Debug -> 异步占卡 `train` + Diff 归因记忆 -> 2D Pareto 前沿 | 受时延、FLOPs 或参数量严格约束的模型架构轻量化与寻优 |
| **[`mcts`](methods/mcts/)** | 并行 UCT 蒙特卡洛树搜索 | 动态 `[0, 1]` 尺度不变奖励归一化、闭式 UCT + **Virtual Loss** 并发子树分流、渐进拓宽与祖先链回传 | 需要多步深层结构改写、易陷入局部最优的非凸搜索空间 |
| **[`evotrias`](methods/evotrias/)** | 多谱系异步滚动进化 | 方向探索、Root Barrier、退火 UCB + 跨谱系精英迁移（`p=0.1`）、经验蒸馏与停滞元策略指导 | 长周期复杂算法发现与启发式策略演化 |
| **[`greedy`](methods/greedy/)** | 并行多样化单调爬山 | 锚定全局最优候选、严格单调接受准则（`max`/`min`）、并发槽位视角分化、失败防重记忆与闭环 Debug | 快速局部结构调优与受控对照基线（Baseline） |

---

## 统一实验数据池

在 `grove.yml` 中配置一次 `run.dataset`，即可跨方法、跨运行持续沉淀结构化实验资产，直接服务后续 **性能预测器训练（Predictor）**、**Zero-Cost Proxy 设计** 与离线元分析：

```text
<dataset_dir>/
├── dataset.json                 # 数据集元信息清单与实验协议指纹
├── dataset.db                   # SQLite WAL 关系型索引（支持毫秒级 SQL 条件筛选）
├── index.jsonl                  # 只追加流式 JSONL 样本清单
├── blobs/sha256/<ab>/<sha256>   # 只读内容寻址存储（自动去重 ONNX / 权重等大文件）
└── records/<record_id>/         # 单条样本的代码快照、root.patch、指标与产物引用
```

```bash
grove dataset stats              # 查看样本总量、成败分布、保真度层级与 CAS 去重体积统计
grove dataset verify             # 对全部已入库样本与 CAS Blob 执行 SHA-256 完整性校验
grove dataset sync               # 从历史运行记录增量回填或同步数据集样本
```

---

## 系统架构

```mermaid
flowchart TB
    subgraph Host["编码智能体宿主 (Claude Code / CAC / Codex / OpenCode)"]
        PREP["/grove-prepare<br/>基线微探针 · 噪声校准 · 生成 grove.yml"]
        FG["/grove 主会话控制器<br/>无状态循环: grove_prepare -> grove_start -> grove_next"]
        BG["后台角色子代理<br/>读取 order.md -> 编码 / grove_watch -> grove_done"]
        WT["grove-waiter<br/>通过 grove_wait 阻塞监听事件"]
        HOOK["PreToolUse 安全钩子<br/>工作树越界写拦截 & hidden_paths 保护"]
    end

    subgraph Core["Grove 原子运行时基座 (src/grove/) — 100% 领域中立"]
        MCP["MCP 2.x 服务 & CLI (1:1 原子能力对齐)"]
        ENG["RuntimeEngine<br/>三阶段事务: Reconcile -> Deliver -> Launch"]
        GIT["WorkspaceManager & Guard<br/>Git Worktrees · refs/grove/* DAG · protected_paths"]
        SUP["ProcessSupervisor & ResourcePool<br/>进程组监管 · grove_watch · GPU/端口租约 · 四维计时"]
        DATA["DatasetIngestor<br/>Schema 校验 · CAS blobs/sha256 · dataset.db"]
        WEB["只读 Web 看板 & ChartKit<br/>五标签视图 · 13 类防碰撞原生 SVG · run-page.html"]
    end

    subgraph Methods["可插拔方法状态机 (methods/&lt;name&gt;/)"]
        METH["Method.on_event(ctx, event) -> list[Action]<br/>仅依赖 Python 标准库 + grove.api"]
    end

    PREP --> MCP
    FG <--> MCP
    BG <--> MCP
    WT <--> MCP
    HOOK --> GIT
    MCP <--> ENG
    ENG <--> METH
    ENG <--> GIT
    ENG <--> SUP
    ENG <--> DATA
    ENG --> WEB
```

---

## 配置参考

`grove.yml` 核心配置示例：

```yaml
method: evoresearch                   # 内置方法名，或自定义方法包目录路径

run:
  max_parallel: 4                     # 最大并发任务数（agent + script）
  seed: 2026                          # 驱动 ctx.rng 的确定性随机种子
  resources:                          # 无死锁互斥资源令牌池与动态端口池
    gpu:
      tokens: ["0", "1"]
      env:
        CUDA_VISIBLE_DEVICES: "{token}"
    port:
      port_range: [29500, 29599]
      env:
        MASTER_PORT: "{token}"
  workspace:                          # Git Worktree 沙盒挂载与双层物理防篡改
    mounts: ["data"]                  # 将未入库/gitignored 数据目录软链挂载进工作树
    protected_paths: ["scripts/eval.py", "research_spec.json"]
    hidden_paths: ["data/private_test"]
    python_editable_redirect: true    # 自动将 editable 安装重定向至当前候选工作树
  budget:
    walltime: 6h
    tasks: 120
  dataset:                            # 可选：跨运行统一科研数据池
    dir: datasets/arch_pool
    name: my_nas_pool
    code:
      mode: changed_and_patch
      include: ["src/**/*.py", "models/**/*.py"]
    schema:
      fields:
        primary_metric: { type: number, required: true }
        latency_us:     { type: number, required: false, min: 0 }
      artifacts:
        onnx_model:     { kind: file, target: artifacts/model.onnx, required: false, storage: cas }
        eval_report:    { kind: json, target: artifacts/result.json, required: false }

inputs:                               # 按所选方法 method.yml 做强类型校验的输入参数
  goal: "在验证集核心指标退化不超过噪声下界的前提下，将推理时延降低 40%"
```

---

## CLI 与 MCP 工具速查

### 9 个核心 MCP 2.x 原子工具（与 CLI 1:1 对齐）

| MCP 工具名 | 对应 CLI 命令 | 调用方 | 作用说明 |
|---|---|---|---|
| `grove_prepare` | `grove prepare [method]` | 主会话 / 用户 | 列出可用方法与选型指引，或编译目标方法角色并返回输入参数定义 |
| `grove_start` | `grove start [run_id]` | 主会话 / 用户 | 创建经确认的新运行或恢复中断运行，自动拉起只读 Web 看板 |
| `grove_next` | `grove next [--run-id ID]` | 主会话 `/grove` | 执行 `Reconcile -> Deliver -> Launch` 原子推进并返回新派发工单 |
| `grove_done` | `grove done --run-id ID --task-id T --dispatch N` | 角色子代理 | 校验交付物、在途子进程与工作树快照后原子完成交单 |
| `grove_wait` | `grove wait --run-id ID` | `grove-waiter` | 长轮询阻塞等待任意后台脚本结束或子代理交单 |
| `grove_watch` | `grove watch --run-id ID --task-id T -- <cmd>` | 角色子代理 | 启动或按字节游标续接托管进程组，支持 `--until-regex`、`--fail-regex`、`--idle-timeout` |
| `grove_note` | `grove note --run-id ID "<text>"` | 主会话 / 用户 | 向正在运行的搜索非阻塞注入自然语言纠偏与启发指导 |
| `grove_status` | `grove status [run_id]` | 任意端 | 查询当前进度、活跃资源租约、四维计时快照与最优产物落地命令 |
| `grove_control` | `grove control --run-id ID --action stop` | 用户 | 安全停止运行（`--jobs kill` 立即终止进程组；`--jobs wait` 等待在途作业排空） |

### 生命周期、沙盒预检与数据池命令

| CLI 命令 | 作用说明 |
|---|---|
| `grove install [--host HOST] [--scope user\|project]` | 安装 `/grove` 与 `/grove-prepare` 技能、`grove-waiter`、MCP 配置与 `PreToolUse` 安全钩子 |
| `grove setup-check [--no-smoke] [-- <cmd>]` | 校验 `grove.yml`、目录挂载与数据集 Schema，并在临时分离工作树中执行端到端沙盒冒烟预演 |
| `grove dataset {stats\|verify\|sync} [--dir PATH]` | 查看统一数据池统计摘要、校验 SHA-256 哈希完整性，或从历史运行同步样本 |
| `grove serve [--host 127.0.0.1] [--port PORT]` | 启动独立只读多项目 Web 实时看板（加 `--mcp` 时启动 stdio MCP 服务） |
| `grove apply [run_id] [task_id] [--in-place] [--branch B]` | 预览最优产物 Diff、原地写回项目目录、导出新 Git 分支或输出 `--patch-out` 补丁 |
| `grove doctor [--json]` | 执行 Python、Git Worktree、SQLite WAL、端口、宿主安装与方法包完整性诊断 |

---

## 宿主集成

`grove install` 采用非破坏性合并策略（修改已有配置前自动生成 `.bak` 备份），并将运行时生成路径写入 `.git/info/exclude`，确保宿主仓库 `git status` 始终干净：

| 宿主 (`--host`) | 默认安装域 | 安装技能 | 编译角色与安全钩子落点 |
|---|---|---|---|
| `claude` (Claude Code) | `user` (`~/.claude`) | `/grove`, `/grove-prepare` | `~/.claude/agents/grove-waiter.md`、项目 `.claude/agents/grove-<method>-<role>.md`、`PreToolUse` 钩子 |
| `cac` (CAC) | `project` (`.cac`) | `/grove`, `/grove-prepare` | `.cac/agents/*`、`.mcp.json`、`PreToolUse` 钩子 + 自动注入 `grove_watch` |
| `codex` (Codex CLI) | `project` (`.codex`) | `/grove`, `/grove-prepare` | `.codex/agents/*`、`.codex/config.toml` (`[mcp_servers.grove]`) |
| `opencode` (OpenCode) | `project` (`.opencode`) | `/grove`, `/grove-prepare` | `.opencode/agents/*`、`opencode.json`、`.opencode/plugins/grove-guard.js` |

---

## 开发自定义方法

无需修改 Grove 核心代码，只需在 `<project>/methods/<name>/` 或 `methods/<name>/` 下放置三个文件即可扩展全新搜索范式：

```text
methods/my_method/
├── method.yml          # 方法元数据、强类型输入 Schema 与提问提示语
├── flow.py             # 继承 grove.api.Method 的纯状态机实现
└── agents/
    └── solver.md       # 宿主中立的角色提示词（YAML Frontmatter + Markdown 正文）
```

```python
from grove.api import Action, ContextProtocol, Finish, Method, Started, Task, TaskDone

class MyMethod(Method):
    def on_event(self, ctx: ContextProtocol, event: object) -> list[Action]:
        if isinstance(event, Started):
            ctx.state["round"] = 0
            return [Task(kind="agent", name="edit", role="solver", workdir={"from": "HEAD"}, brief=ctx.inputs["goal"])]

        if isinstance(event, TaskDone) and event.task.name == "edit":
            return [Task(kind="script", name="eval", argv=list(ctx.inputs["evaluator"]), workdir={"from": f"task:{event.task.id}"})]

        if isinstance(event, TaskDone) and event.task.name == "eval":
            return [Finish("completed", summary=f"Score: {event.output_json.get('score')}", task_id=event.task.id)]
        return []
```

**方法插件三条边界铁律**：
1. 仅允许导入 Python 标准库与 [`grove.api`](src/grove/api.py)（架构边界测试严格禁止导入 `grove.runtime` 或 `grove.plot`）。
2. `on_event` 必须保持纯函数式——禁止读写磁盘、启动子进程、读取挂钟时间或使用全局 `random`（随机数统一使用 `ctx.rng`）。
3. 通过 `ctx.publish(...)` 发布符合 [`docs/web/panel-contract.md`](docs/web/panel-contract.md) 的可视化面板，通过 `collect_records(ctx, ...)` 向统一数据池提交样本。

---

## 规范文档与测试验证

- **核心规范**：[Grove v3.2 架构规范](docs/spec/grove-v3.md) · [内置方法规范](docs/spec/methods.md)
- **Web 与可视化**：[Web 看板规范](docs/web/pages.md) · [13 类面板数据契约](docs/web/panel-contract.md) · [ChartKit 视觉规范](docs/web/chart-style.md)

在隔离的 `GROVE_HOME` 下运行全量测试套件：

```bash
GROVE_HOME=/tmp/grove-test python3 -m pytest -q
```
