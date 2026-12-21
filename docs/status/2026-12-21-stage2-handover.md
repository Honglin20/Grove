# 2026-12-21 阶段 2 交接记录（给接手机器）

提交在分支 `refactor/stage2`（从 `dev/wip` 的 37d2ff1 上新建）。这份记录写给接手本仓库的 agent：
哪些已经做完并验证过、哪些被恢复掉了需要重做、拿什么命令验证、以及本机的工具在哪里。

## 一、本提交包含（已验证）

1. **阶段 1 分层拆分**（2026-12-20）：`grove/web` 拆成 12 个模块（旧的 2246 行 `server.py` 已删）；`grove/host` 拆成包；runtime 只经 `runtime/_wiring.py` 上翻访问 host/plot/web。由 `tests/test_architecture_layers.py` 锁住（规则、自证、真树检查都在这个文件里）。
2. **Markdown 库替换**：面板 Markdown 由 markdown-it-py 渲染（`grove/plot/markdown.py`），与页面 vendored markdown-it 输出逐字节一致（213 段文本对拍）；面板代码块由页面在重画前用 highlight.js 上色（`G.finishMarkup`）；依赖加到 `pyproject.toml`（markdown-it-py>=4.0）。
3. **`plot/charts.py` → 包**：22 个模块（`charts/_svg`、`_frame`、`_progress`…），对外接口不变；1200 张随机图 + 800 棵谱系树逐字节一致。
4. **plot 函数规模第一轮**：14 个超限函数全部拆到限额内（`plot/validator.py` 与 `charts/`），新增 `plot/_validate_shapes.py`；6078 项黄金渲染逐字节一致。第二轮（把 7–12 个位置参数的助手函数收成绘图 dataclass、参数 ≤6）**做了一半，未完成**——接手后先跑黄金渲染确认当前状态，再继续收尾（见第四节）。
5. **guard/workspace 拆分**：`runtime/guard.py`（1875 行）→ 7 个模块（`_guard_policy/_code/_context/_shell/_commands/_verify`），`runtime/workspace.py`（1095 行）→ 5 个模块（`_workspace_links/_git/_python/_snapshot` + workspace.py）；搬迁证明 45/45 + 35/35，guard/workspace/核心引擎/契约/并发共 111 项测试通过；两处重复的 git 运行器已合并进 `_workspace_git.py`（`run_git` 带 Grove 提交身份、`run_git_plain` 不带）。
6. **手工收尾的文件**：`api.py` 拆出 `_api_checks.py`（分层测试把它当作 `grove.api` 的一部分）；`doctor.py`（MCP 检查表驱动、孤儿扫描拆小、修了非对象配置文件导致的崩溃，新增 `tests/test_doctor.py`）；`cli.py` → `cli` + `_cli_args` + `_cli_handlers`（三个都在分层测试的 `COMMAND_MODULES` 白名单里）；`host/claude.py`、`host/hooks.py`（`_BoundTask` dataclass，新助手参数 ≤6）；`web/detail.py` 日志剥离终端转义码（`tests/test_web_agent_records.py` 有对应测试）。
7. **前端脚本拆分**：`00-core/10-shell/20-run/30-detail` 按视图拆成 21 个 ≤500 行代码的文件（`01-draw`、`02-route`、`03-data`、`08-table`、`11-home`、`12-compare`、`21-overview`～`25-records`、`31-code`～`35-diff`）；ESLint（仓库内 `eslint.config.mjs`，函数 ≤60 行、复杂度 ≤15、文件 ≤500 行代码，全部是 error）与 Prettier 全绿；`tests/test_web_front_end.py` 7 项、Node 单元测试 26 项通过；页面行为以 `tests/test_ui_layout_dom.py` 为准（提交时的结果见 CHANGELOG）。本机没来得及做完的只有代理自己计划中的「新旧脚本渲染 DOM 等价」对照。
8. **检查工具进仓库**：`eslint.config.mjs`、`package.json`、`package-lock.json`（`npm install` 后用 `npm run lint` / `npm run format:check`；`node_modules/` 已 gitignore）。

