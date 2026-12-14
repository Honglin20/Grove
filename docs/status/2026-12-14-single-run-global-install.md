# 单项目单方法 + 用户级安装：方案、缺陷与未完成事项

- **日期**：2026-12-14
- **分支**：`fix/single-run-global-install`（基于 `main`）
- **状态**：进行中。运行时、安装、打包、文档四个工作包已提交；Windows 上的完整回归有了准确的失败清单（第 6 节），测试侧的修改正在做；隔离环境验证做了一部分，真机验证里不需要登录的部分做完了（第 4 节）；需要真实会话的部分卡在这台机器的 Claude Code 没有登录（第 7 节）。
- **结论**：这一版还不能当作可用版本发布。原因见第 5 节（产品缺陷）和第 7 节（没做完的验证）。

---

## 1. 方案

2026-12-14 的评审确认了四类问题：单个运行内部的并发缺陷、守卫 Hook 的成本与绑定、只有项目级安装、`pip install grove` 不带内置方法。多方法并发会让 agents 目录、租约和守卫互相干扰，与其为此设计共享机制，不如限定场景。采用的方案（取舍记在 [ADR-0001](../architecture/adr-0001-single-active-run-and-user-level-install.md)）：

1. **一个项目同一时间只跑一个方法。** `grove_start` 发现有未结束的运行就拒绝，返回那个运行的 `run_id` 和状态（`active_run_exists`）。多方法并发、载体 agent 不做。
2. **不变的部分只装一次（用户级）。** skill、waiter agent、MCP 服务条目、权限、PreToolUse Hook 写在 `~/.claude` 下，不带任何项目路径，靠 `CLAUDE_PROJECT_DIR` 定位项目；收据在 `$GROVE_HOME/install.json`。`grove install --scope project` 保留原来的项目级行为。用户级只对 Claude Code 实现；CAC 的用户级目录布局没有核实过，暂不提供，和 Codex、OpenCode 一样只有项目级。
3. **方法自己的 agents 不属于安装。** 每次 `grove_start`（含续行）把当前方法的角色编译到 `<项目>/.claude/agents/`，内容相同不重写，上一个方法留下、记录在 `.grove/agents.json` 里的角色文件删掉。
4. **会话自检。** 返回里 `agents_refreshed` 为真时，`/grove` 先用一个不调用工具的探针确认新角色能派发，再派第一个任务；失败则提示重开会话后发“继续”。这一条是为了兼容 CAC 这类不会主动重读 agents 目录的宿主。
5. **并发缺陷与方案无关，一并修。** 每个运行一把锁、条件更新、认领进事务、先写作业行再起进程、`.grove/guard.on` 哨兵。

不在范围：载体 agent、多方法并发、项目级共享租约、`SubagentStart`/`SubagentStop` Hook、CP5 发布门禁，以及 spec §九 的已知偏差。

---

## 2. 问题清单与状态

### A. 运行时（单个运行内部）

| # | 问题 | 状态 |
|---|---|---|
| A1 | 同一事件被交付两次（评审实测 10 次中 4 次） | 已修，`8639d06` |
| A2 | 同一脚本任务起 2–3 个进程；先起进程后写作业行 | 已修，`8639d06` |
| A3 | 并发 `grove_next` 认领抛 IntegrityError | 已修，`8639d06` |
| A4 | 看守每 50 ms 跑一次完整推进并重写注册表 | 已修，`8639d06` |
| A5 | 续行不把在飞的 agent 任务放回 ready | 已修，`8639d06` |
| A6 | 请求未声明的资源池后，之后每次推进都抛错 | 已修，`8639d06` |
| A7 | Finish/Attention 与 Task 混排时不拒绝 | 已修，`8639d06` |
| A8 | 看板 URL 可能指向别的运行 | 已修，`8639d06` |
| A9 | Web 服务冷启动无互斥 | 已修，`8639d06` |
| A10 | 同项目可同时开多个运行 | 已修，`8639d06`；结构化拒绝在 `6144c9e` |

### B. 守卫与 Hook

