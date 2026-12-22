# Grove

**First-Principles Autonomous Research & Optimization Runtime for Coding Agents**

[![Spec](https://img.shields.io/badge/Spec-v3.2-0f766e)](docs/spec/grove-v3.md)
[![Version](https://img.shields.io/badge/Version-0.3.1-1d4ed8)](pyproject.toml)
[![Python](https://img.shields.io/badge/Python-%E2%89%A53.11-3776ab)](pyproject.toml)
[![Hosts](https://img.shields.io/badge/Hosts-Claude%20Code%20%7C%20CAC%20%7C%20Codex%20%7C%20OpenCode-4f46e5)](#host-integrations--the-grove-skill)

Grove 是一个面向科研实验、系统性能调优与深度学习架构搜索的**通用自治寻优底座**。它遵循第一性原理：**彻底剥离“算法调度策略”与“系统执行原语”**——什么时候派子代理改代码、什么时候跑评测/训练脚本、如何做谱系选择或早停回溯，100% 由可插拔的方法包（`methods/<name>/`）以纯 Python 状态机自治；Grove 基座严格保持领域中立，只提供原子级**持久化事务、无侵入 Git Worktree 代码快照、双层物理防作弊、跨平台后台进程树监管、流式阻塞监控（`grove_watch`）、无死锁资源/端口租约与只读可视化看板**。

Grove **原生运行在宿主主会话中**（Claude Code、CAC、Codex CLI、OpenCode），不嵌套黑盒 `claude -p` 守护进程，不抢占用户交互终端，支持长达数小时的无人值守运行与运行中免中断自然语言纠偏。

---

## 目录

- [核心设计哲学与特性](#核心设计哲学与特性)
- [系统架构](#系统架构)
- [环境要求与安装](#环境要求与安装)
- [快速开始（60 秒跑通）](#快速开始60-秒跑通)
- [内置生产级预置方法（Preset Methods）](#内置生产级预置方法preset-methods)
- [宿主集成与 `/grove` Skill 机制](#宿主集成与-grove-skill-机制)
- [CLI 与 MCP 2.x 原子工具对照](#cli-与-mcp-2x-原子工具对照)
- [Web 实时看板与 ChartKit 可视化](#web-实时看板与-chartkit-可视化)
- [开发自定义 Method 插件](#开发自定义-method-插件)
- [配置参考（`grove.yml`）](#配置参考groveyml)
- [仓库结构与测试验证](#仓库结构与测试验证)

---

## 核心设计哲学与特性

1. **纯事件驱动状态机模型**
   每个优化算法只需实现一个纯函数式状态转移接口：
   $$(\text{ctx.state},\ \text{event}) \longrightarrow (\text{ctx.state}',\ \text{list}[\text{Task} \mid \text{Finish} \mid \text{Attention}])$$
   方法插件仅允许导入 Python 标准库与 [`grove.api`](src/grove/api.py)，内部使用基于 `(run_seed, event_seq)` 派生的确定性随机数生成器 `ctx.rng`，保证任意复杂搜索轨迹 **100% 确定性可重放**。

2. **宿主主会话原生协同（零黑盒嵌套）**
   前景主会话通过极简无状态控制器 `/grove` 调用 `grove_next` 推进状态机，利用宿主原生后台子代理并发执行代码生成与调试，运行期间用户无需按 `Esc` 打断即可直接输入自然语言想法（经 `grove_note` 注入状态机下一拍）。

3. **独立进程组监管与四层防断链 `grove_watch`**
   针对训练/评测等长耗时任务及无原生 `Monitor` 工具的宿主（如 CAC），Grove 使用独立操作系统进程组（POSIX `start_new_session` + `killpg` / Windows Job Object）托管子进程，配合字节游标长轮询 `grove_watch`，原生支持正则早停唤醒（`until_regex`）、OOM/NaN 异常流式熔断（`fail_regex` / `abort_regex`）、静默死锁超时（`idle_timeout`）及子代理崩溃后的零丢失断点续接。

4. **零侵入 Git Worktree 快照与双层物理防作弊**
   - **零污染宿主仓库**：每个代码修改任务在独立的 `.grove/wt/<run_id>/<task_id>/` Git Worktree 中隔离执行，自动完成快照提交并写入私有引用空间 `refs/grove/<run_id>/<task_id>`（构建完整多父 Git Commit DAG 与 `patch.diff`），绝不触碰用户当前分支、暂存区或 `.gitignore`（排除规则仅写入 `.git/info/exclude`）。
   - **双层物理防作弊**：第一层通过宿主 `PreToolUse` Hook 物理拦截对 `hidden_paths`（私有测试集/答案）的读取与越界写入；第二层在运行客观评测脚本前校验 `protected_paths`（如 `evaluator.py`）的 Git Blob 哈希，发现篡改自动还原并记录 `guard_violation` 失败事件；子代理无任何自报分数的通道。

5. **无死锁资源令牌池与四维学术计时（4D Telemetry）**
   在 SQLite `BEGIN IMMEDIATE` 事务下按字典序原子申请多池资源（如 GPU 编号令牌、动态空闲 TCP 端口范围），从根源消除并发死锁；自动精确统计四维指标：
   - `wall_seconds`（日历挂钟耗时）
   - `active_seconds`（并发区间并集去重后的真实活跃耗时）
   - `agent_seconds`（LLM 子代理累计推理/编码工时）
   - `resource_seconds`（各硬件资源池累计令牌秒数，如 `{"gpu": 3600.0}`）

6. **克制、高信噪比的只读 Web 看板与纯 Python ChartKit**
   采用三栏布局 + 五标签页（`总览 / 流程 / 图表 / 表格 / 记录`），内置 13 类带几何碰撞检测（`CollisionMap`）的纯 Python 原生 SVG 图表渲染器，支持一键导出零外部依赖的单文件离线归档 `run-page.html`。

---

## 系统架构

```mermaid
flowchart TB
    subgraph Host["Coding-Agent Host (Claude Code / CAC / Codex / OpenCode)"]
        FG["前景主会话 (/grove Skill)<br/>无状态循环: grove_prepare -> 确认 -> grove_start -> grove_next"]
        BG["后台业务子代理 (grove-&lt;method&gt;-&lt;role&gt;)<br/>读取 order.md -> 编码/调用 grove_watch -> grove_done"]
        WT["后台守望子代理 (grove-waiter)<br/>阻塞长轮询 grove_wait 直至事件到达"]
        HOOK["宿主安全钩子 (PreToolUse)<br/>工作树越界写拦截 & hidden_paths 防偷看"]
    end

    subgraph Core["Grove Atomic Runtime (src/grove/) — 100% 领域中立"]
        MCP["MCP 2.x Server & CLI (1:1 原子工具对齐)"]
        ENG["RuntimeEngine<br/>三阶段幂等事务: Reconcile -> Deliver -> Launch"]
        SUP["ProcessSupervisor & jobrun<br/>独立进程组 / 心跳 .hb / 原子收据 .exit.json"]
        RES["ResourcePool & BudgetTracker<br/>字典序无死锁令牌池 / 动态端口 / 4D 计时"]
        GIT["WorkspaceManager & WorkspaceGuard<br/>Git Worktree / refs/grove/* DAG / protected_paths 哈希校验"]
        DB[("SQLite WAL (grove.db)<br/>runs / events / tasks / dispatches / jobs / leases")]
        WEB["Read-Only Web Server & ChartKit<br/>三栏五标签看板 + 13 类防碰撞原生 SVG + run-page.html"]
    end

    subgraph Plugin["Autonomous Method Plugins (methods/&lt;name&gt;/)"]
        METH["Method.on_event(ctx, event) -> list[Action]<br/>仅依赖 Python 标准库 + grove.api"]
    end

    FG <-->|"stdio MCP / CLI"| MCP
    BG <-->|"grove_watch / grove_done"| MCP
    WT <-->|"grove_wait"| MCP
    HOOK -->|"grove hook"| GIT
    MCP <--> ENG
    ENG <--> METH
    ENG <--> SUP
    ENG <--> RES
    ENG <--> GIT
    ENG <--> DB
    DB --> WEB
```

---

## 环境要求与安装

- **操作系统**：Linux、macOS 或 Windows
- **Python**：`>= 3.11`
- **Git**：`>= 2.25`（支持 `git worktree`）
- **可选宿主**：Claude Code、CAC、Codex CLI 或 OpenCode（亦可通过纯 CLI 或 Python API 驱动）

```bash
# 在仓库目录里安装。内置方法随包一起安装，装完不依赖仓库目录
pip install .

# 要改基座代码时，用可编辑模式
git clone https://github.com/Honglin20/Grove.git
cd Grove
pip install -e .

# 运行环境自检（解释器、Git、SQLite、回环端口、宿主安装与当前方法的角色文件）
grove doctor
```

---

## 快速开始（60 秒跑通）

### 1. 在目标项目中编写 `grove.yml`

以内置单文件/工作树通用爬山法 `greedy` 为例（也可直接不写配置，在会话里输入 `/grove 现在有什么算法` 让主会话展示内置与项目本地方法目录并引导生成配置）：

```yaml
method: greedy

run:
  max_parallel: 2
  seed: 42
  workspace:
    protected_paths:
      - evaluator.py
    hidden_paths:
      - evaluator.py
  budget:
    walltime: 2h
    tasks: 40

inputs:
  goal: "优化 solver.py，在严格遵守评测器约束的前提下最大化 fitness 指标"
  evaluator: ["$GROVE_PYTHON", "evaluator.py", "--artifact", "$ARTIFACT", "--out", "$OUTPUT_JSON"]
  artifact: "solver.py"
  initial_program: "solver.py"
  use_worktree: true
  max_total_tasks: 20
  max_concurrent_tasks: 2
  direction: "max"
  score_key: "fitness"
```

> 仓库内提供了开箱即用的完整示例工程：
> - [`examples/number-guessing/`](examples/number-guessing/)：`evotrias` 快速起步样例
> - [`examples/greedy/`](examples/greedy/)：`greedy` 单调爬山基线样例
> - [`examples/number-guessing-git/`](examples/number-guessing-git/)：`greedy` 的 Git 工作树版猜数样例。多文件仓库，每个候选在自己的 worktree 里改；看板上每一步都能点开看改了哪些文件、差异和改完的全文
> - [`examples/mcts/`](examples/mcts/)：`mcts` 蒙特卡洛树搜索样例
> - [`examples/nas-agent/`](examples/nas-agent/)：`nas_agent` 纯 Python 可微神经网络（TinyNet）多指标 Pareto 架构搜索微仓库（含 `make_repo.py` 一键初始化目标项目）
> - [`examples/evoresearch/`](examples/evoresearch/) 用 CPU 小实验演示并发提案、独立审查和重复测量。
> - [`examples/genesis-nas/`](examples/genesis-nas/) 用 CPU 上的 XOR 分类器演示模块递归分工、并行集成和整网训练。

### 2. 安装宿主适配文件

```bash
grove install                    # 省略 --host 时自动探测；支持 claude | cac | codex | opencode
grove install --scope project    # 只装进当前项目
```

- **Claude Code**：默认装到用户级，一台机器装一次。`/grove` 主控技能、`grove-waiter` 守望代理、权限白名单、`PreToolUse` Hook 和 MCP 服务条目写在 `~/.claude` 下，不带项目路径；之后在任何项目里都能直接用 `/grove`。
- **角色文件**。`grove_prepare` 在提问前把当前方法的角色编译到项目的 `.claude/agents/`，`grove_start` 在新建和续行时复查。修改 `agents/*.md` 后无需重装。
- **其他宿主**（CAC、Codex CLI、OpenCode）：装进当前项目。这三个适配器的文件落点只有单元测试，没有在真实宿主上跑过。

已有的配置文件只合并、不覆盖，改之前备份成 `.bak`。Grove 写进项目的文件和运行数据登记到 `.git/info/exclude`，不出现在 `git status` 里；`.claude/settings.json`、`.mcp.json` 这类项目自己的配置不隐藏。

一个项目同一时间只跑一个方法。项目里有未结束的运行时，`grove_prepare`（带方法名）和已确认的新建请求都会返回现有运行的 `run_id` 和状态；无参调用 `grove_prepare()` 则随时只读列出可用算法目录。

### 3. 在宿主会话中启动自动寻优

打开 Claude Code（或对应宿主），直接输入：

```text
/grove
```

不知道选什么算法时，也可以直接问：

```text
/grove 现在有什么算法？哪个适合我的任务？
```

主会话会无参调用 `grove_prepare()` 列出全部内置及项目本地 `methods/*/` 算法说明、适用场景（`when_to_use`）、约束条件（`constraints`）与并发建议。

**每次新建都需要你确认。** 即使项目已有完整的 `grove.yml`，主会话也会先准备原生角色，展示目标、评测命令、预算、并发及其他生效参数，等你明确同意。只修改参数会得到一份更新后的方案。取消时保留已准备的角色，不改配置、不建运行。续行沿用原配置。

- **运行中实时纠偏**（无需按 `Esc` 中断）：直接在对话框输入想法，例如 `"重点尝试分块矩阵近似，参考候选 c0004 的结构"`，主会话会自动通过 `grove_note` 注入方法状态机并优先派发。
- **打开只读 Web 实时看板**：
  ```bash
  grove serve --project-dir /path/to/your/project
  ```
- **将最优候选代码一键落地到项目工作区、导出新分支或补丁**（同时支持单文件模式、Git Worktree 模式与候选别名如 `c0002`）：
  ```bash
  grove apply                              # 预览最近一次运行最优产物的 Unified Diff
  grove apply --in-place                   # 将最优候选代码写回项目目录（遇到运行后手动修改自动保护）
  grove apply <run_id> <task_id> --branch feat/grove-best --patch-out best.patch
  ```

---

## 内置生产级预置方法（Preset Methods）

Grove 内置 **6 个预置方法**，全部严格通过 `grove.api` 纯状态机实现，覆盖主流自动科研与工程调优范式（可通过 `grove prepare` 查看完整目录与选型指引）：

| 方法名 (`method`) | 算法范式 | 核心机制与状态机特性 | 可视化面板 | 典型适用场景 |
|---|---|---|---|---|
| **[`evoresearch`](methods/evoresearch/)** | 异步假设检验和多目标比较 | Researcher 选父并提出假设，Worker 实现后请求独立审查，在获批版本上测量、复测、修订或回退。按交付版本聚合证据 | `stats`, `lineage`, `table` | 需要比较失败原因、验证假设、做消融或复测的 Git 项目 |
| **[`genesis_nas`](methods/genesis_nas/)** | 递归分解和模块集成 | Manager 按目录分工，Executor 并行实现。局部检查通过后合并改动，逐层验收，再对整网进行代理筛选和可选训练，保留双目标 Pareto 前沿 | `stats`, `lineage`, `table` | 编码器、特征提取模块和分类头协同优化 |
| **[`evotrias`](methods/evotrias/)** | 多谱系滚动异步进化（100% 复现 FAST-Evolve 16 项行为） | `explore` 方向生成 → Root 阶段（10 次重试预算）与严格 **Root Barrier** → 谱系份额 + 局部 UCB + 退火温度父代采样 + `p_migrate=0.1` 跨谱系精英迁移 → 5 触发器 `notes_writer` 经验蒸馏（带 3 次校验重试） → 停滞检测（`window=5, patience=4`）触发 `meta_writer` 元策略指导 | `stats`, `progress`, `lineage`, `table` (×2), `markdown` | 复杂算法发现、启发式搜索、单文件或多文件仓库长周期进化 |
| **[`greedy`](methods/greedy/)** | 并行多样化严格单调爬山（Hill-Climbing Baseline） | 始终锚定当前全局最优候选；严格单调接受准则（`max`/`min`）；并发槽位确定性分化变异视角 + 同锚点失败记忆防重；`implement → evaluate → debug` 闭环 | `stats`, `progress`, `lineage`, `table` | 快速局部调优、对照实验标准基线（Baseline） |
| **[`mcts`](methods/mcts/)** | 动态归一化 UCT + 虚拟损失并行蒙特卡洛树搜索 | 动态 Min-Max 奖励归一化 $q \in [0, 1]$（严格尺度不变） → 闭式 UCT 选择 + **Virtual Loss**（展开时沿祖先链加虚拟在途计数、终态释放，确保并发 Worker 自动分流探索不同子树） → 渐进拓宽（Progressive Widening）与祖先轨迹回传 | `stats`, `progress`, `lineage` (含 `n=`/`Q=` 徽章), `table` | 深度多步结构改写、易陷入局部最优的非凸代码搜索空间 |
| **[`nas_agent`](methods/nas_agent/)** | 多代理 Git Worktree 架构搜索 + 2D Pareto 前沿 | `architect` 提案 → 隔离 Worktree `coder` 实现 → 带 OOM/NaN/NCCL/静默流式熔断守卫的 `probe`（失败自动触发 Worktree `coder` Debug 修复） → 硬件参数量/延迟约束与代理分数门控 → **非阻塞异步占卡 `train`** + `reflector` 基于 `CommitInfo` Diff 的结构归因记忆 → 精确二维非支配 Pareto 前沿 | `stats`, `progress`, `scatter` (2D Pareto), `lineage`, `table` | 神经网络架构搜索（NAS）、精度-延迟/参数量多目标权衡设计 |

---

## 宿主集成与 `/grove` Skill 机制

### `/grove` Skill 的源码位置与安装落点

- **源码模板位置**：
  - 主会话控制器模板：[`src/grove/host/templates/SKILL.md`](src/grove/host/templates/SKILL.md)
  - 后台事件守望代理模板：[`src/grove/host/templates/grove-waiter.md`](src/grove/host/templates/grove-waiter.md)
  - 四大宿主编译器：[`src/grove/host/`](src/grove/host/)（[`base.py`](src/grove/host/base.py)、[`claude.py`](src/grove/host/claude.py)、[`cac.py`](src/grove/host/cac.py)、[`codex.py`](src/grove/host/codex.py)、[`opencode.py`](src/grove/host/opencode.py)）
- **编译与安装机制**：
  1. `grove install [--host <host>] [--scope user|project]` 渲染 `SKILL.md`（按宿主替换后台派发参数，如 `run_in_background` 或 `background`）与 `grove-waiter.md`；非破坏性合并宿主 MCP 配置与 `PreToolUse` Hook（修改已有文件前自动生成 `.bak` 备份，已有的备份不覆盖）；写安装收据：用户级在 `$GROVE_HOME/install.json`，项目级在 `.grove/install.json`。
  2. 方法角色文件由 `grove_prepare` 和 `grove_start` 编译（用户级安装不写角色文件；`--scope project --method <name>` 会顺带装一次）：扫描方法下的 `agents/*.md`，**逐字节原样保留 Markdown 正文提示词**，仅将顶部宿主中立的 YAML Frontmatter（`tools: [read, write, edit, bash, glob, grep]`）编译为目标宿主的专属格式，并自动注入 `grove_done` 与 `grove_watch` 工具权限。内容相同不重写，上一个方法留下的角色文件删除。
  3. 项目级安装另外生成跨平台 CLI 垫片 `.grove/bin/grove`，并把写进项目的文件登记到 `<git_common_dir>/info/exclude`。

| 宿主 (`--host`) | `/grove` Skill 安装路径 | 编译后子代理路径 | MCP 与 Hook 配置合并目标 |
|---|---|---|---|
| `claude` (Claude Code) | 用户级 `~/.claude/skills/grove/SKILL.md`<br>项目级 `.claude/skills/grove/SKILL.md` | waiter 在安装目录的 `agents/` 下；角色文件在项目里：<br>`.claude/agents/grove-<method>-<role>.md` | 用户级：`~/.claude/settings.json`（`PreToolUse`、权限白名单）+ `~/.claude.json`<br>项目级：`.mcp.json` + `.claude/settings.json` |
| `cac` (CAC) | `.cac/skills/grove/SKILL.md` | `.cac/agents/grove-<method>-<role>.md`<br>`.cac/agents/grove-waiter.md` | `.mcp.json` + `.cac/settings.json`（`PreToolUse` Hook；强制注入 `grove_watch` 补齐无 `Monitor` 能力） |
| `codex` (Codex CLI) | `.codex/skills/grove/SKILL.md` | `.codex/agents/grove-<method>-<role>.md`<br>`.codex/agents/grove-waiter.md` | `.codex/config.toml` (`[mcp_servers.grove]`) + `.grove/bin/grove` |
| `opencode` (OpenCode) | `.opencode/skills/grove/SKILL.md` | `.opencode/agents/grove-<method>-<role>.md`<br>`.opencode/agents/grove-waiter.md` | `opencode.json` + `.opencode/plugins/grove-guard.js` (`tool.execute.before`) |

### `/grove` Skill 的职责

`/grove` 刻意保持极简，不让主会话记任务表、读业务代码：
1. **算法发现、准备和确认**。用户询问可用算法或未指定方法时，无参调用 `grove_prepare()` 列出方法目录与选型建议。先查项目状态；续行使用原运行 ID。新建时调用 `grove_prepare(method)`，合并询问缺项，列出完整配置，标明推断值和迁移值。用户明确确认后才探测角色、保存配置并调用 `grove_start(confirmed=true)`。
2. **无状态事件驱动派发循环**：每次被后台子代理完成通知唤醒时，调用一次 `grove_next(run_id, exited=[...])`：
   - 有 `headline` 则原样输出单行里程碑（无则保持静默）；
   - 将返回的 `dispatch` 工单全部以**后台子代理**并发派发（仅传两行工单路径提示词 `grove-work-order: <order_path>`）；
   - 若 `spawn_waiter == true`，后台启动 `grove-waiter` 阻塞监听 `grove_wait`；
   - 遇到 `finished` 输出归档摘要与 `apply_command` 落地指引结束；遇到 `attention` 暂停并汇报用户处理。
3. **运行中免打断用户插话**：用户在运行期间发送的任何消息，主会话直接调用 `grove_note(run_id, text)` 落库并立即调一次 `grove_next` 触发响应。
4. **角色自检**。新建前探测第一个原生角色。宿主还未识别时暂停，用户在同一会话发送“继续”后再试。探测通过前不写配置、不领工单。

---

## CLI 与 MCP 2.x 原子工具对照

MCP 严格保持 **9 个原子工具**，与 CLI 共享核心操作。MCP 新建运行需要显式传入 `confirmed=true`，缺少确认返回 `confirmation_required`。该标记由主会话根据用户回复填写。手动执行 `grove start` 和按 ID 续行沿用原接口。

| MCP 工具名 | 对应 CLI 命令 | 调用方 | 核心作用 |
|---|---|---|---|
| `grove_prepare` | `grove prepare [method]` | 主会话 / 用户 | 无参时只读列出内置与项目本地方法目录及选型建议；传方法名时编译角色并返回输入定义与当前配置 |
| `grove_start` | `grove start [run_id]` | 主会话 / 用户 | 把方法的角色文件刷新进项目，创建新运行或恢复中断的运行，自启动独立只读 Web 看板；项目里已有未结束的运行时拒绝新建 |
| `grove_next` | `grove next [--run-id ID] [--exited ...]` | 主会话 | 执行 `Reconcile → Deliver → Launch` 三阶段事务，返回待派发工单与状态推进结果 |
| `grove_done` | `grove done --run-id ID --task-id T --dispatch N` | 业务子代理 | 校验交付物、活跃子作业与代码快照后原子交单（不合法交单将带精确错误码打回） |
| `grove_wait` | `grove wait --run-id ID [--seconds 300]` | `grove-waiter` | 长轮询阻塞等待任意后台脚本完成或子代理交单（未终态时强制携带 `must_continue: true`） |
| `grove_watch` | `grove watch --run-id ID --task-id T -- <cmd...>` | 业务子代理 | 启动或按字节游标续接托管子进程，支持 `--until-regex`、`--fail-regex`、`--idle-timeout`、`--kill` |
| `grove_note` | `grove note --run-id ID "<text>"` | 主会话 / 用户 | 向正在运行的实验非阻塞注入自然语言指导或候选干预指令 |
| `grove_status` | `grove status [run_id]` | 任意端 | 查询当前运行进度、活跃任务、资源租约、四维计时快照与最优产物 `apply_command` |
| `grove_control` | `grove control --run-id ID --action stop [--jobs kill\|wait]` | 用户 | 安全停止运行（默认 `kill` 立即终止后台进程组并释放资源锁；显式 `wait` 时等待在途作业排空） |
| — | `grove install [--host HOST] [--scope user\|project] [--method M]` | 用户 | 安装宿主 Skill、MCP 配置、权限白名单与 `PreToolUse` Hook（Claude Code 默认用户级，其余宿主项目级） |
| — | `grove serve [--host 127.0.0.1] [--port PORT]` | 用户 | 启动独立只读多项目 Web 实时看板（加 `--mcp` 时运行 stdio MCP 服务） |
| — | `grove apply [run_id] [task_id] [--in-place] [--force] [--branch B] [--checkout] [--patch-out P]` | 用户 | 多态产物落地：支持缺省使用最近运行的 `Finish.task_id`、候选别名、单文件交付物写回与 `refs/grove/*` Git 分支/补丁导出 |
| — | `grove doctor [--json]` | 用户 | 执行运行环境、Git Worktree、SQLite WAL 与预置方法完整性诊断 |

---

## Web 实时看板与 ChartKit 可视化

Grove Web 服务严格遵循**只读、极简、高信噪比**规范（详见 [`docs/web/`](docs/web/)）。页面上没有小字备注：标题、图例和图上的记号把每张图说清楚，正文 14 px，最小的字 12 px，两套主题里当文字用的颜色都不低于 4.5:1。
- **主页**：所有项目的运行在一张表里（状态、方法与目标、进展、当前最佳、更新时间），按状态筛、搜索、点表头排序、导出 CSV；勾选两到四次运行可以并排对比。
- **三栏骨架**：左侧多项目运行导航栏、中间核心工作区、右侧滑出式任务检视器（Task Inspector，直达 `order.md` 工单、交付物、日志尾部以及 Unified / Side-by-Side / 全文代码 Diff）。工单、子代理的会话和作业日志点开后进阅读视图，占满中间一列；自动刷新只在数据有变化时重画，并保留滚动位置。
- **页面状态在地址栏里**：打开的任务、阅读视图、筛选、排序、缩放都写进 URL，刷新和前进后退不丢；连接断了页面会说。
- **通用件用成熟库**：增量渲染 morphdom、语法高亮 highlight.js（文件算哪种语言，问它自己的注册表）、工单和代理正文的 Markdown 用 markdown-it 加 DOMPurify、图标 Lucide（图标表由 `tools/gen_icons.py` 从官方包生成），浏览器构建放在 `src/grove/web/static/vendor/`，与发布的文件逐字节一致（版本与许可证见其中的 `LICENSES.md`），离线归档一并内嵌；绘图仍是 Grove 自己的 Python ChartKit。
- **看板怎么验**：除了布局门禁（每个页面状态下还查没有两个元素同 `data-key`、主页筛选后表格里只剩筛出来的行、勾选后勾在框上），每个 `/api` 应答的每个字段都换成注入串走遍全部视图（`tests/test_web_injection.py`）；页面脚本有一致性检查和 Node 单元测试（`tests/test_web_front_end.py`、`tests/front_end/`）。做法和通过线在 [`docs/web/pages.md`](docs/web/pages.md) 第八节。
- **五标签职责分离**：
  - `总览`：两屏以内直接回答研究者最关心的 5 个问题（跑的什么、当前最佳、本轮变化、下一步是什么、有无异常）；
  - `流程`：方法发布的演化谱系图（`lineage`）或有向状态步骤图（`steps`），点击节点直接联动右侧代码检视器；
  - `图表`：纯 Python ChartKit 渲染的全部方法指标面板；
  - `表格`：底座公共任务表 + 方法自定义排行榜（等宽对齐数字、真负号 `U+2212`、前二名徽章）；
  - `记录`：可按事件类别过滤的完整事件流、终态总结与配置快照。
- **全 13 类原生防碰撞面板（`PANEL_TYPES`）**：`stats`、`progress`（支持断轴 `//`、置信带、失败 `×` 标记）、`lineage`、`steps`、`bars`、`scatter`（支持 2D Pareto 阶梯前沿与约束线）、`stems`、`grouped`、`tradeoff`、`deviation`、`slope`、`table`、`markdown`。所有面板均经过 `PanelValidator` 校验（坏面板仅降级提示，绝不崩溃页面）与离线单文件 `run-page.html` 归档导出。

---

## 开发自定义 Method 插件

新建一个自定义算法无需修改 Grove 核心任何一行代码。Grove 按以下优先级自动发现方法包：
1. `grove.yml` 中显式指定的相对/绝对目录路径；
2. 用户项目本地的 `<project_dir>/methods/<method_name>/`；
3. Grove 内置的 `methods/<method_name>/`。

### 1. 标准目录结构

```text
methods/my_method/
├── method.yml          # 方法元数据、输入参数 Schema 与环境变量模板
├── flow.py             # 纯状态机入口（继承 grove.api.Method）
└── agents/
    └── solver.md       # 宿主中立的子代理角色定义（YAML Frontmatter + Markdown 正文）
```

### 2. 编写 `method.yml`

```yaml
name: my_method
spec: "3.2"
description: "简洁自定义的迭代代码优化方法"
when_to_use:
  - "快速自定义实验循环、教学示例或自定义多步流水线"
constraints:
  - "工作树模式需 Git 仓库"
recommended_max_parallel: "1"
entry: flow.py:MyMethod
notes: accept                 # accept: 接收运行时 grove_note | reject: 拒绝插话
agents: agents/*.md

inputs:
  goal:
    type: string
    ask: "请描述你的优化目标"   # 缺失时提问，已有值也要随最终方案确认
  evaluator:
    type: array
    ask: "请输入评测命令参数数组（例如 [\"$GROVE_PYTHON\", \"eval.py\", \"--out\", \"$OUTPUT_JSON\"]）"
  max_rounds:
    type: integer
    default: 5
  score_key:
    type: string
    default: "score"
```

### 3. 编写纯状态机 `flow.py`（仅导入标准库与 `grove.api`）

```python
from __future__ import annotations

from grove.api import (
    Action,
    ContextProtocol,
    Finish,
    Method,
    Note,
    Started,
    Task,
    TaskDone,
    TaskFailed,
)


class MyMethod(Method):
    def on_event(self, ctx: ContextProtocol, event: object) -> list[Action]:
        s = ctx.state

        if isinstance(event, Started):
            s.update({"round": 0, "best_score": None, "best_task": None, "notes": []})
            return [self._make_agent_task(ctx, round_idx=0)]

        if isinstance(event, Note):
            s["notes"].append(event.text)
            return []

        if isinstance(event, TaskDone) and event.task.name == "propose":
            # 代码任务在独立 Git Worktree 完成后，在同一快照上派发客观评测脚本
            return [
                Task(
                    kind="script",
                    name="evaluate",
                    argv=list(ctx.inputs["evaluator"]),
                    cwd=f"task:{event.task.id}",
                    meta={"code_task": event.task.id, "round": s["round"]},
                )
            ]

        if isinstance(event, (TaskDone, TaskFailed)) and event.task.name == "evaluate":
            score_key = ctx.inputs["score_key"]
            val = event.output_json.get(score_key) if isinstance(event, TaskDone) else None
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                if s["best_score"] is None or float(val) > s["best_score"]:
                    s["best_score"] = float(val)
                    s["best_task"] = event.task.meta["code_task"]
                    ctx.headline(f"New best {score_key}={s['best_score']:.4f} (task {s['best_task']})", notify=True)

            s["round"] += 1
            self._publish_panels(ctx)
            if s["round"] >= ctx.inputs["max_rounds"]:
                return [
                    Finish(
                        "completed",
                        summary=f"Finished {s['round']} rounds, best={s['best_score']}",
                        task_id=s["best_task"],
                    )
                ]
            return [self._make_agent_task(ctx, round_idx=s["round"])]

        return []

    def _make_agent_task(self, ctx: ContextProtocol, *, round_idx: int) -> Task:
        base_ref = f"task:{ctx.state['best_task']}" if ctx.state.get("best_task") else "HEAD"
        notes_md = "\n".join(f"- {n}" for n in ctx.state.get("notes", [])) or "（无）"
        return Task(
            kind="agent",
            name="propose",
            role="solver",
            workdir={"from": base_ref},
            deliverables=["plan.json"],
            brief=(
                f"## 优化目标\n{ctx.inputs['goal']}\n\n"
                f"- 当前轮次：{round_idx}\n"
                f"- 当前最佳得分：{ctx.state.get('best_score')}\n"
                f"- 用户附加指导：\n{notes_md}\n"
            ),
        )

    def _publish_panels(self, ctx: ContextProtocol) -> None:
        best = ctx.state["best_score"]
        ctx.publish(
            [
                {
                    "id": "my-stats",
                    "type": "stats",
                    "title": "核心指标",
                    "data": {
                        "items": [
                            {
                                "id": "best",
                                "label": "当前最佳",
                                "value": f"{best:.4f}" if best is not None else "—",
                                "role": "primary",
                                "pin": True,
                            },
                            {
                                "id": "round",
                                "label": "已完成轮次",
                                "value": f"{ctx.state['round']}/{ctx.inputs['max_rounds']}",
                                "pin": True,
                            },
                        ]
                    },
                }
            ]
        )
```

### 4. 编写宿主中立角色 `agents/solver.md`

```markdown
---
name: solver
description: 在隔离工作树中改进目标代码并输出变更说明
tools: [read, write, edit, bash, glob, grep]
---

请先完整阅读工单文件 `order.md` 中的优化目标与上下文：
1. 在 `order.md` 指定的工作目录中完成代码修改并做快速自检；
2. 将本次改动思路写入 `order.md` 所列任务交付物路径 `plan.json`；
3. 结束回复前必须调用 `grove_done` 提交工单。
```

在 `grove.yml` 中设置 `method: my_method` 就能通过 `/grove` 启动：`grove_prepare` 会把这个方法的角色编译为 `grove-my_method-solver`，不需要重新安装。用的是项目级安装、想一次装好，可以再跑一次 `grove install --method my_method`。

> **方法开发规范铁律**：
> 1. `methods/<name>/*.py` **严禁**导入 `grove.runtime`、`grove.plot` 等内部包（仅允许标准库 + `grove.api`）；
> 2. `on_event` 内**严禁**读写磁盘、启动子进程、读取系统挂钟 `time.time()` 或使用全局 `random`（随机数一律使用 `ctx.rng`）；
> 3. 交付物文件名不得以 `report`、`summary`、`findings`、`analysis` 开头（防止与框架系统归档文件冲突）；
> 4. 面板数据结构参考 [`docs/web/panel-contract.md`](docs/web/panel-contract.md)。

---

## 配置参考（`grove.yml`）

```yaml
method: nas_agent                     # 内置方法名，或自定义方法目录路径

run:
  max_parallel: 4                     # 同时并发运行的最大任务数（agent + script）
  seed: 2026                          # 确定性随机种子（驱动 ctx.rng）
  resources:                          # 可选：跨任务互斥资源令牌池与动态端口池
    gpu:
      tokens: ["0", "1"]
      env:
        CUDA_VISIBLE_DEVICES: "{token}"
    port:
      port_range: [29500, 29599]
      env:
        MASTER_PORT: "{token}"
  workspace:                          # 可选：Git Worktree 挂载与双层防作弊策略
    mounts: ["data/dataset.json"]     # 只读软链挂载大文件/数据集（提交快照前自动解绑）
    protected_paths: ["scripts/probe.py", "scripts/train.py"]
    hidden_paths: ["data/private_test.json"]
    python_editable_redirect: true    # 自动注入 sitecustomize.py 将 editable 包重定向至当前 Worktree
    env:
      OMP_NUM_THREADS: "4"
  budget:                             # 可选：全局硬预算上限
    walltime: 6h
    active_time: 4h
    tasks: 120

inputs:                               # 透传给 method.yml 声明并做强类型校验的方法参数
  goal: "在参数量 <= 25,000 约束下最大化验证集准确率"
```

---

## 仓库结构与测试验证

```text
Grove/
├── pyproject.toml                    # 包定义、CLI 入口与 Ruff 复杂度门禁 (C901/PLR0911/PLR0912/PLR0915)
├── setup.py                          # setuptools 打包发现（把 methods/ 随轮子装为 grove.builtin_methods.*）
├── package.json / eslint.config.mjs  # 前端看板脚本 ESLint / Prettier 门禁（运行期零 Node 依赖）
├── src/grove/
│   ├── spec.py                       # 全局冻结常量、枚举、13 类面板与语义令牌表
│   ├── api.py / _api_checks.py       # 方法插件唯一允许导入的公共 SDK 及边界校验
│   ├── cli.py / _cli_args.py / _cli_handlers.py  # 13 个 CLI 子命令参数解析与执行器
│   ├── mcp.py                        # MCP 2.x Server (9 个原子工具)
│   ├── doctor.py                     # 运行环境、宿主配置与方法完整性自检器
│   ├── runtime/                      # 原子运行时内核 (_wiring / run & _engine_* / store & _store_* / loader & _loader_* / schedule & _schedule_done / jobs* & jobrun & _jobrun_stream / watch / resources / budget / workspace & _workspace_* / guard & _guard_*)
│   ├── host/                         # 四大宿主适配器 (base / registry / claude / cac / codex / opencode / hooks / transcripts / templates)
│   ├── plot/                         # PanelValidator (_validate_shapes)、markdown-it-py 渲染器与 22 模块防碰撞 SVG ChartKit (charts/)
│   └── web/                          # 12 模块只读多项目 HTTP 看板服务端、离线归档导出器与 static/js/ 22 个视图脚本
├── methods/                          # 6 个内置方法 (evoresearch, evotrias, genesis_nas, greedy, mcts, nas_agent；每包按 flow/prompts/panels/state 等职责拆分)
├── examples/                         # 5 套最小可运行示例工程 (number-guessing, number-guessing-git, greedy, mcts, nas-agent)
├── docs/
│   ├── spec/                         # 核心规范 (grove-v3.md, methods.md)
│   ├── web/                          # Web 架构、绘图风格与 13 类面板契约 (pages.md, chart-style.md, panel-contract.md)
│   ├── architecture/                 # 总体架构与阶段验收门禁 (master-plan.md)
│   └── status/                       # 变更日志与阶段交接/验收记录 (CHANGELOG.md 等)
└── tests/                            # 分层与领域边界、并发、双层防作弊、4 方法、Node 前端单测及 Playwright DOM 几何测试
```

运行全量测试套件（使用临时隔离的 `GROVE_HOME` 防止污染本地 `~/.grove`）：

```bash
GROVE_HOME=/tmp/grove-test python3 -m pytest -v
```
