# 单项目单方法 + 用户级安装：方案、缺陷与未完成事项

- **日期**：2026-12-14
- **分支**：`fix/single-run-global-install`（基于 `main`）
- **状态**：进行中。运行时、安装、打包三个工作包已提交；“Windows 上测试修到绿”做到一半；文档和验证还没开始。
- **结论**：这一版还不能当作可用版本发布。原因见第 5 节（产品缺陷）和第 6 节（测试未修完）。

---

## 1. 方案

2026-12-14 的评审确认了四类问题：单个运行内部的并发缺陷、守卫 Hook 的成本与绑定、只有项目级安装、`pip install grove` 不带内置方法。多方法并发会让 agents 目录、租约和守卫互相干扰，与其为此设计共享机制，不如限定场景。采用的方案：

1. **一个项目同一时间只跑一个方法。** `grove_start` 发现有未结束的运行就拒绝，返回那个运行的 `run_id` 和状态（`active_run_exists`）。多方法并发、载体 agent 不做。
2. **不变的部分只装一次（用户级）。** skill、waiter agent、MCP 服务条目、权限、PreToolUse Hook 写在 `~/.claude` 下，不带任何项目路径，靠 `CLAUDE_PROJECT_DIR` 定位项目；收据在 `$GROVE_HOME/install.json`。`grove install --scope project` 保留原来的项目级行为。用户级只对 Claude Code 和 CAC 实现，Codex、OpenCode 仍是项目级。
3. **方法自己的 agents 不属于安装。** 每次 `grove_start`（含续行）把当前方法的角色编译到 `<项目>/.claude/agents/`，内容相同不重写，上一个方法留下、记录在 `.grove/agents.json` 里的角色文件删掉。
4. **会话自检。** 返回里 `agents_refreshed` 为真时，`/grove` 先用一个不调用工具的探针确认新角色能派发，再派第一个任务；失败则提示重开会话后发“继续”。这一条是为了兼容 CAC 这类不会主动重读 agents 目录的宿主。
5. **并发缺陷与方案无关，一并修。** 每个运行一把锁、条件更新、认领进事务、先写作业行再起进程、`.grove/guard.on` 哨兵。

不在范围：载体 agent、多方法并发、项目级共享租约、`SubagentStart`/`SubagentStop` Hook、CP5 发布门禁，以及第 9 节的已知偏差。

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
| B2 | 每次工具调用的 Hook 开销（评审测得约 654 ms） | 部分。没有活跃运行时 18 ms 放行；有活跃运行时与原来持平，见第 5 节第 5 条 |
| B3 | SessionStart/Stop 两个 Hook 是空操作 | 已修，`6144c9e`（不再安装，旧条目在重装时移除） |
| B4 | 未绑定的调用方和未知工具直接放行 | 不修。主会话必须放行；静态 agent 的工具集由宿主限制。写进 spec 的设计限制（文档未更新） |

### C. 安装与启动

| # | 问题 | 状态 |
|---|---|---|
| C1 | 只有项目级安装 | 已修，`6144c9e`。CAC 的用户级目录布局没有真机验证 |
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
| D3 | Chrome 路径写死 `/usr/bin/google-chrome` | 已修，`49a1e62`（`GROVE_TEST_CHROME` 或自动探测） |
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

---

## 4. 已做的验证

- **并发**：`tests/test_concurrency_safety.py` 的 18 个用例覆盖 A1–A3、A5–A7、A10、A4 里的“空闲的状态查询不再改写注册表”，以及“写了作业行还没起进程就崩溃”的对账。A8、A9 没有专门的用例。评审用的三个复现脚本修后还没有重跑。
- **作业包装进程**：Windows 上 `os.replace` 在另一个进程打开目标文件时失败。未修时，真实 `grove_watch` 循环下一个 150 s 的作业 2/2 在 0.2 s 内被判丢失；修后 3/3 跑完。
- **守卫**：`core.autocrlf=true` 下，一个未改动 commit 的新 checkout 修前被判篡改（2 个文件），修后通过。
- **Hook 计时**（本机，每种 12 次）：原布局 172–180 ms；新布局没有活跃运行 18 ms（负载高时一次测到 33 ms）；有活跃运行、主会话调用 147–190 ms。
- **打包**：wheel 和 sdist 构建通过；从 sdist 重建的 wheel 与直接构建的 89 个成员逐字节一致；仓库之外的新 venv 从 `site-packages` 解析到 5 个方法，greedy 在猜数示例上跑到 `budget_spent`；可编辑安装仍从 checkout 解析方法。
- **测试数量**（本机，Windows）：