| # | 问题 | 状态 |
|---|---|---|
| B1 | `hook_bindings.json` 整份读改写，并发丢绑定；只增不删 | 已修，`6144c9e`（每个 agent 一个文件 `.grove/bindings/<sha256>.json`，任务结束时删除） |
| B2 | 每次工具调用的 Hook 开销（评审测得约 654 ms） | 部分。没有活跃运行时 18 ms 放行；有活跃运行时与原来持平，见第 5 节第 1 条 |
| B3 | SessionStart/Stop 两个 Hook 是空操作 | 已修，`6144c9e`（不再安装，旧条目在重装时移除） |
| B4 | 未绑定的调用方和未知工具直接放行 | 不修。主会话必须放行；静态 agent 的工具集由宿主限制。已写进 spec §5.5 和 §九 |

### C. 安装与启动

| # | 问题 | 状态 |
|---|---|---|
| C1 | 只有项目级安装 | 已修，`6144c9e`。用户级只有 Claude Code；CAC 的布局没有核实，不提供 |
| C2 | MCP 配置和 Hook 命令写死项目绝对路径 | 已修，`6144c9e` |
| C3 | 写入 spec 没有的 `enableAllProjectMcpServers` | 已修，`6144c9e` |
| C4 | `.bak` 每次重装被覆盖成已改过的版本 | 已修，`6144c9e` |
| C5 | `.git/info/exclude` 排除整个 `/.claude/` | 已修，`6144c9e`（只排 Grove 写的文件）；每次启动补排除项在 `f51c43d` |
| C6 | 方法的 agents 每次启动重写，旧方法的不清理 | 已修，`6144c9e` |
| C7 | 缺输入的报错在 MCP 边界被压成字符串 | 已修，`6144c9e` |
| C8 | `max_parallel` 默认 1，方法的并发被静默压住 | 已修，`6144c9e`（启动时返回一句提示） |
| C9 | doctor 只认项目级收据 | 已修，`6144c9e` |

### D. 打包与测试

| # | 问题 | 状态 |
|---|---|---|
| D1 | `pip install grove` 不带内置方法 | 已修，`3839f10`（装成 `grove.builtin_methods.<name>`） |
| D2 | `pytest` 开箱收集失败（playwright 硬导入） | 已修，`49a1e62` |
| D3 | Chrome 路径写死 `/usr/bin/google-chrome` | 已修，`49a1e62`（`GROVE_TEST_CHROME` 或自动探测）。`tests/test_web_server.py` 里还有一个用例的跳过条件写死了这个路径，待改（第 6 节） |
| D4 | Windows 上测试不绿 | 进行中，见第 6 节 |

---

## 3. 提交

| 提交 | 内容 |
|---|---|
| `8639d06` | 运行时并发与状态转换（A1–A10）；Windows 上 `os.replace` 被占用导致作业包装进程静默死亡 |
| `bca649f` | 第二层守卫经 `git hash-object` 校验（`core.autocrlf=true` 下把未改动的文件判成篡改） |
| `6144c9e` | 用户级安装、启动时刷新方法 agents、会话自检、Hook 哨兵、绑定分片、结构化缺输入、doctor、SKILL.md |
| `3839f10` | 内置方法打进 wheel；`setup.py`、`MANIFEST.in` |
| `f51c43d` | 每次启动和续行把 `/.grove/` 与角色文件加进 `.git/info/exclude`（`6144c9e` 引入的回退） |
| `d9e2edd` | 作业包装进程优先加载正在运行的 Grove；`gate_node.sh` 选可用的解释器并支持 `GROVE_PYTHON`；Windows 端口探测；`*.sh` 保持 LF |
| `49a1e62` | 测试在 Windows 上能跑：按用例停看板进程、YAML 里安全的解释器路径、shim 经 Git Bash、回放比较不看分隔符、Playwright 与 Chrome 的探测 |
| `7fe438a` | Windows 上起的子进程一律带 `CREATE_NO_WINDOW`（脚本任务不再弹终端窗口） |
| `7e33a81` | 监视方终止的作业，退出文件记监视方的原因；短宽限期不再先发一次不带 `/F` 的 `taskkill` |
| `494aaa4` | 已经跟踪了 `.grove/` 的仓库也能启动运行 |
| `5ee74de` | spec 升到 3.2，ADR-0001，README 的安装说明，`SPEC_VERSION = "3.2"` |