## 二、被恢复掉、需要重做的（本提交里是快照原样）

六个并行代理的模型配额 2026-12-20 14:5x 用尽，五个死在半路。它们写了一半的文件**已从阶段 2 开工前的整树快照恢复**（快照见下），这些区域在本提交里等于没动过：

1. **methods/ 拆分**：各方法的 flow 按职责拆（prompts/panels/decisions/state 等模块）——代理半成品已删，`methods/` 是快照原样（greedy 每锚点 best-of-k 等 12-17 的功能在快照里，没丢）。
2. **引擎 `run.py`（2483 行）**：按事件构建/交付/启动/监控/控制拆成 `_engine_*` 私有模块，`RuntimeEngine` 公共接口冻结（master-plan §4.1）。
3. **runtime 其余模块**：`store`（schema、行映射）、`jobrun`（管道读写的公共部分）、`loader`（配置与方法两部分）、`watch`、`schedule` 的规模拆分。
4. **ruff 规模上限进 `pyproject.toml`**：src+methods 用 C901 ≤15、PLR0911 ≤8、PLR0912 ≤15、PLR0915 ≤60；tests 不套（按 25/25/120 只有 3 个测试函数超限）。
5. **文档同步**：`docs/architecture/master-plan.md` §2.1/§4 的模块清单、README 与 `docs/spec/grove-v3.md` 的文件树、`docs/web/pages.md` 第二节的脚本清单（按前端现在的命名重写）。
6. plot 第二轮（见第一节第 4 条）。

## 三、接手时要遵守的规则

- 只开发 `D:\Projects\grove\Grove-dev`（dev/wip），主树 `D:\Projects\grove\Grove` 不动；不碰真实 `~/.grove`、`~/.claude`、`~/.codex`。
- 没有明确指示不 commit/push；本提交之后的新改动属于新任务。
- 拆分顺序：先用 `moved_ok.py` 证明「只是搬动」（每个定义整体找到），再做规模拆分；公共接口冻结（`__all__`、被测试直接 import 的私有名）。新助手函数参数 ≤6；什么都被传来传去的值收成一个冻结 dataclass。
- 仓库文件是 CRLF；中文文本用 Write/Edit 工具写；bash heredoc 会毁中文。
- 测试：`cd /d/Projects/grove/Grove-dev && GROVE_ROOT=/d/Projects/grove/Grove-dev GROVE_HOME_DIR=<临时目录> GROVE_TMP=/tmp/g<新目录> bash /tmp/grove-review/dev/pt.sh <测试文件> -q -p no:randomly`（GROVE_TMP 每次必须全新，复用会 PermissionError）；全量约 13 分钟。
- 架构门禁：`tests/test_architecture_boundaries.py`（src/grove 禁方法名与领域词）、`tests/test_architecture_layers.py`（分层与私有模块）、`review/check_names.py grove.<包> src`（包内 import 名解析）、`review/pkg_cycles.py grove.<包> src`（含函数内 import 的环）。
- 图表改动后：`render_golden.py`（先在本机对当前提交渲一份作为自己的基线，改后再渲一份逐字节比对；150 seeds + 26 个真实 fixture run 目录的路径表见 `review/golden/run_dirs.txt`）。

## 四、本机工具与快照的位置（都在 %TEMP% 下，重启可能被清）