| 时点 | 失败 | 通过 | 错误 |
|---|---|---|---|
| `main` | 37 | 220 | 9（UI 模块收集失败） |
| `8639d06` 之后 | 33 | 242 | 9 |
| `3839f10` 之后 | 30 | 277 | 9（1 个跳过，UI 模块未跑） |
| `49a1e62` 之后 | 没有完整回归 | | |

最后一行没有完整数字：带这些改动的那一轮全量在 47% 时被中止，当时累计 3 个失败（修复前跑到同一位置是 16 个）。分项结果：greedy、evotrias、nas_agent、prof_opt 四个文件共 101 个用例都已通过（其中 nas_agent 的 2 个是在修掉包装进程的导入路径后重跑通过的）；mcts 没有重跑；不起作业进程的 69 个用例 68 过 1 败（第 6 节的扫描器那条）。

---

## 5. 当前缺陷（产品，未修）

1. **Windows 上每个脚本任务会弹出终端窗口。** 作业包装进程是无控制台启动的，它再启动评测脚本时没有带“不建窗口”的标志（`jobrun.py` 里子进程的 `creationflags`），Windows 就给脚本新开一个控制台；默认终端是 Windows Terminal 时，每个任务一个窗口。包装进程调用 `taskkill` 时同样会闪一个窗口。修法是加 `CREATE_NO_WINDOW`，没改。改好之前不建议在这台机器上跑会起作业的测试。
2. **动态 abort 的原因在 Windows 上记成 `exit`。** 作业启动时没带 abort 规则、由 `grove_watch` 临时传入时，监视方杀掉进程树，包装进程抢先把子进程的退出记成 `exit`；`watch.py` 的 `_override_killed_receipt_reason` 只改写 `killed`。调用方拿到的仍是 `FAIL_MATCHED`，但作业行和任务的失败原因不对。POSIX 上是 `matched_abort`。
3. **abort 的终止耗时。** Windows 上 `taskkill` 单次约 300 ms（实测），abort 路径调两次，约 0.9–1.0 s；`jobrun.py` 的说明写的是 300 ms 内。第一次不带 `/F` 的调用对控制台程序不起作用。
4. **PEP 660 可编辑安装的重定向在子进程里不生效。** `test_pep660_editable_finder_and_pth_redirected_to_worktree_in_subprocess` 在 Windows 上，子进程拿到的是工作树里的模块而不是宿主的。还没定位，可能是产品缺陷。
5. **有活跃运行时 Hook 与原来持平**，约 150–190 ms，主要是 Python 启动和标准库导入；没有运行时的 18 ms 放行不受影响。
6. **方法状态里的路径是混合分隔符**（如 `...\tasks\t-0001/solution.py`）。能用，但会进状态、面板和提交信息。
7. **`examples/*/grove.yml` 写的是 `python3`**，在 Windows 上通常只是微软商店的别名，示例不能原样运行。测试里已换成当前解释器，示例没动。
8. **只有 Claude Code 的目录布局有单元测试。** CAC 的用户级布局没有验证；Codex、OpenCode 没有真机验证。
9. **SKILL.md 的会话自检没有在真实 Claude Code 里验证。**
10. **看板进程没有停止命令。** 它是按 `GROVE_HOME` 复用的后台进程，只能手动结束。

---

## 6. 测试：Windows 上的现状与剩余失败

`3839f10` 之后那次完整运行的 30 个失败加 9 个错误，按去向：

| 类别 | 数量 | 去向 |
|---|---|---|
| 方法测试里的 Windows 路径与 `python3` | 9 | 已修并重跑通过（`49a1e62`） |
| nas_agent 作业丢失（包装进程导入了另一份 Grove） | 上面 9 个里的 2 个，修完路径后暴露 | 已修并重跑通过（`d9e2edd`） |
| prof_opt 的 gate 脚本 | 2 | 已修并重跑通过（`d9e2edd`） |
| 端口探测 | 1 | 已修并重跑通过（`d9e2edd`） |
| Codex/OpenCode 的 shim（Windows 不能直接执行 sh 脚本） | 1 | 已改（`49a1e62`），没有单独重跑 |
| 没有符号链接权限（`WinError 1314`） | 9 个错误 + 5 个失败 | 未处理。计划：创建不了符号链接就跳过 |
| `test_proc_watch` | 6 | 未处理。2 个是子进程在 Windows 上输出 CRLF、测试按字节算游标；2 个用了 `os.getpgrp()` 或读 `/proc`，只能在 POSIX 跑；1 个是 abort 的 300 ms 阈值（第 5 节第 3 条）；1 个是动态 abort 的原因（第 5 节第 2 条） |
| mcts 工作树测试断言 `git status` 为空 | 1 | 未处理。项目级安装后 `.claude/` 和 `.mcp.json` 按设计保持可见，测试要改成“运行前后一致” |
| 守卫的 exec bit 用例 | 1 | 未处理。文件权限位在 Windows 上无法表示，这部分只能在 POSIX 验证 |
| `test_cp0_contracts` 写到“父路径是文件”的位置 | 1 | 未处理。Windows 报 `FileNotFoundError`，测试按 POSIX 的 `NotADirectoryError` 写 |
| 架构扫描器返回反斜杠路径 | 1 | 未处理。要先定输出是否统一成 `/` |
| `WORK_WORKSPACE` 是混合分隔符 | 1 | 未处理。同上 |
| PEP 660 重定向 | 1 | 未处理（第 5 节第 4 条） |
| Web UI 模块 | 未知 | 从没在 Windows 上跑过 |