---

## 4. 已做的验证

- **并发**：`tests/test_concurrency_safety.py` 的 18 个用例覆盖 A1–A3、A5–A7、A10、A4 里的“空闲的状态查询不再改写注册表”，以及“写了作业行还没起进程就崩溃”的对账。A8、A9 没有专门的用例。
- **评审用的复现脚本**（在 `5ee74de` 上重跑，每个场景 8 次）：A 场景（看守轮询推进时先后两次 `grove_done`）两种延迟各 0 次重复交付，评审时是 10 次里 4 次；B 场景（两个 `grove_next` 并发认领）0 次异常，评审时 5 次里 5 次；C 场景（`grove_done` 与推进并发）0 次多起进程，评审时 5 次里 5 次。另两个脚本：两个线程轮询心跳时作业正常结束；真实 `grove_watch` 循环下的 4 秒作业 3/3 正常结束（评审时 150 秒的作业 2/2 被判丢失）。
- **作业包装进程**：Windows 上 `os.replace` 在另一个进程打开目标文件时失败。未修时，真实 `grove_watch` 循环下一个 150 秒的作业 2/2 在 0.2 秒内被判丢失；修后 3/3 跑完。
- **守卫**：`core.autocrlf=true` 下，一个未改动 commit 的新 checkout 修前被判篡改（2 个文件），修后通过。
- **弹窗**：一个探针作业在修复前报告有可见的控制台窗口，修复后没有（`test_job_script_gets_no_console_window`）。
- **中止耗时**（本机，8 次）：从开始监听到返回 0.77–0.97 秒，其中脚本自己先跑了约 0.2 秒；去掉多余的一次 `taskkill` 之前是 1.30–1.47 秒。
- **Hook 计时**（本机，每种 12 次，`6144c9e` 时测的，最终提交上还要复测）：原布局 172–180 ms；新布局没有活跃运行 18 ms（负载高时一次测到 33 ms）；有活跃运行、主会话调用 147–190 ms。
- **打包**：wheel 和 sdist 构建通过；从 sdist 重建的 wheel 与直接构建的 89 个成员逐字节一致；仓库之外的新 venv 从 `site-packages` 解析到 5 个方法，greedy 在猜数示例上跑到 `budget_spent`；可编辑安装仍从 checkout 解析方法。最终提交上还要重建一次。
- **真机，不需要登录的部分**（2026-12-14，`3afd246`；先备份 `~/.claude.json` 和 `~/.claude/settings.json`，做完后还原并核对 SHA-256）：在真实家目录执行 `grove install --host claude`。`settings.json` 原有 5 个键不变，多了 `permissions.allow` 和一条 `PreToolUse`；`.claude.json` 原有 34 个键逐个相同，多了 `mcpServers.grove`；安装前就存在的两个 `.bak` 没动。按装进去的条目原样驱动（MCP 条目不带 `--project-dir`，工作目录也不在项目里）：MCP 服务从 `CLAUDE_PROJECT_DIR` 找到项目，`grove_start` 把 4 个角色文件刷新进项目，第二次启动返回 `active_run_exists`。Hook 命令：没有运行时 15–31 ms 放行（12 次）；有运行、未绑定的调用方 109–172 ms 放行（8 次）；子代理第一次读 `order.md` 完成绑定；写项目根目录、写 `grove.db`、读 `hidden_paths`、读别的运行目录、用 Bash 看隐藏文件都被拒绝；写自己的任务目录放行。`grove doctor` 没有错误。共 30 项检查。**这些调用是脚本模拟的**：Hook 输入里的 `agent_id` 是按代码的约定填的，真实会话的输入里是不是这个字段还没有验证。
- **测试数量**（本机，Windows）：