`C:\Users\mozzie\AppData\Local\Temp\grove-review\`：

- `proto/snap/stage2_base.tar` —— 阶段 2 开工前的整树快照（本提交即「快照 + 已验证部分」）；`proto/stage2_full/` 是其展开。
- `proto/stage2a/` —— 快照的 src+methods 副本；`proto/mine/` —— 快照 + 手工文件（验证隔离树）。
- `review/` —— 全部工具脚本：`split_mod.py`（按计划整体搬动，计划格式见 docstring 与 `plans/` 里的例子）、`tidy_module.py`、`moved_ok.py`、`check_names.py`、`pkg_cycles.py`、`render_golden.py`、`golden/base.json`（149MB，上一轮黄金基线）、`units.py`、`splice_block.py`、`fix_exact.py`。
- `dev/pt.sh`、`dev/py2.sh` —— 测试/运行器；`jstools/` —— 仓库外的前端工具副本（现已被仓库内 `package.json` 取代）。
- `libs-research/REPORT.md` —— 库取舍的依据（diff2html、Floating UI、ansi_up、表格库不换的原因）。

接手机器若没有这些目录，工具要重新准备；`render_golden.py` 的基线可以自己现渲（先渲后改）。

## 五、相关记忆与背景

仓库状态、本机环境的坑（长路径、符号链接、CRLF、venv 转发器开窗、Chrome 路径）在项目记忆里：
`grove-windows-test-environment`、`grove-ui-evaluation-2026-12-19`、`grove-stage2-refactor-status`（记忆只在本机；另一台 PC 以本文和 `docs/status/CHANGELOG.md` 为准）。

## 六、2026-12-21 接手完成记录（与 `main` 对齐 + 阶段 2 全量收尾）

第二节所列 6 项待重做任务及与 `main`（`4a94942` + `d9a9296`）对齐已全部在 `refactor/stage2` 工作树完成并验证通过：

1. **与 `main` 对齐**：退役 `prof_opt`，合入 `examples/nas-agent/`、`tests/test_ux_and_audit_fixes.py`、无参 `grove prepare`、`Finish.task_id` 与多态 `grove apply`、`control_run` 默认 `kill`、`$GROVE_PYTHON` 与非黏滞 `until_regex`、OpenCode `filePath` 驼峰兼容、MCTS 死子节点拓宽恢复、ChartKit 卡片居中与 `insp` 虚线边、离线归档交付物内嵌与看板「优选结果落地」交互、`exclude_agent_ids` 会话去重及 POSIX 测试兼容修复。
2. **plot 第二轮 & `web/diffs.py`**：`CollisionMap.place_pill` 与 `PlotFrame.__init__` 参数收至 ≤ 6，`_lineage_cards.py` 收至 < 500 行，`web/diffs.py` 拆出 `_append_hunk_line`；1,950 项（150 seeds × 13 面板类型）黄金 SVG 渲染逐字节一致。
3. **引擎 `run.py` 拆分**：拆分为 `run.py` 门面 + `_engine_{context,reconcile,deliver,launch,lifecycle,watch,control,apply}.py`（8 个实现模块全部 < 500 行，19 顶层符号与 69 个 `RuntimeEngine` 方法搬迁证明 100% 对齐）。
4. **runtime / host 其余模块拆分与降复杂度**：`store.py` → `_store_{schema,rows,jobs}.py`；`jobrun.py` → `_jobrun_stream.py`；`loader.py` → `_loader_{config,manifest}.py`；`schedule.py` → `_schedule_done.py`；`watch.py`、`jobs.py`、`jobs_posix.py`、`budget.py`、`orders.py`、`resources.py`、`host/transcripts.py` 全部函数降到 Ruff 限额内，全树 108 个 `grove.*` 模块零循环依赖（含惰性导入）。
5. **内置 `methods/` 拆分**：`evotrias`（拆出 `panels.py`）、`greedy`（拆为 `flow/state/prompts/panels.py`）、`mcts`（拆为 `flow/tree/prompts/panels.py`）、`nas_agent`（拆为 `flow/decisions/prompts/panels/pareto/memory.py`），每文件 ≤ 500 行，纯标准库 + `grove.api` 依赖，`ctx.rng` 序列不变。
6. **门禁与前端工具链**：`pyproject.toml` 启用 `C901 ≤ 15, PLR0911 ≤ 8, PLR0912 ≤ 15, PLR0915 ≤ 60`（`tests/**` 豁免）；根 `package.json` 声明 `"type": "commonjs"`、`tests/front_end/package.json` 声明 `"type": "module"`，并基于 `https://registry.npmjs.org` 重生成 `package-lock.json`（`npm ci`、`npm run lint`、`npm run format:check`、`node --test` 零错误零警告）；架构与规范文档全部同步。