按这张表，完整回归时预期还剩 26 个失败或错误，另有 UI 模块。

---

## 7. 未完成的事项（按顺序）

1. 修第 5 节第 1 条（弹窗）。之后才能在不打扰的情况下跑全量。
2. 跑完整回归，拿到准确的剩余清单，替换第 6 节的预期数字。
3. 处理第 6 节的剩余失败：符号链接 14 个和 cp0 的 1 个（创建不了就跳过）；exec bit；`test_proc_watch` 的 4 个测试假设；mcts 的断言；扫描器和 `WORK_WORKSPACE` 的分隔符；PEP 660（先定位）。
4. Web UI 模块在 Windows 上首跑并修到绿。
5. 第 5 节第 2、3 条（动态 abort 的原因、abort 耗时）。
6. 补测试：用户级启动后 `/.grove/` 进了排除项（`f51c43d` 没有专门的用例）；`GROVE_PYTHON` 确实注入到脚本任务。
7. 文档：spec 升 3.2（`SPEC_VERSION` 现在还是 3.1），写入安装模型、单活跃运行、agents 刷新、Hook 只留 PreToolUse、`grove_start` 的新返回字段、`GROVE_PYTHON`、B4 这类设计限制和“已知偏差”；ADR-0001；README 的安装说明。
8. 隔离环境验证：复现脚本回归（重复交付、重复起进程、并发认领三个场景）；用最终提交构建 wheel，在仓库外的新 venv 里再跑一遍；Hook 计时复测。
9. 真机验证：备份 `~/.claude.json` 和 `~/.claude/settings.json` 后执行 `grove install`，在真实 Claude Code 会话里确认刷新进去的 agent 当场可派发、子代理的 Hook 完成绑定、没有活跃运行时 Hook 立即放行、第二个会话新建运行被拒。
10. 最终报告：按第 2 节的编号逐项对应。

---

## 8. 需要决定的事

- **动态 abort 的原因**：监视方的判断是否应当覆盖包装进程写的回执。
- **abort 耗时**：继续用 `taskkill`（已知偏差），还是换成直接终止进程树。
- **分隔符约定**：架构扫描器的输出和 `WORK_WORKSPACE` 是统一成 `/`，还是测试按平台适配。
- **示例里的 `python3`**：保持 Unix 约定，还是支持一个占位符，替成运行 Grove 的解释器。
- **版本号**：包版本 0.3.1 是否随 spec 3.2 一起升。
- **符号链接用例**：在没权限的机器上跳过，意味着 Windows 上这部分守卫逻辑没有测试覆盖。

---

## 9. 已知偏差（本次不修，待写进 spec）

- `mounts` 没有物理只读（Junction 做不到，需要 ACL 方案）。
- Bash 越界判定是启发式的。
- 第二层守卫只覆盖带工作树的脚本任务，没有“还原后继续计分”选项。
- `deliverable_missing` 的自动补派没有实现；已有等价机制（`grove_done` 当场校验，退出后回收重派 2 次）。
- Windows 上整棵进程树的回收只用 `taskkill /T`；starting 超时后没有“再起一次”。
- 预算耗尽后，在飞的 agent 不结算。
- 界面的四处小问题：lineage 的兜底标题、图例位置、主页的 pin 靠关键词猜测、归档里“看全部”只显示 40 行。

---

## 10. 在 Windows 上跑测试要知道的

- 长路径没有开启时，要给 pytest 一个短的 `--basetemp`（放在 `%TEMP%` 下）。
- 没有符号链接权限时，第 6 节那 14 个用例会失败或报错，处理之前是预期现象。
- `python3` 通常是微软商店的别名；系统级 `core.autocrlf=true`。
- 从 checkout 开发时用 `pip install -e .`。否则任务环境覆盖了 `PYTHONPATH` 的子进程可能导入到另一份已安装的 Grove。
- 第 5 节第 1 条修好之前，会起作业的用例会弹终端窗口。
- 测试起的看板进程（`grove serve`）在用例结束时停掉，会话结束时有兜底清理。
- Web UI 模块需要 Playwright 和 Chrome；Chrome 不在常见位置时用 `GROVE_TEST_CHROME` 指定。