| 时点 | 失败 | 通过 | 错误 | 说明 |
|---|---|---|---|---|
| `main` | 37 | 220 | 9 | UI 模块收集失败 |
| `8639d06` 之后 | 33 | 242 | 9 | |
| `3839f10` 之后 | 30 | 277 | 9 | 1 个跳过，UI 模块未跑 |
| `7fe438a` | 17 | 292 | 9 | 1 个跳过，不含 UI 模块。完整的一轮，由测试会话跑出并逐条分类 |
| `7fe438a`，UI 模块 | 0 | 11 | 0 | Windows 上第一次跑 |

---

## 5. 当前缺陷（产品，未修）

1. **有活跃运行时 Hook 与原来持平**，约 150–190 ms，主要是 Python 启动和标准库导入；没有运行时的 18 ms 放行不受影响。
2. **Windows 上中止一个作业要 0.6–0.8 秒。** `taskkill` 单次 0.3–0.6 秒。已经去掉了不起作用的那一次调用（`7e33a81`）；再往下要换掉 `taskkill`，这次不做，记为已知偏差（spec §九第 6 条）。
3. **方法状态里的路径是混合分隔符**（如 `...\tasks\t-0001/solution.py`）。能用，但会进状态、面板和提交信息。
4. **`examples/*/grove.yml` 写的是 `python3`**，在 Windows 上通常只是微软商店的别名，示例不能原样运行。测试里已换成当前解释器，示例没动。
5. **只有 Claude Code 的目录布局有单元测试。** Codex、OpenCode 没有真机验证；CAC 只有项目级。
6. **SKILL.md 的会话自检没有在真实 Claude Code 里验证。**
7. **看板进程没有停止命令。** 它是按 `GROVE_HOME` 复用的后台进程，只能手动结束。

已经不在这张表里的：Windows 上每个脚本任务弹出终端窗口（`7fe438a`）；动态 abort 的原因记成 `exit`（`7e33a81`）；PEP 660 重定向“在子进程里不生效”（查清是测试的前提不成立：venv 里 user-site 不生效，见第 6 节）。

---

## 6. 测试：Windows 上的现状

`7fe438a` 上完整一轮的结果是 17 个失败、9 个错误，单独重跑全部复现，没有顺序相关或不稳定的用例。逐类去向：

| 类别 | 数量 | 去向 |
|---|---|---|
| 没有符号链接权限（`WinError 1314`） | 14（9 个错误 + 5 个失败） | 改测试：创建不了符号链接就跳过 |
| `test_proc_watch`：子进程在 Windows 上输出 CRLF，测试按 LF 算游标 | 2 | 改测试 |
| `test_proc_watch`：用了 `os.getpgrp()` 或读 `/proc`，只能在 POSIX 跑 | 2 | 改测试：Windows 上跳过或换等价写法 |
| `test_proc_watch`：abort 的 300 ms 阈值 | 1 | 改测试：Windows 上按平台给阈值（实测 0.77–0.97 秒） |
| `test_proc_watch`：动态 abort 的原因记成 `exit` | 1 | 产品缺陷，已修 `7e33a81` |
| mcts 工作树测试断言 `git status` 为空 | 1 | 改测试：运行前后一致（项目级安装后 `.claude/` 和 `.mcp.json` 按设计保持可见） |
| 守卫的 exec 位用例 | 1 | 改测试：exec 位断言只在 POSIX 上做（产品在 Windows 上有意跳过这项检查） |
| `test_cp0_contracts`：父路径是文件时的异常类型 | 1 | 改测试：Windows 报 `FileNotFoundError`，POSIX 报 `NotADirectoryError`，按 `OSError` 收 |
| 架构扫描器（测试自带的）返回反斜杠路径 | 1 | 改测试：`as_posix()` |
| `WORK_WORKSPACE` 是混合分隔符 | 1 | 改测试：比较前统一分隔符 |
| PEP 660 重定向 | 1 | 改测试：venv 里 `site.ENABLE_USER_SITE` 为假，伪造的 user-site 里的 `.pth` 不会被处理，控制组的前提不成立 |
| Web UI 模块 | 0 | 首跑 11 个全过 |

另外：`tests/test_web_server.py:788` 的一个 Chrome 用例因为跳过条件写死了 `/usr/bin/google-chrome` 被跳过，这台机器上 Chrome 和 Playwright 都可用。改用探测函数后这个用例还没有跑过。

---

## 7. 未完成的事项（按顺序）

1. 第 6 节的“改测试”各项，由测试会话做；改完评审、提交，再跑一次完整回归（含浏览器模块）。
2. 最终提交上复测：Hook 计时；用最终提交构建 wheel，在仓库外的新 venv 里再跑一遍。
3. 真机会话（需要 Claude Code 登录）。这台机器上默认配置没有登录，`claude -p` 返回 `Not logged in`；`~/.claude/` 下几份带后缀的配置走的是第三方供应商，用哪一份要发起人来定。要做的是：备份后重新 `grove install`，在临时项目里开真实会话，确认 `/grove` 启动后刷新进去的角色在当前会话里能直接派发（会话自检）；子代理的 Hook 输入里带不带 `agent_id`、绑定是否成立；后台子代理结束后主会话能否被唤醒；并行子代理加后台脚本跑完后数据库里没有重复任务；第二个会话新建运行被拒。做完还原。
   没有登录就无法验证的一点：安装写进白名单的 `Agent(grove-*)` 在 Claude Code 2.1.333 上是否匹配。这个版本里模型看到的子代理工具叫 `Task`，官方文档里规则的写法是 `Agent(<name>)`。对不上的话，派发子代理时会要授权。
4. 最终报告：按第 2 节的编号逐项对应。
5. 推送：`6095e2a` 之后的提交都还只在本地，推之前要确认。

---

## 8. 需要决定的事

这次先按括号里的方式处理了，不同意可以改：

- **动态 abort 的原因**（监视方终止的作业，退出文件记监视方的原因，`7e33a81`）。这改变了回执的来源：以前只有包装进程写。
- **abort 耗时**（继续用 `taskkill`，记为已知偏差）。要更快就得换成 Job Object 或直接枚举终止进程树。
- **分隔符约定**（产品保持系统原生分隔符，测试比较前统一）。要把 `{{ work.dir }}` 这类模板渲染统一成 `/`，是产品改动。

还没定：

- **示例里的 `python3`**：保持 Unix 约定，还是支持一个占位符，替成运行 Grove 的解释器。
- **版本号**：包版本 0.3.1 是否随 spec 3.2 一起升。
- **符号链接用例**：在没权限的机器上跳过，意味着这台 Windows 上第一层守卫的 9 个用例、第二层守卫的 4 个符号链接场景没有覆盖。

---

## 9. 已知偏差（本次不修）

清单和数字在 spec §九：`mounts` 没有物理只读；Bash 越界判定是启发式的；第二层守卫只覆盖带工作树的脚本任务，没有“还原后继续计分”；`deliverable_missing` 的自动补派没有实现（已有等价机制：`grove_done` 当场校验，退出后回收重派 2 次）；Windows 上整棵进程树的回收只用 `taskkill /T`，`starting` 超时后没有“再起一次”；预算耗尽后在飞的 agent 不结算；没有卸载命令；界面的四处小问题（lineage 的兜底标题、图例位置、主页的 pin 靠关键词猜测、归档里“看全部”只显示 40 行）；一个项目一个方法。

---

## 10. 在 Windows 上跑测试要知道的

- 长路径没有开启时，要给 pytest 一个短的 `--basetemp`（放在 `%TEMP%` 下）。
- 没有符号链接权限时，第 6 节那 14 个用例在改完之前会失败或报错，是预期现象。
- `python3` 通常是微软商店的别名；系统级 `core.autocrlf=true`。
- 从 checkout 开发时用 `pip install -e .`。否则任务环境覆盖了 `PYTHONPATH` 的子进程可能导入到另一份已安装的 Grove。
- 测试起的看板进程（`grove serve`）在用例结束时停掉，会话结束时有兜底清理。
- Web UI 模块需要 Playwright 和 Chrome；Chrome 不在常见位置时用 `GROVE_TEST_CHROME` 指定。
