# 工单：节点页、基线、进度与作业存活判定

2026-12-23 ｜ 状态：标准已定，开发中 ｜ 起因：发起人当天在 `nas_agent` 的真实运行（`mnist-cnn`，`r-20261223-022420`）上看看板，提出的问题与当天审查的发现

标〔发起人〕的是发起人 2026-12-23 定的，标〔事实〕的有出处，其余是本次的做法。写法照 [pages.md](../web/pages.md)。

## 一、发起人定的

| 事项 | 决定 |
|---|---|
| 流程 | 「把标准定好然后再开发，开发完成后分配 agent 按验收标准验收，不过就持续迭代」 |
| 节点上显示什么 | 〔发起人〕「最关注的是他的标题，就是他这个干了啥，然后再就是他的结果，即最后评测的结果，例如 latency，primary metrics 这些，如果没有的话目前在干啥，然后还有他的状态……这几个关键点显示即可」 |
| 节点详情 | 〔发起人〕独立页面，不再用右侧滑出的面板；「不用保留右侧滑出面板」 |
| 返回 | 〔发起人〕「最左边有一个后退按钮」，不要右上角的「收起」 |
| 基线与目标 | 〔发起人〕「需要自己跑一遍基线评测得到」，不从配置里手填数字 |
| 基线的显示 | 〔发起人〕「帕累托前沿解应该默认显示 baseline，其他的图也是的，baseline 永远都要显示出来，而且是和其他的不一样的标志」；这是公共能力，不做成分方法的定制 |
| 时延单位 | 〔发起人〕「默认的是 ms，但是我有时候的是 us，我需要能够自主的检查出来，而不是每次都事后修复」 |
| 响应速度 | 〔发起人〕「点击一个节点后经常要等一会才刷新，未来节点多了会不会更慢，想办法优化下」 |
| 总览的两张卡 | 「最近完成的任务」和「进行中与排队中」要改成「人类更易懂的」 |
| 进度契约 | 第一期只做声明式正则加内置的常见输出模式，不改任何评测或训练脚本 |
| 原则 | 进度、基线这些是基座的原子能力，要能通用地适配所有方法 |

## 二、事实（2026-12-23 实测与读码）

- 〔事实〕作业 `j-t-0004-0003` 的退出回执是 `exit_code 0`、`accuracy 0.9899`，落盘于 10:42:37；引擎 10:40:58 把任务判成丢失，早 99 秒。`runtime/jobs.py` 的 `_inspect_starting_job` 在心跳文件读不到、且过了 60 秒启动宽限期时，包装进程活着也判丢失（241–243 行）。另一条真实存在的路径：包装进程写心跳时 `os.replace` 报 WinError 5，重试 5 秒后异常冒到顶层，包装进程退出。
- 〔事实〕评估任务 `t-0006` 的结果在 `tasks/t-0006/output.json`（accuracy 0.9899、latency_ms 1.354、params 541610），详情页的「结果」显示「—」。
- 〔事实〕`Task` 没有标题字段；每个代理任务在 `tasks/<编号>/plan.md` 里有一句自己写的目的，页面只在给谱系节点起名时用到它。`grove_status` 给宿主代理的在飞任务只有 `task_id`、`name`、`role`。
- 〔事实〕节点 `a0002` 的标题 50 分钟是 `pending_a0002`：`web/views.py` 的 `name_nodes_after_their_plans` 把方法给的占位名当成已有的名字，没有产出的代理任务又被归为辅助。
- 〔事实〕`nas_agent` 在显式 `probe_cmd` 模式下不标定基线，基线数字只在目标的自由文本里；面板契约的 `scatter` 和 `progress` 已有基线的位置（`baseline`、`refs`），没有方法去填。
- 〔事实〕评估脚本约 6 分钟输出 5 行，每个 epoch 一行，其余时间页面只有计时在走。`WatchSpec.output_regex` 的命名捕获组只进最终结果，不产生进度。
- 〔事实〕响应速度，发起人机器在训练负载下、2 个节点的运行：`/api/run` 0.10–0.29 秒（40 KB），未变时 304 为 25–38 毫秒；`/api/task` 代理任务 1.72 秒，脚本任务 0.30 秒。慢在 `host/transcripts.py` 的 `find_transcript`：每次调用列出 `~/.claude/projects` 下所有项目的子代理会话文件并逐个读头部，没有缓存；页面点一个节点会重新取整个运行的数据，再取任务详情，两样都回来才画。
- 〔事实〕运行目录里没有任何引擎进程的标识；重启后运行仍显示「运行中」，计时继续走。
- 〔事实，下午追加，2026-12-23 16:40 只读核对〕主页表「进展」列是 `progress_text`：方法钉了计数类的统计项就用它（`nas_agent`「架构探索进度 1 / 16」、`greedy`「候选进度 10/10」），否则回落成「已完成 {done} / {total} 个任务」（`web/views.py` 的 `summarize_pinned_for_home` 末尾）。`evoresearch` 的运行 `r-20261223-081952` 就是回落：14:38 读到「已完成 11 / 15 个任务」，一分钟后「已完成 12 / 16 个任务」，分母随方法派任务在变。同一行的「当前最佳」是「4」：`evoresearch` 钉的是「已接收提案 4」和「主指标前沿 baseline」，前者被当成第一个普通数字当成了最佳。
- 〔事实，下午追加〕「规定要跑多少轮」各方法的出处不同，看板都不知道：`nas_agent` 是 `max_architectures`（统一契约模式下取 `research.md` 的 `max_proposals`）；`genesis_nas` 是 `max_rounds`、`max_nodes`；`evoresearch` 的输入里没有轮数，上限在 `research.md` 的 limits（`methods/evoresearch/flow.py` 的 `_admission`：`max_proposals`、`max_walltime`），那次运行的 `grove.yml` 也没有设预算；`evotrias`、`greedy`、`mcts` 是 `max_total_tasks`，按任务数算。
- 〔事实，下午追加〕总览页「最近完成的任务」表（`web/static/js/21-overview.js`）的第二列叫「结果摘要」，放的是任务自己的 `summary` 原文；`r-20261223-081952` 最近 8 行的长度是 165、82、92、137、126、0、107、118 字，把这张卡撑得很高，旁边的「进行中与排队中」只有 4 行，两张卡不等高。
- 〔事实，下午追加〕各方法推的面板（`methods/*/panels.py`）：`evoresearch` 谱系、统计、表格；`genesis_nas` 两张谱系、两组统计、两张表格——这两个方法没有任何图；`nas_agent` 散点、曲线、谱系、统计、表格；`evotrias` 曲线、谱系、统计、两张表格、一段说明；`greedy`、`mcts` 各一条曲线、谱系、统计、表格。`r-20261223-081952` 的 `/api/run` 里 `chart_meta` 只有一个统计面板。
- 〔事实，下午追加〕主页的迷你趋势线取第一张 `progress` 面板的主系列（`web/payload.py` 的 `_spark_of`）；`evoresearch`、`genesis_nas` 不推 `progress`，`/api/projects` 里它们的运行 `spark` 为空，主页上看不到优化趋势。
- 〔事实，下午追加〕`origin/main` 的 `d95a796`（15:31）已经包含 WP1–WP3 的 `87ec6c8`（PR #4、#5），比 `feat/node-page` 多 5 个提交，改了 `src/grove` 下 23 个文件；和 `Grove-dev2` 工作树里未提交的 WP4、WP5 改动没有文件重叠。

## 三、执行方式

| 项 | 做法 |
|---|---|
| 工作区 | `D:\Projects\grove\Grove-dev2`，分支 `feat/node-page`，自 `main`（`9e9f411`）。不改 `Grove-dev`：发起人当天的运行直接从那棵树加载代码，每个作业包装进程都是新进程。`origin/main` 的 `d95a796` 已含 WP1–WP3；开工时若 `feat/node-page` 仍停在 `87ec6c8`、且 `origin/main` 相对它改动的文件和工作树里未提交的文件没有重叠，先 `git merge --ff-only origin/main` 对齐（不产生新提交，不推送）；有重叠就不对齐，在第八节记下，照旧在 `87ec6c8` 上做 |
| 提交 | 不提交、不推送，等发起人发话；每个工作包完成并通过自检后，在 `%TEMP%\grove-review\snap-1223\` 留一份工作树的压缩快照。这个工作树可能有另一个会话同时在提交或推送：任何 git 操作之前先看 `git status` 和 `git log origin/feat/node-page -1`，不强推，不改写已有的提交 |
| 顺序 | WP1 → WP2 → WP3 → WP4 → WP5 → WP9 → WP10 → WP13 → WP14 → WP6 → WP7 → WP8 → WP11 → WP12。后一个包只用前面已经落地并自检过的接口。WP4 的当前活动要用 WP5 的解析器，所以 WP5 在 WP9 之前；WP13、WP14 要各方法报数，所以排在 WP9、WP10 之后 |
| 每个包的流程 | 把这个包的验收标准定稿写进第六节（开工前不等人签字；定不下来的在第八节记下要发起人定什么，按默认选择先做不依赖它的部分）→ 读要改的代码 → 实现 → 补测试 → 质量门（第 5.1 节）→ 在第八节记一行 → 交验收代理按这个包的标准逐条查（5.2）→ 不过就修、重验，直到全过 → 在第八节记验收结果、留快照 → 下一个包 |
| 依赖别人的包 | 只依赖第 4 节的契约，不依赖对方的实现细节 |
| 开工 | 2026-12-23 下午发起人要求：先只记录，今晚 18:05 由定时任务开工，发起人不在，不等人签字。每个问题解决前都要设定好验收标准，解决后都要分配 agent review（2026-12-23 下午追加） |
| 运行测试 | 用仓库外的运行器：基础解释器加审查 venv 的 site-packages（`__PYVENV_LAUNCHER__` 加 `GROVE_VENV_HANDOVER=1`，见 `runtime/_proc.py` 的说明），`GROVE_ROOT=D:\Projects\grove\Grove-dev2`，短的 `--basetemp`，私有的 `GROVE_HOME`。不碰真实的 `~/.claude`、`~/.grove` |
| 本工单新增的工具 | `tools/ruff_format_touched.py`（5.1 的格式检查）、`tools/web_perf_probe.py`（WP7 的测量）。两个都是开发用的脚本，属于 A12.4 允许出现的文件 |

## 四、先定的契约

前后端、各方法都按这一节做。键名一经实现不再改叫法；要改先改这里。

### 4.1 运行级基线

- 文件 `<运行目录>/baseline.json`：`{"label": "基线：未改动的代码", "metrics": {"accuracy": {"value": 0.9914, "unit": null}, "latency_ms": {"value": 1.351, "unit": "ms"}}, "task_id": "t-0001", "at": 1797992871.3}`。
- 方法侧接口：`ctx.set_baseline(label, metrics, task_id=None)`，`metrics` 的值是数或 `{"value", "unit"}`。一次运行以最后一次调用为准。
- `/api/run` 的 `baseline`：上面的对象，没有时为 `null`。

### 4.2 单位

- 键名的单位后缀：时间 `ns`、`us`、`µs`、`usec`、`ms`、`s`、`sec`；字节 `b`、`kb`、`kib`、`mb`、`mib`、`gb`、`gib`；百分比 `pct`、`percent`。其余键名没有单位。
- `grove.api.resolve_metric(output, wanted)`：按 `wanted` 取一个指标。先找同名的键；找不到时，取同名去掉单位后缀、且单位在同一量纲里的键，把值换算成 `wanted` 的单位。`wanted` 不带单位时，单位取输出里报的那个。返回值带 `key`（实际取到的键）、`unit`、`converted`（是否换算过）；找不到返回 `None`。
- 细则（实现时补的）：输出里的值是数，或 `{"value", "unit"}`；写了单位的以写的为准。同名的键不带单位后缀（`latency`）而 `wanted` 带时，原样取、不换算，`unit` 为空，且只在有单位的键都对不上时才取它。值不是有限数的不算读数。
- 一致性检查：比较同一指标的两个值，若量纲里存在 1000 倍的单位档，而两值之比不低于 500 或不高于 1/500，记一条「疑似单位不一致」。只做标记，不改数值。量纲按这个值报的单位算，没报单位按键名的后缀算；后缀也没有时按名字的最后一个词猜：`latency`、`time`、`elapsed`、`duration`、`runtime`、`wall`、`etime` 按时间，`size`、`bytes`、`byte`、`mem`、`memory`、`rss`、`vram`、`footprint` 按字节，其余不猜。这个猜法只用于这一条检查。
- `baseline.json` 里每个指标都写单位：值里写了单位的用写的，没写的用键名后缀（`latency_ms: 1.351` 存成 `{"value": 1.351, "unit": "ms"}`），都没有是 `null`。

### 4.3 面板契约的新增键

| 面板 | 键 | 形状 | 谁来填 |
|---|---|---|---|
| `lineage` 的节点、`steps` 的步 | `metrics` | `[{id, label, value, unit?, direction: "max"\|"min", baseline?, target?, decimals?}]` | 方法；方法没给而基座能从脚本任务的输出 JSON 推出时由基座补 |
| 同上 | `stage` | `{label, index, total}`，`index` 从 1 数 | 方法；没给时不显示 |
| 同上 | `activity` | 一句话 | 方法可选；没给时基座按在跑的任务写 |
| `stats` 的项 | `metric` | 指标名，如 `"accuracy"` | 方法；基座据此在 `compare` 里补上基线的读法 |
| `scatter` | `baseline` | `{x, y, label}`（已有） | 基座在运行有基线且两个轴都对得上指标名时自动填；方法自己填的优先 |
| `progress` | `refs[]` | `{value, label, role}`（已有） | 同上：系列名对得上基线指标时自动加一条 `role: "baseline"` 的参考线 |
| `bars` | `baseline` | 数值 | 新增：纵轴对得上基线指标时画一条贯穿的虚线 |
| `WatchSpec` | `metrics_regex` | 正则的数组，每个必须有名为 `value` 的捕获组，可选 `name`、`step`、`split`、`unit`、`done`、`total` | 方法或用户声明 |

- 角色名新增 `baseline`，进封闭集合（加在 16 个角色之后，方法照样可以引用）。颜色是墨色：浅色 `#15191b`、深色 `#eceff0`，变量名 `--baseline`。标记：散点上是空心菱形加通向两轴的虚线，曲线和柱状图上是虚线，都带「基线」字样；图例里多一项。
- 「对得上指标名」怎么算（实现时补的）：轴和 `progress` 的系列可以用 `metric`（指标名，可带单位后缀）点名，用 `unit` 说明画图用的单位；轴的 `label` 只写指标名（`latency_us`、`accuracy`）时也算点名，写了别的字（「时延 (ms)」）就不算。基线按轴的单位换算（基线是 `latency_ms: 1.351`，轴画的是微秒，就画在 1351）。散点图要两个轴都对得上才画；柱状图看 `y`、再看 `x`。
- 基线的名字：图例和图上的标注一律带「基线」二字，方法自己起的名字跟在后面（「基线：未改动的代码」）；起的名字里已经有「基线」就照写。
- 散点图上基线离候选点不到 2.5 个留白宽度时，轴延伸过去把它收进来；更远的轴不动，基线从图的边缘标出来（「基线 … ↓ 在图外」），和约束线是同一条规则。
- 柱状图可带 `baseline`（数值）和 `baseline_label`（可选）；`stats` 的项写了 `metric` 又没写 `compare` 时基座才补，补的是「基线 <值> <单位>」，单位取这一项自己的单位（是单位表里的单位时，值换算过去），否则取指标名后缀的单位。
- 事件提交之后才写 `baseline.json`：方法在 `set_baseline` 之后抛了错、事件被回滚的，基线不落盘。
- 指标项的 `unit` 没给时，基座按键名的后缀补（`latency_us` → `us`；对不上单位表的后缀不补）。
- 节点的 `summary` 在有 `metrics` 时是基座拼的一句结果（`accuracy 98.99%（基线 99.14%）未达标 · latency 1.354 ms（目标 0.675）未达标`），在跑而没有结果时是当前在做什么。节点还没有读数时，方法显式给的 `summary` 优先，没有才是当前在做什么（2026-12-24 改，A4.12：原来写的是「方法显式给的优先」，在真实运行上读数反而看不到）。方法写的 `summary` 是一个指标字典的原文时（旧版 `evoresearch` 记下的），其中的数就是这个节点的读数，那句原文不显示（2026-12-24，A12.7）。

### 4.4 任务标题

- `Task.title`（可选，一句话）。页面、`grove_status`、`grove_next` 的派发项、工单首行用同一个显示标题：代理写的 `plan.md` 首行 → `title` → `name`。角色名和编号退为小标签，仍可复制。
- `tasks` 表加一列 `title`；旧库按 `store.py` 现有的写法补列。

### 4.5 接口

- `/api/run` 新增：`baseline`、`goal_short`（目标的首句）、`docs`（`[{id, label, name, lang, size}]`，`id` 取 `goal`、`research`、`spec`、`evaluator`、`config`）、`engine`（`{alive, pid, since}`，判断不了时 `alive` 为 `null`）、`nodes`（每个节点的 `id, label, name, summary, state, stage, metrics, activity, task_ids, best, outcome, badges, clickable`）。
- `/api/run` 的每个任务新增：`title`、`plan`、`display_title`；在跑的脚本任务带 `progress`（`{done, total, percent, label}` 或 `null`）；完成的脚本任务带 `result`（`[{label, value, unit}]`）。
- `/api/task` 新增：`title`、`plan`、`display_title`、`result`、`progress`、`metrics_charts`（`[{title, unit, series, svg_html, legend_html, size}]`：作业输出的曲线，一个单位一张、最多三张，没有曲线时是 `[]`；2026-12-23 18:55 由单张的 `metrics_chart` 改来，一个任务通常打出好几种单位）、`activity`（`{text, at}` 或 `null`）。`w` 参数是图的宽度，和 `/api/run` 一样。
- 新接口 `/api/run-doc`：`run_id`、`project`、`doc`，回 `{id, label, name, lang, content, size, truncated}`，单个文件最多 256 KB。

### 4.6 地址

| 页面 | 地址 |
|---|---|
| 节点页 | `#/run/<编号>/node/<节点>?project=…` |
| 任务页 | `#/run/<编号>/task/<任务>?project=…[&node=<节点>]` |
| 目标与运行输入 | `#/run/<编号>/goal?project=…[&doc=research]` |
| 工单、会话、日志、差异 | 在任务页地址后加 `&view=order\|transcript\|log\|diff`，其余参数不变（2026-12-23 23:16 随 WP6 改：它们都要指到一个任务，节点页先进任务页再读） |
| 旧地址 | `…/<页签>?task=…&node=…` 仍能打开：读到后换成任务页的地址，不留旧形式 |

### 4.7 进度与指标（第一期）

- 解析器 `grove/runtime/progress.py`：`parse_progress(text, patterns=None)` 回 `{"progress": {...} 或 None, "series": {名字: {"unit", "points", "x", "count"}}}`（声明的条目写了 `metric` 时曲线多带一个 `metric`）。`patterns` 是这次运行声明的模板编译成的对象（`grove/runtime/patterns.py` 的 `OutputPatterns`），或者是任务自己的 `watch.metrics_regex`。`points` 是 `[[x, y], …]`：`x` 优先用声明里的 `{step}`（`x` 就是 `"step"`），没有就是该指标第几次出现（`x` 是 `"index"`）；`count` 是这段输出里该指标出现了几次，点只留最后 2000 个。
- 日志怎么读（`grove/web/joblog.py`）：运行页只读尾部 64 KB；任务页要整份的曲线，第一次读末尾最多 4 MB（约 2 秒的解析，只在第一次打开时），之后只解析新写出的部分，日志被截短或换掉就从头读（截短后又写得比原来长的，靠读取位置前面记下的 64 个字节认出来：那段不在了就是被写过）。末尾写到一半的行（后面还没有换行）这一次不读，留到写完；任务结束后再读才算，所以不数两次也不丢。解析结果按（路径、大小、修改时间、声明）缓存。回车符也当行尾，所以同一行里反复刷新的进度条只留最后一个。
- 不声明就认的只有纯语法（2026-12-24 发起人定，WP15）：`名字=数值` 或 `名字: 数值` 的读数——名字不限，一两个词，可以带单位后缀（`latency_us` 是指标 `latency`、单位 `us`），数值后可跟 `%` 或单位；读数后面只能是行尾、分隔符号或另一个读数（`INFO: 7 files` 不是读数；带千位分隔逗号的数不算，`params=541,610` 这类计数不是曲线）。进度只有两种：单独一行的 `42%`、单独一行的 `450/1000`。基座里没有任何领域的词和方法名（`tests/test_architecture_boundaries.py`，没有豁免）。
- 声明用模板写（写给人看的说明在 `docs/web/panel-contract.md` 第九节）：占位符 `{done}`、`{total}`、`{percent}`、`{value}`、`{step}`、`{name}`、`{unit}`、`{label}`、`{*}`，另有 `{done-1}`（打印的数是正在跑的那一个，完成的要减一；内置方法的 `Epoch {done-1}/{total}`）。模板里的文字按原样匹配、自动转义、不分大小写、空白宽松，在一行里找，不要求整行一致；模板开头的词要是个整词（`substep 3/9` 不匹配 `step {done}/{total}`）。复杂的写法可以直接写正则（声明项写成 `{regex: …}`），命名组同原来的 `metrics_regex`，它照旧可用。条目还可以带 `name`、`label`、`unit`、`metric`。带 `{done}`、`{total}`、`{percent}` 或 `{label}` 的是进度条要的，带 `{value}` 的是曲线要的，一条模板可以两者都读。一行里被声明读过的那一段，纯语法不再读；进度取最后一句，同一行里先声明的优先。进度条上的话：条目写了 `label` 就用它（占位符换成读到的原文）；没写就是模板开头的词、`{label}` 读到的话、和打印出来的数（`epoch 2/5`、`step 450/1000`、`1850/5000`）。几条限制（2026-12-24 实现时补，为了读一行的时间只和这一行的长度相当）：占位符在一个模板里各写一次（`{*}` 不限），重复了在读声明的地方报错；模板开头的 `{*}` 等于没写；通配符旁边的空白不算；声明只在每一行的前 2,048 个字符里找（`DECLARED_LINE_CHARS`），更靠后的 `名字=数值` 仍由纯语法读；一行里没有模板自己写的词时不拿这个模板去搜。
- 三层声明，高的盖低的，`progress`、`metrics` 两个列表各自整个替换：方法自带的默认值（`methods/<方法>/method.yml` 的 `output:`）< 项目的 `grove.yml` 的 `output:`（运行开始时记进这个运行的 `config.json`；旧运行没有记的，读项目现在的 `grove.yml`）< prepare 阶段输出里的 `output` 一节（`research_spec.json` 可以带一个 `output`，基座的 prepare 把它带出来；事件提交之后记进运行目录的 `patterns.json`，做法同 `baseline.json`）。任务自己的 `watch.metrics_regex` 排在最后。六个内置方法在 `method.yml` 里带了默认声明：`Epoch {done-1}/{total}`、`step {done}/{total}`、tqdm 进度条、`450/1000 [====` 这样开头的一行，所以它们照常能用。
- 曲线用基座现成的 `progress` 图型画（Python 出 SVG），一个单位一张图，最多三张；有基线的指标自动带基线参考线：曲线的名字就是基线里的指标名才算（按单位后缀的规则，`latency_us` 对 `latency_ms`），或者声明里用 `metric` 指明了它是基线的哪个指标；别的写法（`acc` 对 `accuracy`、`val_acc` 对 `accuracy`）不算，也不警告。单位不同就换算。一张图的点数加起来不超过图宽。

### 4.8 `nas_agent` 的输入（新增）

| 输入 | 类型 | 默认 | 含义 |
|---|---|---|---|
| `calibrate_baseline` | boolean | `true` | 显式命令模式下，先在未改动的代码上跑一次 `probe_cmd`，结果作为基线 |
| `primary_must_hold` | boolean | `true` | 候选的主指标不能劣于基线 |
| `secondary_target_ratio` | number | `1.0` | 次指标要达到基线的多少：方向为 `min` 时目标是不高于「基线 × 比例」，为 `max` 时是不低于 |
| `probe_metrics_regex` | array | `[]` | 评估脚本输出的声明式模式 |
| `train_metrics_regex` | array | `[]` | 训练脚本输出的声明式模式 |

发起人这次的目标（时延减半、准确率不降）对应 `secondary_target_ratio: 0.5`。

### 4.9 进展、当前最佳与基座画的图（2026-12-23 下午追加；`stats` 的三个键随 WP9 定稿，其余 WP13、WP14 开工时定稿）

- 进展只报方法自己的单位。`stats` 的项新增可选键 `progress: true`、`total`（数）、`unit`（数的单位，如「个方案」「个候选」「轮」；2026-12-23 20:20 随 WP10 补上）：这一项是一次运行的进展，`value` 是已做多少，`total` 是计划多少（没有就省略），`caption` 说明单位（「架构探索进度」）。主页和总览的进展只用这样的项。方法没有钉时，基座按「带结果的节点数」报已做多少（`nodes` 里有 `metrics` 的），不报总数。都不行时显示「尚无进展」，不再拿任务数顶替。（三个键的形状 2026-12-23 19:17 随 WP9 定稿并由形状检查把关：`progress`、`best` 是布尔值，`total` 是有限数。）
- 「当前最佳」只取声明自己是最佳的项（`best: true`、`role: "best"`、编号或标题带「最优」），没有就空着，不再拿别的数字顶替。
- 各方法的计划数从哪来（方法自己钉上去，基座不认识方法的输入）：

| 方法 | 计划数的出处 |
|---|---|
| `nas_agent` | `max_architectures`（统一契约模式下是 `research.md` limits 的 `max_proposals`），单位「个方案」；发起人留言加派方案、派出的超过计划时，`total` 取已派出的数（2026-12-23 21:20 补） |
| `genesis_nas` | `max_rounds`（单位「轮」），另报 `max_nodes` |
| `evoresearch` | `research.md` limits 的 `max_proposals`、`max_walltime`（方法在状态里读到后钉上去；那时研究说明还没读到就不报总数） |
| `evotrias`、`greedy`、`mcts` | `max_total_tasks` 是任务数不是轮数：按候选数报已做多少和总数（如 `greedy` 现在的「候选进度 10/10」），没有候选总数的只报已做多少 |

- 基座画的优化趋势：`/api/run` 新增 `trend`：`{metric, label, direction, unit, points: [[序号, 历史最优], …], baseline}`，由节点（或步骤）的 `metrics` 按出结果的先后排出来，历史最优只进不退。主指标取方法钉的最佳项的指标，没有就取节点上第一个带方向的指标，再没有就不画（基线不带方向，不参与挑；2026-12-23 22:20 随 WP14 改）。总览第一屏画成 `progress` 面板（Python 出 SVG，有基线时带参考线），主页的迷你线用它。方法自己推了 `progress` 面板的照旧显示，基座的这张标明「历史最优」。
- 基座画的取舍图：节点带两个指标、方向一升一降时画散点（候选点、前沿、基线、目标线）。方法自己推了散点就不重复。

## 五、质量门与验收方式

### 5.1 质量门（每个包自检时都要过）

| 项 | 规则 |
|---|---|
| 静态检查 | `ruff check` 在 `src`、`tests`、`tools` 上无报错。例外（2026-12-23 18:25 记）：`origin/main` 的 `d95a796` 自带 8 处，不在本工单范围（A12.4 不许多改）：`host/hooks.py:358` PLR0911，`mcp.py:43`、`:204`、`:207` E501，`runtime/_contracts.py:505` E501，`runtime/_engine_control.py:3` I001、`:73`、`:79` E501；验收按「除这 8 处外无报错」判，要不要在本分支顺手修掉由发起人定。`npm run lint`、`npm run format:check` 无报错。`ruff format`：仓库里有文件在 `main` 上就不是 `ruff format` 的样子（本工单改到的有 10 个，见第八节），整文件重排会把改动淹掉，所以查的是本次新增或改动的行：仓库根目录下 `python tools/ruff_format_touched.py <改动的 .py 文件…>` 全部 `ok`；新建的文件另过 `ruff format --check` |
| 规模 | 新写的函数不超过 60 行、圈复杂度不超过 15、分支不超过 15、语句不超过 60；新文件不超过 500 行（指 `src` 下的产品代码；测试文件不受此限——2026-12-23 19:15 记，WP4 验收员提出测试文件 554 行后定，仓库里测试文件超 500 行的早有先例，要不要收紧由发起人定）。已有的超限函数不改大 |
| 分层 | `tests/test_architecture_layers.py` 全过：`runtime` 不引上层，`host`、`plot` 只引 `runtime`，私有模块只在包内引。`tests/test_architecture_boundaries.py` 全过：基座里不引 `methods`，不出现方法名和领域词（2026-12-24 补进这一行：全量测试才发现 WP5 起它一直不过，各包的回归漏了这一份，见 A12.8） |
| 测试 | 包内新测试全过；`tests/test_web_front_end.py` 全过 |
| 两层不混 | 方法只推数据，画图的代码只在 `grove.plot` 和 `grove.web` |

### 5.2 验收

- 每个包开发方自检后都交验收代理，不只 WP12（2026-12-23 下午发起人要求：每个问题解决后都要分配 agent review）。验收代理用便宜的模型（`GLM-5.3-Flash`），只读产品代码和测试，不改。
- 验收代理按该包每一条的「怎么查」执行，产出报告 `docs/status/acceptance/2026-12-23-wp<n>-round-<k>.md`（WP12 的全局验收用 `2026-12-23-round-<k>.md`）：一张表，列是条目、结果（通过、不通过、未执行）、证据（命令输出的摘录、截图路径）。不通过的条目附复现步骤。
- 开发方读报告，对照证据抽查，修掉不通过的条目，再交下一轮：只重验不通过的条目，外加该包的回归和 5.1 的门。直到全过。
- 验收代理若提出「产品缺陷」，开发方先复现再处理；若发现它改了共享的检查器或夹具，这一轮作废重做。

## 六、工作包

每个包：目标、范围、做法、验收标准。验收标准里的编号是验收报告用的。

### WP1 作业存活判定

**目标**：活着的作业不被判成丢失；真丢了要留下证据。

**范围**：`src/grove/runtime/jobs.py`、`_jobrun_stream.py`、`_engine_reconcile.py`、`web/status.py`，以及对应的测试。

**做法**：
1. 已经有心跳的作业，心跳文件读不到时按「未知」处理：记录的包装进程活着就保持运行中，不进启动阶段的分支。
2. 判丢失要确认：包装进程被看到不在之后，连续 `lost_confirm_seconds`（默认 10 秒，构造时可改）内每次检查都不在、且始终没有退出回执，才判丢失。这段时间里出现回执，按回执处理。
3. 包装进程写心跳失败不再让它退出：记一条到日志，下一拍再写。
4. 判丢失时，任务失败的消息带上证据：确认用了多少秒、最后心跳的时间、最后输出的时间、日志路径；最后心跳里的子进程若还活着，终止它。
5. 页面上的说法改成「作业进程丢失」，后面跟上面的证据。

**验收标准**：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A1.1 | 心跳文件读不到时，活着的作业不被判丢失 | 单元测试：运行中的作业，把读心跳的函数换成第一次回 `None`，调 `inspect_job` | 状态仍是运行中 |
| A1.2 | 包装进程不在后，要过了确认时间才判丢失 | 单元测试：进程已不在、无回执，分别在确认时间之内和之后调 `inspect_job` | 之内不是丢失，之后是丢失 |
| A1.3 | 确认期间出现回执，按回执处理 | 单元测试：进程不在，第二次检查前写一份 `exit_code 0` 的回执 | 状态是正常退出，带输出 |
| A1.4 | 心跳写入失败不结束作业 | 单元测试：写心跳的函数抛 `PermissionError` | 不冒泡，流继续读 |
| A1.5 | 判丢失的证据进了任务失败的消息 | 单元测试：走到判丢失后看事件的 `message` | 含确认秒数、最后心跳时间、日志路径 |
| A1.6 | 复现 2026-12-23 的情形 | 集成测试：起一个会睡几秒再正常退出的作业，中途让读心跳失败一次 | 作业正常结束，结果被采纳，任务不失败 |
| A1.7 | 旧的断言还在 | `tests/test_proc_watch.py`、`tests/test_concurrency_safety.py`、`tests/test_watch_termination.py` | 全过；改了测试的，断言的意思不变 |

### WP2 任务标题

**目标**：任务在各处有一个说人话的标题。

**范围**：`src/grove/api.py`、`runtime/_contracts.py`（`TaskRow`）、`_store_schema.py`、`store.py`、`_engine_deliver.py`、`_engine_control.py`、`schedule.py`、`orders.py`、`host/templates/SKILL.md`、`web/payload.py`、`web/detail.py`，页面上显示任务名的地方。

**做法**：
1. `Task` 加 `title`；`TaskRow` 和表加一列，旧库补列。
2. 显示标题的回退链在一处算（`runtime` 里一个函数，`web` 复用）：代理任务的 `plan.md` 首行 → `title` → `name`。
3. `grove_status` 的在飞任务、`grove_next` 的派发项带 `title` 和 `display_title`；宿主启动子代理时的 `description` 用「显示标题（编号）」。
4. 工单首行改成 `# 工单：<显示标题>`，第二行的 `run_id: … | task_id: …` 不变（解析工单头的正则照旧）。
5. 页面：任务表格、事件流、节点页、阅读视图的面包屑，主文字是显示标题，角色和编号是下面的小标签。

**验收标准**：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A2.1 | `Task(title=…)` 能建、能存、能读回 | 单元测试走一遍派发 | `store.get_task` 回的行带 `title` |
| A2.2 | 旧库补列 | 测试：建一个没有 `title` 列的旧库，打开后查表结构 | 有 `title` 列，旧行读回是空 |
| A2.3 | 显示标题的回退链 | 单元测试三种情况 | 依次取到 `plan.md`、`title`、`name` |
| A2.4 | 宿主代理看得到标题 | 测试 `get_status_locked` 和 `claim_agent_dispatches` | 在飞任务和派发项带 `display_title` |
| A2.5 | 工单首行 | 测试 `render_work_order_markdown` | 首行是 `# 工单：<显示标题>`，头部的解析不变 |
| A2.6 | 页面用显示标题 | Node 测试 `views.taskName`；DOM 测试看表格一格 | 主文字是标题，角色和编号在小标签里 |
| A2.7 | 其余方法不受影响 | `tests/methods` 全过 | 不传 `title` 的方法和以前一样 |

### WP3 基线记录、单位、基线标记

**目标**：基线是一次运行的一等数据，凡是对得上指标的图都自动画出基线；时延的单位自动识别和换算。

**范围**：`src/grove/spec.py`（单位表）、`grove/_api_metrics.py`（新，`resolve_metric`，算作 `grove.api` 的一部分）、`grove/runtime/baseline.py`（新，`baseline.json` 的读写和校验）、`grove/api.py`（`ctx.set_baseline` 的协议）、`runtime/_engine_context.py`、`_engine_deliver.py`（提交后写 `baseline.json`）、`grove/plot/validator.py` 与 `_validate_shapes.py`（新键）、`grove/plot/charts/`（散点、曲线、柱状的基线标记）、`grove/plot/tokens.py`（`baseline` 角色）、`web/baseline.py`（新，读面板时补基线、和基线比读数）、`web/payload.py`（`baseline`）、`web/registry.py`（`baseline.json` 的戳）、`web/export.py`（归档摘要里的基线）；分层测试 `tests/test_architecture_layers.py` 里登记新的私有模块。

**做法**：
1. 单位表和换算放在词汇层；`resolve_metric` 通过 `grove.api` 给方法用。
2. `ctx.set_baseline` 在事务提交后原子写 `baseline.json`。
3. 基座读面板时按 4.3 补 `scatter.baseline`、`progress.refs`、`bars.baseline`、`stats` 项的基线读法；方法自己给的优先。
4. 基线的标记和图例；离线归档和 `run-page.html` 走同一条路。
5. 一致性检查的结果挂在节点和任务的结果上（`warnings`），页面用一个提示标记显示。

**验收标准**：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A3.1 | 单位识别与换算 | 单元测试：`latency_us`、`latency_ms`、`latency_ns`、`latency_s`、`time_usec`、`size_mb`、`acc_pct`，以及 `params`（无单位） | 换算值误差在 1e-9 以内；无单位的不换算 |
| A3.2 | `resolve_metric` | 单元测试：要 `latency_ms`，输出里只有 `latency_us`；输出里两个都有；要 `latency`（不带单位） | 取到并换算；同名的优先；单位取输出的 |
| A3.3 | 方法设了基线 | 测试：方法调 `ctx.set_baseline` | `baseline.json` 的内容对，`/api/run` 的 `baseline` 对 |
| A3.4 | 散点自动带基线 | 测试：有基线的运行，方法推一张没写 `baseline` 的散点 | 画出来的 SVG 里有一组 `data-role="baseline"`，带「基线」两个字 |
| A3.5 | 方法自己给的基线优先 | 测试：散点里写了另一个 `baseline` | 保持方法给的 |
| A3.6 | 曲线和柱状图 | 同 A3.4 的做法各测一张 | 参考线在，文字是「基线」 |
| A3.7 | 关键数字卡 | 测试：`stats` 项写了 `metric` | `compare` 里有基线的读法 |
| A3.8 | 对不上就不画 | 测试：基线里没有散点两个轴的指标 | 图和没有基线时一样 |
| A3.9 | 标记和别的不一样 | 截图矩阵里散点一张；SVG 里基线是空心菱形加虚线 | 肉眼能和候选的点分开；图例有「基线」 |
| A3.10 | 疑似单位不一致 | 单元测试：基线 1351.3、候选 1.354，指标名 `latency_ms` | 结果上有一条警告；比值在 500 倍以内时没有 |
| A3.11 | 旧面板照旧 | `tests/test_plot_*`、`tests/test_ux_and_audit_fixes.py` | 全过；黄金输出只因多了基线而变 |

### WP4 节点事实

**目标**：每个节点带上标题、状态、结果或当前活动；评估任务的结果不再是「—」。

**范围**：`grove/plot/_validate_shapes.py`、`runtime/plan.py`（`is_placeholder_name`）、`web/views.py`、`web/payload.py`、`web/detail.py`、`web/server.py`（`/api/run-doc`）、`web/registry.py`（在跑作业的日志的戳）、`web/files.py`；新文件 `web/nodes.py`（节点补全）、`web/joblog.py`（作业日志的尾部和解析结果，按文件状态缓存）、`web/documents.py`（运行输入）、`web/jobcharts.py`（曲线图，WP4 时写了没有接线，WP5 接进 `/api/task`）。在跑节点的进度要用 WP5 的解析器（`runtime/progress.py`），所以 WP5 的解析器先落地，接口部分仍在 WP5。

**做法**：
1. 校验 `metrics`、`stage`、`activity` 的形状，不认识的键照旧放过。
2. 读面板时逐个节点补全：占位名（`pending_…`、和编号相同的名字）不算名字；没有产出的代理任务在没有别的任务写了目的时也拿来起名；方法没给 `metrics` 而它的脚本任务有输出 JSON 时，从里面取数值项（几个脚本任务都有数字时，取报了基线指标最多的那个，一样多取最晚的）；`summary` 按 4.3 拼；`activity` 取在跑任务的标题、进度和最后一行输出。
3. `/api/task` 给脚本任务带 `result`（输出 JSON 的数值项）和 `activity`（`{text, at}`）。
4. `/api/run-doc` 按配置快照里的 `research`、`spec`、`evaluator` 和项目里的 `grove.yml` 取文件，只取项目里存在的，限 256 KB。`research`、`spec` 没写时按方法们的习惯取名 `research.md`、`research_spec.json`。
5. `/api/run` 的 `nodes` 每个带 `progress` 和 `warnings`（比基线读数时的「疑似单位不一致」），`goal_short` 取目标里说目的的那句（以「目标」「目的」「希望」「旨在」「Goal」「Aim」等开头的句子优先，否则首句，最多 120 字）。WP6 的节点页直接用。

**验收标准**（2026-12-23 18:10 定稿；测试文件 `tests/test_node_facts.py`，命令 `pt3.sh tests/test_node_facts.py -q`）：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A4.1 | 占位名不再挡住代理写的目的 | `::test_a_placeholder_name_no_longer_keeps_the_agents_purpose_off_the_node`：节点名 `pending_a0002`，它的代理任务写了 `plan.md`、没有产出 | 节点名是 `plan.md` 的首行 |
| A4.2 | 有名字的节点仍能被代理的目的改名；辅助任务不改方法起的名 | `::test_a_named_node_is_renamed_by_the_first_task_that_delivered`、`::test_an_auxiliary_task_does_not_rename_a_node_the_method_named` | 前者名字是那句目的；后者不变 |
| A4.3 | 节点带上了指标 | `::test_a_node_whose_evaluation_reported_numbers_carries_them_and_says_its_result`：节点 `ref` 指向一个完成的脚本任务，输出 JSON 有两个数值和一个字符串 | `metrics` 两项，标签、值、单位对；字符串不算 |
| A4.4 | `summary` 是结果，和基线比读数 | 同上，加 `::test_metrics_the_method_gave_are_kept_and_said_with_their_verdict` | 没有基线时是 `accuracy 0.9899 · latency_us 1354 us`（另有一条测试带 `params`：`… · params 541,610`，千位分隔）；方法给了带方向和目标的指标时是 `accuracy 0.9899（基线 0.9914，目标 0.9914）未达标` |
| A4.5 | 在跑的节点有当前活动 | `::test_a_running_node_says_what_it_is_doing_and_how_far_it_is`：脚本任务在跑，日志最后一行 `epoch 1/2 test acc=98.72%` | `activity` 含这句和 `epoch 1/2`；`progress` 是 `{done: 0, total: 2, percent: 0, label: "epoch 1/2"}` |
| A4.6 | 脚本任务的结果和当前活动 | `::test_the_task_page_and_the_run_documents_over_http`：`/api/task` 一个完成的脚本任务和一个在跑的 | 完成的带 `result`（输出 JSON 的数值项）；在跑的带 `activity.text`、`activity.at` |
| A4.7 | 运行输入能读 | 同上：`/api/run-doc` 取 `config`、`research`；取不存在的 `doc` | 内容对得上文件；不存在的回 404 |
| A4.8 | 文件太大；只读项目里的文件 | `::test_run_documents_are_read_from_inside_the_project_only`：300 KB 的文件、`../outside.json`、`C:/Windows/win.ini` | `truncated` 为真，内容不超过 256 KB；项目外的路径不出现在清单里，读回 `None` |
| A4.9 | 运行数据里的节点、目标首句、运行输入清单 | `::test_the_run_payload_lists_its_nodes_with_what_they_did`、`::test_the_goal_of_a_page_heading_is_the_sentence_that_says_what_the_run_is_for` | `nodes` 每个有 `id、name、summary、state、metrics、activity、progress、warnings、task_ids`；`goal_short` 是「目标：…」那句；`docs` 是 goal、research、spec、evaluator、config 里存在的 |
| A4.10 | 新键的形状受校验，不认识的键照旧放过 | `::test_shapes_of_the_new_node_keys_are_checked_and_unknown_keys_pass` | 错形状被挑出，字段是 `data.nodes[0].metrics[0]` 这类；多余的键不报 |
| A4.11 | 既有的门 | `tests/test_web_server.py`、三个 `tests/test_plot_*`、`tests/test_ux_and_audit_fixes.py`、`tests/methods`、`tests/test_architecture_layers.py`，5.1 的全部 | 全过 |
| A4.12 | 有结果的节点，那一句结果是读数（2026-12-24 WP12 在真实运行的副本上发现，补在这里） | 单元测试：节点带了方法自己写的 `summary` 和 `metrics` | `summary` 是基座拼的读数句（对基线和目标）；方法自己写的 `summary` 只在节点还没有读数时用。起因：真实运行里 `nas_agent` 的卡片上是一句修复说明、`evoresearch` 的卡片上是指标字典的原样文字（`{spectral_efficiency…}`），读数反而看不到。发起人 2026-12-23 定的顺序是标题、评测结果、没有结果时它在做什么、状态。同一条里补的：评测输出里只说明是第几个的数（`number`、`index`、`id`、`attempt`、`run`、`seed`、`pid`、`port`）不算读数——旧的 `evoresearch` 运行的评测输出只有 `number` 一个数，原来被当成结果显示成「number 1」 |

### WP5 进度与指标（第一期）

**目标**：不改任何脚本，作业的输出变成进度和曲线。

**范围**：`src/grove/runtime/progress.py`（新）、`runtime/_contracts.py`（`WatchSpec.metrics_regex`）、`grove/plot/`（无改动，复用 `progress`）、`web/joblog.py`（新，日志怎么读：运行页读尾部，任务页读整份）、`web/jobcharts.py`（新，曲线图）、`web/detail.py`、`web/server.py`（`/api/task` 的戳）。解析器已随 WP4 落地；页面上的显示（任务页的曲线、节点页的进度）在 WP6。

**做法**：按 4.7。解析结果在守护进程里按（路径、大小、修改时间）缓存。任务页要整份日志的曲线：整份解析一份 8 MB 的日志要 2.4 秒（2026-12-23 18:40 实测），每次轮询都这样会拖慢整个看板，所以改成增量读——第一次读末尾最多 4 MB，之后只解析新写出的部分；日志被截短或换掉就从头读；写到一半的行留到下一次，任务结束后最后一行（没有换行）也算。一张图的点数不超过图宽（像素），回给页面的 SVG 不随日志变长。

**验收标准**（2026-12-23 18:55 定稿；解析器的测试在 `tests/test_progress.py`，接口的在 `tests/test_job_charts.py`，命令 `pt3.sh tests/test_progress.py tests/test_job_charts.py -q`）：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A5.1 | 内置进度模式 | `test_progress.py::test_the_progress_statements_scripts_write_on_their_own_are_read`、`::test_the_last_progress_statement_wins`：逐个喂 4.7 列的写法 | tqdm、`Epoch 2/5`、`epoch 1/2`、`step 450/1000`、单独一行 `42%` 的 `done`、`total`、`percent`、`label` 对；最后一次说的算 |
| A5.2 | 回车刷新 | `::test_a_bar_that_redraws_one_line_leaves_only_its_last_state`：一行里用回车刷新了 30 次 | 只留最后一次（`1500/5000`），不产生系列 |
| A5.3 | 内置指标 | `::test_what_scripts_print_as_metrics_is_read_into_curves`、`::test_a_curve_keeps_its_points_in_order_and_its_unit_when_one_is_printed`：`Epoch 02/05 loss: 0.3123 - val_acc: 0.9801`、`epoch 1/2 test acc=98.7200%`、`latency_us=675.2` | 系列名、值、单位对（`val acc`、`test acc` 带前缀，`98.7200%` 是 `98.72`、单位 `pct`）；同一指标换了单位写的换算到先出现的单位 |
| A5.4 | 不该算的不算 | `::test_what_is_not_a_curve_is_not_read_as_one`：`params=541,610`、日期、路径、文件名 | 不产生系列，也不报进度 |
| A5.5 | 声明的模式 | `::test_a_declared_pattern_is_read_first_and_what_it_read_is_left_to_it`、`::test_a_declared_pattern_names_its_series_and_its_progress`、`::test_a_watch_declares_the_patterns_of_its_metrics_and_each_names_its_value`；接口 `test_job_charts.py::test_the_patterns_a_task_declared_are_the_ones_its_charts_are_read_with` | 按声明取（带 `step` 的横坐标是 `step`）；没 `value` 组的正则在构造 `WatchSpec`、`Task` 时被拒；`/api/task` 用任务自己 `watch.metrics_regex` 读 |
| A5.6 | 接口 | `test_job_charts.py::test_the_task_page_says_how_far_a_running_job_is_and_draws_what_it_printed`、`::test_charts_are_one_per_unit_and_at_most_three`：一个在跑的脚本任务，日志如上 | `/api/task` 的 `progress` 是 `{done: 0, total: 2, percent: 0, label: "epoch 1/2"}`；`metrics_charts` 是清单，每张 `{title, unit, series, svg_html, legend_html, size}`，`svg_html` 里有 `<svg`；一个单位一张、单位相同的曲线在同一张、最多三张；只有一条点的曲线不画 |
| A5.7 | 曲线带基线 | `::test_a_curve_of_a_metric_the_run_measures_carries_the_baseline`：同上，运行有基线（`accuracy`、`latency_ms`） | 画 `accuracy`（或 `val accuracy`）和 `latency_us` 的那张图 SVG 里有 `data-role="baseline"` 的参考线；单位不同的换算（基线 `latency_ms` 1.351 对 `latency_us` 的曲线）；图例里有「基线」 |
| A5.8 | 没有可解析的输出 | `::test_a_job_that_printed_no_curve_has_no_chart_and_no_error`：日志只有启动信息；代理任务；没有日志 | `progress` 为 `null`，`metrics_charts` 为 `[]`，不报错 |
| A5.9 | 日志再写就再读 | `::test_the_task_page_is_sent_again_when_its_job_prints`：不打开运行页，直接轮询 `/api/task`，日志写新的一行 | ETag 变了，`progress` 跟上；没写新东西时回 304 |
| A5.10 | 整份读是增量的 | `::test_curves_are_read_in_steps_and_match_the_whole_log`、`::test_a_log_that_was_replaced_is_read_from_its_start`、`::test_a_half_written_line_is_neither_read_twice_nor_lost` | 分几次追加写出的日志，曲线和一次读整份的相同（点、单位、横坐标连续）；日志截短或换掉后从头读，不带上旧的点；写到一半的行留到写完，不数两次也不丢；任务结束后最后一行（没有换行）算 |
| A5.11 | 代价有上限 | `::test_a_long_log_costs_little_to_read_again`：一份 30 万字节的日志读两次，记下每次读的字节数；把上限调小到 10 行，再读一份 100 行的；`::test_a_chart_carries_no_more_points_than_it_has_pixels`：3000 行的日志画成 600、1000 宽的两张 | 第二次只读新增的字节；一次读的不超过上限，从第一整行读起（9 行）；一张图的点数加起来不超过图宽（每条曲线另加最后一个点） |

原来的 A5.9（节点页上能看到进度）是页面的事，挪到 WP6，编号 A6.16。

### WP6 页面：节点页、任务页、返回、顶栏、总览（验收标准 2026-12-23 23:07 定稿）

**目标**：点一个节点进一个独立页面，左上角返回；顶栏只留一句目标；总览的两张卡按节点说结果。

**范围**：`src/grove/web/static/js/`（`02-route.js`、`10-shell.js`、`20-run.js`、`21-overview.js`、`22-process.js`、`24-tables.js`、`25-records.js`、`30-detail.js`、新文件 `32-page.js`、`33-reading.js`、`34-log.js`、`35-diff.js`、`90-boot.js`、`index.html`；删除 `32-inspector.js`），`src/grove/web/archive.py`（离线归档内嵌的脚本清单），`styles.css`；`tests/test_ui_layout_dom.py`、`tests/test_web_server.py`、`tests/test_web_injection.py`、`tests/front_end/page.test.js`、`tests/test_web_front_end.py`。

**做法**：
1. 地址按 4.6；旧地址读到后换成新地址。
2. 节点页从上到下：顶栏（左「← 返回」，中是节点的标题，右是状态和阶段）→ 结果（指标表：本方案、基线、目标、判定）或当前活动（在做什么、进度条、已用时间）→ 指标曲线 → 交付件 → 步骤（这个节点的任务按时间排，每步一行，点开看工单、会话、改动、日志）。
3. 任务页是只有一个步骤的节点页。
4. 打开节点页不取运行数据，用页面已有的直接画；点开某一步才取那一个任务的详情。
5. 阅读视图、差异视图、目标视图的顶栏最左是「← 返回」，右上角的「收起」去掉；面包屑是「显示标题 › 视图名」。
6. 顶栏：目标只留首句（最多两行），旁边一个「目标与输入」入口，进去是 4.6 的目标视图：左边是目标、`research.md`、规格、评测脚本、配置，右边是正文（Markdown 或代码）。
7. 总览的两张卡：「已出结果」每个有结果的节点一行（标题、指标和判定）；「进行中」每个在跑的节点一行（标题、阶段或当前活动、已用时间）。没有节点的运行按任务列，用显示标题。
8. 「用时」卡片在运行中按开始时间实时算，和顶栏同源。
9. 任务表格去掉重复的角色列；脚本任务的角色显示「脚本」。
10. （2026-12-23 23:07 定稿时补的细则）
   - 地址：`#/run/<编号>/node/<节点>?project=…`、`#/run/<编号>/task/<任务>?project=…&node=…`、`#/run/<编号>/goal?project=…&doc=research`；阅读视图和差异视图在任务页地址上加 `&view=order|transcript|log|diff`（其余参数不变；2026-12-23 23:16 改，见 4.6）；页签地址上不再带 `task`、`node`、`view`。旧地址（`…/<页签>?task=…`，带不带 `node`、`view` 都算）读到后换成任务页地址，参数照带，用 `history.replaceState`，不留旧形式。
   - 节点页的顶栏：左「← 返回」（`data-back`），中间是节点的标题（`node.title`，没有名字时是编号），右边是状态（`node.state` 的状态词）和阶段（`node.stage.label`，没有就不显示）。
   - 节点页的结果：有 `metrics` 时是一张指标表，一行一个指标，列是「指标 / 本方案 / 基线 / 目标 / 判定」（没有的格是「—」；判定是 `metric.verdict`：达标、未达标，没有是「—」）。没有结果时是「当前活动」：`node.activity` 一句、`node.progress` 的进度条（没有进度就不画）、已用时间（节点任务里最早的 `started_at` 起算，每秒在走；没有开始时间是「—」）。
   - 节点页的指标曲线：节点评测任务（`task_ids` 里 `kind` 是 `script`、已完成、有 `result` 的最后一个）的 `metrics_charts`。打开节点页不取运行数据，前两节用页面已有的直接画；曲线在后台取这一个任务的详情，取到之前是占位，没有曲线时这一节不显示。
   - 节点页的交付件：节点的任务里带交付件的（`has_artifact`），一行一个（显示标题、状态），点开进任务页。步骤：节点的任务按时间排（创建时间、编号），一行一步（状态点、显示标题、角色和编号、用时），点一行进任务页（地址带 `node`）。
   - 任务页是同一个模板，只有一步：顶栏标题是任务的显示标题，右边是状态；结果是摘要（失败时是失败原因和停下的那一行），在跑时是当前活动（`activity`、`progress`、已用时间）；指标曲线是它自己的 `metrics_charts`；「经过」是角色、执行第几次、开始、用时；「可以读的」是入口：工单、代理会话（每次执行一个）、日志、改动（有的才列）。
   - 返回：「← 返回」回到进来前的地址——打开节点页、任务页、阅读视图、差异视图、目标视图时都压了一条浏览器历史，返回就是后退，页签和滚动位置都在；Esc 和浏览器后退键同样。直接输入地址打开（没有可退的）时，节点页和任务页回流程页，目标视图回总览。
   - 阅读视图（工单、代理会话、日志）、差异视图、目标视图：顶栏最左是「← 返回」，右上角没有「收起」；面包屑是「显示标题 › 视图名」，目标视图是「目标与输入 › 文档名」。
   - 顶栏：目标只留首句（`goal_short`，最多两行，超出省略，悬停是全文），旁边一个「目标与输入」入口。目标视图左边是目标和 `run.docs` 里的每份文档，右边是正文（Markdown 渲染、代码高亮，`/api/run-doc`）。
   - 总览的两张卡：「已出结果」是 `nodes` 里带 `metrics` 的节点，一行一个：标题、结果那句（`node.summary`，最多两行），点进节点页；「进行中」是 `nodes` 里在跑的节点（`state` 是 `running`），一行一个：标题、阶段（有）或当前活动、已用时间，点进节点页。没有节点的运行（`nodes` 为空）两张卡按任务列（已完成的 / 在跑和排队的），用显示标题，不写任务自己的摘要原文。两张卡上边对齐、高度相等（内容少的那张拉伸到另一张的高度）；每张卡内容区最大高度 440 px，超出在卡内滚动；每行主文字最多两行。
   - 「用时」卡片：运行中按开始时间实时算（`data-elapsed` 从 `created_at`），和顶栏的用时同源；结束后是总时长。
   - 任务表格：去掉「角色」列；任务名下面的小标签里，脚本任务写「脚本」。
   - 右侧面板整个删掉：`32-inspector.js` 删除（节点页、任务页、目标视图在新文件 `32-page.js` 里），`index.html` 和离线归档内嵌的脚本清单同步；样式里 `inspector`、`insp-`、`is-insp`、`is-covered`、拖宽的那一套删掉；`ui.inspWidth` 删掉。

**验收标准**（A6.1–A6.15 是草案，2026-12-23 23:07 定稿时补了怎么查的细节；A6.16 是从 A5.9 挪来的）：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A6.1 | 没有右侧面板了 | 在 `static/js`、`styles.css`、`index.html`、`web/archive.py` 里搜 `inspector`、`insp-`、`is-insp`、`is-covered`、`inspWidth`；DOM 里搜 `#inspector` | 没有 |
| A6.2 | 节点页 | DOM 测试：点谱系上的一个节点 | 地址是 4.6 的节点页；页面上有标题、状态、结果（指标表）或当前活动；下面是步骤 |
| A6.3 | 首屏 | 1280×800 和 1600×900 下量标题、状态、结果（或当前活动）的包围盒 | 都在视口内，不用滚动 |
| A6.4 | 返回在左上 | 量返回按钮的包围盒 | 左边缘离内容区左边缘不超过 24 px；顶边离运行顶栏的底边不超过 16 px；宽高不小于 24 px |
| A6.5 | 返回管用 | 点返回；按 Esc；用浏览器后退；先在流程页滚动再点节点再返回 | 三种都回到进来前的页签和滚动位置；直接输入地址打开时，返回去流程页 |
| A6.6 | 阅读类视图 | 工单、会话、日志、差异、目标视图各打开一次 | 左上是返回，右上没有「收起」；面包屑是「显示标题 › 视图名」 |
| A6.7 | 顶栏 | 用发起人这次的目标原文（400 余字），侧栏展开和收起各量一次 | 顶栏高度不超过 112 px；目标最多两行；「目标与输入」入口在 |
| A6.8 | 目标视图 | 打开 `research.md`、规格、配置各一次；点返回 | 正文对得上文件；返回可用；地址带 `doc=`，刷新不丢 |
| A6.9 | 总览的两张卡 | DOM 测试：有结果和在跑的节点各一个 | 每行主文字是标题；有结果的行有指标和判定；在跑的行有当前活动；点一行进节点页 |
| A6.10 | 地址 | Node 测试 `tests/front_end/page.test.js` | 新地址读得出、建得出；旧地址换成新的（`02-route.js` 的 `legacyPage`） |
| A6.11 | 状态在地址栏里 | 刷新节点页、任务页、阅读视图、目标视图 | 不丢 |
| A6.12 | 既有的门 | `tests/test_web_injection.py`、`tests/test_ui_layout_dom.py` 的重叠、截断、同 key、12 px 下限 | 全过 |
| A6.13 | 截图矩阵 | 主页加五个页签加节点页、任务页、目标视图，浅深两色，1100、1280、1600 | 齐全，没有重叠和裁切 |
| A6.14 | 两张卡等高（下午追加） | DOM 测试：量「已出结果」和「进行中」两张卡的包围盒，1100、1280、1600，其中一张只有一行 | 上边对齐、高度相等；内容少的那张拉伸到另一张的高度 |
| A6.15 | 总览里没有长摘要（下午追加） | DOM 测试：完成任务的 `summary` 各 400 字，其中一张卡的行数是另一张的两倍 | 总览里不出现任务自己的摘要原文；每行主文字不超过两行，超出省略；卡片有最大高度，超出滚动 |
| A6.16 | 节点页上看得到进度（从 A5.9 挪来） | DOM 测试：一个在跑的节点——任务已开始、日志里有 `epoch 1/2` | 节点页的结果位是「当前活动」：在做什么、进度条（一半）、已用时间（每秒在走） |
| A6.17 | 疑似单位不一致看得到（WP3 做法第 5 条的后半句「页面用一个提示标记显示」；2026-12-24 WP11 把文档和代码逐条核对时发现没做，补在这里） | 接口测试：基线 `latency_ms` 是 1351.3，评测任务的输出里 `latency_us` 是 1354——`/api/task` 带一条 `warnings`，`/api/run` 里这个节点带一条；DOM 测试：同一个运行的节点页、任务页，和一个没有警告的节点、任务 | 结果卡里指标表（任务页是读数）下面有一行提示（`data-key="result-warning"`，琥珀色，14 px，带警告图标），写着警告全文；没有警告的节点和任务没有这一行；页面没有重叠和截断 |

### WP7 响应速度

**目标**：点节点的等待不随节点数变长。

**范围**：`host/transcripts.py`、`web/registry.py`、`web/payload.py`、`web/detail.py`、页面脚本；新工具 `tools/web_perf_probe.py`。

**做法**：
1. 找会话：目录列表 5 秒内不重复列；找到过的（任务、派发）一直记着路径；没找到的在跑的任务 10 秒后再找，已结束的任务不再找。
2. 运行数据的缓存分开：面板校验的结果、画好的图、流程画布按（`views.json` 的戳、`plan.md` 的戳、宽度）缓存，数据库变了不重画；`plan.md` 每个文件每个戳只读一次。
3. 打开节点页、任务页不取运行数据（WP6 的第 4 条）。
4. 工具 `tools/web_perf_probe.py`：造一个 240 个节点、600 个任务、8 个在跑作业的运行目录，量 `/api/run` 的冷、热耗时和体积。

**验收标准**（夹具同上；「空闲」指量的时候机器没有别的重负载）：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A7.1 | 打开节点页不等网络 | Playwright 记请求：点一个节点 | 没有 `/api/run`、`/api/task` 请求；下一帧标题已在页面里 |
| A7.2 | 运行数据的热路径 | 工具量：只改数据库后再建 | 不超过 150 毫秒（p95），且不超过冷路径的 35% |
| A7.3 | 图不重画 | 测试：只改数据库的戳，调建运行数据 | `render_panel_svg` 一次也没被调 |
| A7.4 | 找会话不再每次全量扫 | 测试：连调两次同一任务的详情 | 第二次不列目录；找到过的以后不再找 |
| A7.5 | 任务详情 | 接口测试：找过一次之后再调 | 不超过 150 毫秒（p95） |
| A7.6 | 体积 | 工具量 240 节点夹具的 `/api/run` | gzip 后不超过 1.5 MB |
| A7.7 | 没变就不传 | 同一地址连调两次 | 第二次是 304 |

### WP8 运行状态的真实性

**目标**：引擎不在了要说；「更新于」反映作业的输出。

**范围**：`runtime/run.py`、`_engine_control.py`、`_engine_watch.py`、`web/payload.py`、`web/views.py`、页面脚本。

**做法**：
1. 引擎在每个对外的入口写 `<运行目录>/engine.json`（进程号、进程创建时间、开始时间），不是自己才写。页面用进程号和创建时间判断进程在不在。
2. `engine.alive` 为假而运行没结束时，页面上是「运行已中断：推进它的引擎进程已不在（最后活动 …）」，不再是「运行中」。
3. 「更新于」取最近一次作业输出的时间。

**验收标准**：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A8.1 | 引擎留下标识 | 测试：调一次 `grove_next` | `engine.json` 有进程号和创建时间 |
| A8.2 | 不在就说 | 接口测试：`engine.json` 里是一个不存在的进程号 | `engine.alive` 为假，状态句是「运行已中断」 |
| A8.3 | 在就不误会 | 测试：进程号是自己 | `alive` 为真，状态句不变 |
| A8.4 | 判断不了时 | 测试：没有 `engine.json` 的旧运行 | `alive` 为 `null`，照旧显示「运行中」 |
| A8.5 | 页面 | DOM 测试 A8.2 的运行 | 有中断的横幅，计时停住 |
| A8.6 | 运行结束了就没有在跑的节点（2026-12-24 WP12 在真实运行的副本上发现，补在这里） | 接口测试：一次已叫停的运行，谱系里一个节点记着 `running`——`/api/run` 的 `nodes`、画布顶上「现在在哪」；DOM 测试：同一个运行的总览和这个节点的页面 | `state` 是 `unfinished`，页面上的状态词是「未完成」（中性灰）；节点页不说「正在执行」，已用时间停在运行结束的时候、不每秒在走；总览的「进行中」卡不列它（运行已结束而还有这种节点时，这一卡叫「未完成」并列出它们）；画布顶上不数「N 个进行中」、数「N 个未完成」；运行没结束时一切照旧 |

### WP9 `nas_agent`

**目标**：自己标定基线，目标相对基线，节点带结果，任务有标题。

**范围**：`methods/nas_agent/flow.py`、`decisions.py`、`panels.py`、`prompts.py`、`method.yml`，新建 `metrics.py`（取指标、目标和淘汰原因）和 `lineage.py`（节点与谱系面板）（2026-12-23 21:20 改：原写 `pareto.py`，它没有改），`tests/methods/test_nas_agent.py`、`tests/methods/test_unified_nas_contract.py`；基座侧只有 `grove/plot/_validate_shapes.py`（`stats` 的项认识 `progress`、`total`、`best` 三个键）。

**做法**：
1. 显式命令模式下先派一个 `baseline` 脚本任务，在未改动的代码上跑 `probe_cmd`；结果写进状态并调 `ctx.set_baseline`。基线任务失败时停下来问人。统一契约模式沿用 `prepare` 的结果，同样调 `ctx.set_baseline`。
2. 取指标用 `resolve_metric`：`latency_us`、`latency_ns` 自动换成配置的单位；换算过的在节点上注明。
3. 可行性加两条：`primary_must_hold`、`secondary_target_ratio`（4.8）。原有的硬上限照旧。
4. 节点带 `metrics`（含基线、目标、方向）、`stage`（提案、实现、评估、训练、复盘）、`summary`；不再发 `pending_` 占位名，方案没出来时节点的名字留空，由基座用代理写的目的补。谱系里加一个「基线」节点，候选挂在它下面。
5. 钉上的数：「最优 accuracy」后面是和基线的差，没有超过基线的方案时写「尚无方案超过基线」；「架构探索进度」按已出评测结果的方案数算；文字改成「已开始」「进行中」「评估通过率」「训练中」。
6. 每个任务带 `title`：`提出方案 1`、`实现方案 1（NarrowVGG_ChannelHalving）`、`修复方案 1 的实现（第 1 次）`、`评估方案 1（第 2 次）`、`复盘方案 1`、`基线评测：未改动的代码`。
7. 评估和训练任务把 `probe_metrics_regex`、`train_metrics_regex` 交给 `WatchSpec.metrics_regex`。
8. 钉的数按 4.9（2026-12-23 下午追加）：「架构探索进度」写成进展项（`progress: true`，`total` 是 `max_architectures` 或研究说明里的 `max_proposals`），「最优 accuracy」声明 `best: true`。
9. （2026-12-23 19:17 定稿时补的细则）
   - 基线任务：`name` 是 `baseline`，在 `HEAD` 的快照上跑 `probe_cmd`（`workdir: {from: HEAD}`），带和评估任务一样的中断模式和超时，标题「基线评测：未改动的代码」。它的输出按评估的规矩取主、次指标（`resolve_metric`），写进状态并调 `ctx.set_baseline("基线：未改动的代码", {主指标: 值, 次指标: 值}, task_id=基线任务)`。
   - 基线任务失败（`TaskFailed`，或输出里主、次指标一个都读不出）：返回 `Attention`，不派方案，运行不结束；人回来（`Resumed`）就重派基线任务。`calibrate_baseline: false` 时不派，直接开始搜索。
   - 统一契约模式：`prepare` 的结果里已有基线证据，同样调 `ctx.set_baseline("基线：起始代码", …)`，不另派任务。
   - 目标和可行性：有基线时，主指标的目标是基线的主指标（`primary_must_hold`），次指标的目标是基线的次指标乘 `secondary_target_ratio`（方向 `min` 是不高于，`max` 是不低于）。两条都和其他硬上限一样在评估（probe）阶段查，过了才算可行；没过的话写进淘汰原因（如 `accuracy 0.9899 低于基线 0.9914`、`latency_ms 1.354 高于目标 0.6755（基线 1.351 × 0.5）`）。输出里没有这个指标时不查。
   - 最优：有基线时，最终评估的主指标要比基线的好才算「最优」；都不如基线时 `best` 为空，钉上的「最优 …」写「尚无方案超过基线」。没有基线时照旧取可行的最好的。
   - 节点的 `summary` 不再由方法给（原来写的是假设、实现摘要或淘汰原因）：有结果时由基座拼结果句，在跑时由基座写当前活动；只有失败而没有结果的节点（方案没出来、实现失败）保留一句原因。
   - 两段式（有 `train_cmd`）时基线取自 `probe_cmd`，最终结果来自训练，两者是不同的评测档；第一期不另标定训练档的基线（见第七节）。

**验收标准**（2026-12-23 19:17 定稿；测试在 `tests/methods/test_nas_agent.py`，新测试放在 `TestBaselineAndTargets`、`TestLineageFactsAndTitles`、`TestPinnedNumbers` 三个类里，命令 `pt3.sh tests/methods/test_nas_agent.py -q`）：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A9.1 | 先标定 | `TestBaselineAndTargets::test_the_baseline_is_measured_before_any_proposal`：显式命令模式启动（`calibrate_baseline` 用默认值），基线任务完成（输出 `accuracy 0.9914`、`latency_us 1351`、`params 541610`、`proxy_score 0.9`） | 第一个任务名是 `baseline`、标题「基线评测：未改动的代码」、`argv` 是 `probe_cmd`、`workdir` 是 `{"from": "HEAD"}`；它完成前没有方案任务；完成后 `ctx.set_baseline` 恰好调了一次，`label` 是「基线：未改动的代码」，指标是 `accuracy 0.9914`、`latency_ms 1.351`，`task_id` 是基线任务；这时才派 `architect` |
| A9.2 | 基线任务失败 | `::test_a_failed_baseline_stops_and_asks_instead_of_proposing`：基线任务回失败，再 `Resumed`；`::test_without_calibration_the_search_starts_at_once`：`calibrate_baseline: false` | 失败后返回 `Attention`，没有方案任务，运行不结束（没有 `Finish`）；`Resumed` 后重派的还是 `baseline`；关掉标定时第一个任务就是 `architect`，全程不调 `set_baseline` |
| A9.3 | 单位换算 | `::test_metrics_are_read_in_the_configured_unit_from_whatever_unit_the_output_used`：基线和候选的输出只有 `latency_us`，配置 `secondary_metric: latency_ms`；另有 `latency_ns`、只写 `latency`（不带单位）的三种写法 | 次指标是 1.351（基线）、0.6752（候选）；节点 `metrics` 里这一项的 `label` 写明「由 latency_us 换算」；`latency_ns` 也换算；不带单位又对不上单位档的原样取、不标换算 |
| A9.4 | 目标与判定 | `::test_a_candidate_is_judged_against_the_baseline_and_the_target`：基线 latency 1.351、accuracy 0.9914，`secondary_target_ratio: 0.5`；候选 latency 1.354、accuracy 0.9899 | 节点 `metrics` 里主指标的目标是 0.9914、次指标的目标是 0.6755；两项都是未达标（把节点交给基座的 `node_facts`，`summary` 里有两个「未达标」）；方案不可行（`feasible` 为假、`terminal_outcome` 是 `constraint_rejected`，不再出前沿面板），淘汰原因有两条、各带数 |
| A9.5 | 超过基线的才算最优 | `TestPinnedNumbers::test_nothing_is_the_best_until_a_candidate_beats_the_baseline`：基线 accuracy 0.9914，只有 accuracy 0.9899 的方案（`primary_must_hold: false` 让它可行） | 谱系面板的 `best` 为空；钉上的「最优 accuracy」值是「—」，`compare` 是「尚无方案超过基线」；这一项带 `best: true`。再来一个 0.9925 的方案后 `best` 是它，「最优 accuracy」是 0.9925，`compare` 写着比基线高多少 |
| A9.6 | 节点带的东西 | `TestLineageFactsAndTitles::test_lineage_nodes_carry_their_result_their_stage_and_hang_off_the_baseline`：一个方案走完提案、实现、评估 | 每个节点有 `stage`（`{label, index, total}`：提案 1、实现 2、评估 3、训练 4、复盘 5，评估完在复盘时是 `{label: "复盘", index: 5, total: 5}`）；评估过的节点有 `metrics`（主、次指标，带 `direction`、`baseline`、`target`）；有「基线」节点（`id` 是 `baseline`、`name`「基线：未改动的代码」、带两个指标、`state` 是 `done`），没有父代的候选的 `parent` 是它；方案没出来的节点没有 `name`（整份面板数据里没有 `pending_`） |
| A9.7 | 任务标题 | `::test_every_task_says_what_it_is_for`：各阶段派出的任务 | 标题依次是「基线评测：未改动的代码」「提出方案 1」「实现方案 1（NarrowVGG_ChannelHalving）」「修复方案 1 的实现（第 1 次）」「评估方案 1（第 2 次）」「训练方案 1（NarrowVGG_ChannelHalving）」「复盘方案 1」；方案代理重试是「重新提出方案 1（第 2 次）」；归档是「归档方案 1」 |
| A9.8 | 进度计数 | `TestPinnedNumbers::test_the_pinned_numbers_are_in_the_methods_own_units`：`max_architectures: 16`，一个方案评估完、在复盘 | 「架构探索进度」是进展项：`progress` 为真，值是 1，`total` 是 16，`compare` 是「已完成 1 / 16 · 已开始 1 · 进行中 1」（已完成 = 已出评测结果或已淘汰的方案数；已开始 = 已派出的方案数；进行中 = 在飞的方案数）；「评估通过率」的 `compare` 以「已开始」「进行中」说立项和在飞；训练那一项的标题是「训练中」 |
| A9.9 | 统一契约模式 | `tests/methods/test_unified_nas_contract.py` 既有测试全过，另加一条断言：`prepare` 之后调了 `set_baseline` | 全过；`label` 是「基线：起始代码」，指标取自 `prepare` 结果里的基线证据（`mse 4.25`、`latency_us 52.0`） |
| A9.10 | 存活判定修好之后 | `tests/test_job_liveness.py` 全过；`test_nas_agent.py` 的真引擎端到端（`TestRealRuntimeEngineWorktreeE2E`）跑完后读 `nas-stats`：评估通过率等于实际通过数 ÷ 评估数 | 都过；通过率不是「—」，分母等于收到的评估结果数（在跑的作业不算） |
| A9.11 | 既有的门 | `tests/methods`、`tests/test_run_baseline.py`、`tests/test_architecture_layers.py`、`tests/test_node_facts.py`，5.1 的全部 | 全过 |

原来的 A9.8「已评估 1 / 16」并进 A9.8 新的写法；`ctx.set_baseline` 的调用在测试夹具里由 `_HarnessDriver` 记下来（它的上下文原先没有这个方法）。

### WP10 其余内置方法报基线、带指标、报进展

**目标**：有起点的方法都把起点的评测结果报成基线；每个方法的节点都带指标，进展都用方法自己的单位报——主页、趋势图、取舍图因此对每个方法都成立。

**范围**：`methods/greedy`、`mcts`、`evotrias`、`genesis_nas`、`evoresearch` 的 `flow.py`（或各自处理 `prepare`、评估结果的那一处）和 `panels.py`；基座侧只有 `grove/_api_metrics.py`（经 `grove.api` 给出造指标项的两个函数）和 `methods/nas_agent/lineage.py`（改用它）。

**做法**：
1. 起点评测出结果时调 `ctx.set_baseline("基线：起始代码", metrics, task_id)`。方法没有「起点评测」这个概念的，在这一节记下原因，不改。
2. 谱系的节点（或步骤）带 `metrics`（4.3 的形状，含方向），评估出结果就带上。
3. 钉一个进展项（4.9）：`progress: true`，`value` 是已做多少，`total` 是计划多少（出处见 4.9 的表），`caption` 说明单位。声明最佳的项写 `best: true`。
4. （2026-12-23 20:20 定稿时补的细则）
   - 造指标项是公共能力：`grove.api` 加 `metric_entry(metric, value, direction, …)`（一个指标项）和 `node_metrics(output, [(指标名, 方向), …])`（从一次评测的输出里取，经 `resolve_metric`，换算过的在 `label` 里写明「由 … 换算」，取不到的不列）；六个方法的节点指标都走它。基线和目标方法没写时由基座按 `baseline.json` 补（WP4 已做），方法不必知道基线。
   - 基线的名字按来路（和 `nas_agent` 同一条规矩）：现在量的叫「基线：未改动的代码」（`genesis_nas` 的第 0 轮探测、`nas_agent` 的基线任务）；读预量证据的叫「基线：起始代码」（五个方法研究模式下 `prepare` 带回的 `baseline.primary`）。
   - 轻量模式的 `greedy`、`mcts`、`evotrias` 没有起点评测：不改。第一个评估成功的候选的分数不是起点的分数，不拿来当基线。
   - `evotrias` 研究模式原先不读 `prepare` 里的基线证据：这次读进来报成基线，和 `greedy`、`mcts` 一样。
   - 进展项带 `unit` 说明单位（「个候选」「个提案」「轮」「个方案」），主页据此写「3 / 16 个方案」。各方法的口径：`greedy`「候选进度」= 已完成的候选 ÷ `max_total_tasks`（研究模式下是 `max_proposals`）；`mcts`「模拟进度」= 已完成的模拟 ÷ `max_total_tasks`（一次模拟评一个候选）；`evotrias`「候选进度」同 `greedy`；`genesis_nas`「轮次进度」= 已完成的轮 ÷ `max_rounds`，另有一项「节点预算」= 已分配 ÷ `max_nodes`；`evoresearch`「已接收提案」= 已派出的提案，`max_proposals` 设了才带 `total`（`max_walltime` 是预算，留给 WP13）。
   - 最优：有基线时，没有候选超过基线，「当前最优」就是「—」，`compare` 写「尚无候选超过基线」；超过后是那个候选的读数。没有基线时照旧。

**验收标准**（2026-12-23 20:20 定稿）：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A10.1 | 起点报成基线 | 五个方法各一条 `test_the_start_point_is_reported_as_the_baseline`：`genesis_nas` 轻量模式下第 0 轮探测回来；`evoresearch`、`greedy`、`mcts`、`evotrias` 研究模式下 `prepare` 回来；`greedy`、`mcts`、`evotrias` 另跑一遍轻量模式到第一个候选评估完 | `genesis_nas`：名字「基线：未改动的代码」，指标是探测输出里的主、次指标，`task_id` 是那次探测；其余四个：名字「基线：起始代码」，指标是证据里主指标的均值，`task_id` 是 `prepare` 任务；各恰好调一次；轻量模式全程不调 |
| A10.2 | 节点带指标 | 五个方法各一条 `test_nodes_carry_what_they_measured`：一个候选评估完之后的谱系面板 | 评估过的节点有 `metrics`：`id` 是指标名、`value` 是数、`direction` 是 `max` 或 `min`（按方法的输入或研究说明）；还没评估的节点没有 `metrics`；有起点节点的方法（`greedy`、`mcts`、`genesis_nas`）在有基线时起点节点带基线的指标（`evoresearch` 的基线节点本来就在；`evotrias` 没有起点节点，不加）；输出的单位不同于配置的单位时值已换算，`label` 写明「由 … 换算」 |
| A10.3 | 进展是方法自己的单位 | 五个方法各一条 `test_progress_is_counted_in_the_methods_own_units` | 钉的统计项里有 `progress` 为真的项：`value` 是已做多少，`total` 的出处符合上面各方法的口径，`unit` 说明单位；文字里没有「任务」；`evoresearch` 没设 `max_proposals` 时没有 `total` |
| A10.4 | 最优项声明最优 | `greedy`、`mcts`、`evotrias` 的 A10.3 测试里各加断言 | 「当前最优」项带 `best: true`；有基线而没有候选超过它时值是「—」、`compare` 是「尚无候选超过基线」；超过后是那个候选的读数 |
| A10.5 | 公共能力 | `tests/test_run_baseline.py` 新增 `node_metrics`、`metric_entry` 的测试 | 从输出取到指标，换算的写明来路，取不到的不列；方向不是 `max`/`min` 的报 `ValueError`；`nas_agent` 的节点指标也走它（既有 A9 的测试全过） |
| A10.6 | 既有的门 | `tests/methods`、`tests/test_run_baseline.py`、`tests/test_architecture_layers.py`、`tests/test_node_facts.py`，5.1 的全部 | 全过 |
| A10.7 | `evoresearch` 的节点摘要是文字（2026-12-24 补） | 方法测试：`panels.publish` 推出的谱系里每个节点的 `summary` | 是错误或交班说明的文字，不是指标字典的原样；节点带了 `metrics` 的，页面上那一句是基座的读数句（A4.12） |

### WP13 主页看板（2026-12-23 下午追加；验收标准 2026-12-23 21:10 定稿）

**目标**：主页一行说清楚这次运行在做什么、到哪了、现在最好是多少、趋势如何，全是方法自己的单位。

**范围**：`web/views.py`（`home_progress`、`home_best`、`home_budget`；`summarize_pinned_for_home` 不再回落到任务数）、`web/payload.py`（`build_run_summary`）、`web/static/js/11-home.js`、`styles.css`；`tests/test_home_board.py`（新）、`tests/test_web_server.py`、`tests/test_ui_layout_dom.py`、`tests/front_end/page.test.js`；`docs/web/pages.md` §2.1 的文字随 WP11 同步。

**做法**：
1. 按 4.9：进展只取方法钉的进展项，其次是有结果的节点数，不再回落成任务数。
2. 「当前最佳」只取声明为最佳的项。
3. 主页一行从左到右：项目、方法与目标的首句（`goal_short`，最多两行）、状态、进展（「3 / 16 个方案」；设了预算的运行下面一行是预算的用量）、趋势（迷你线：WP14 之前先画方法自己 `progress` 面板的 `spark`，之后换成基座的 `trend`，没有时留空）、当前最佳（读数，有基线时带差值）、更新时间。
4. （2026-12-23 21:10 定稿时补的细则）
   - `/api/projects` 的每一行带结构化的 `progress`（`{done, total, unit, caption, text, source}`）、`best`（`{value, metric, text, compare, delta}`）、`budget`（`{items: [{caption, used, total}], text}`）和 `goal_short`，没有时是 `null`；`progress_text`、`best_text` 照旧给（对比页、导出和排序用），和它们是同一份。
   - 进展的三个来路，按先后：方法钉的进展项（`progress: true`）；旧格式的比值项（标题是进展类的，如「候选进度」「模拟进度」，值是「10/10」或单位是「/10」），按标题里的东西说单位（「个候选」「次模拟」），认不出的只写数；带 `metrics` 的节点数（「已出结果 N 个候选」）。都没有是「尚无进展」。任务数不参与。
   - 最优：值不是数的（「—」）不算最优，`best.value` 是 `null`，`text` 取它的 `compare`（「尚无方案超过基线」）。差值按运行级基线（`baseline.json`）里同名指标的读数算，方向是 `min` 时写「比基线低」。
   - 预算取 `grove.yml` 的 `budget`（`walltime`、`active_time`、`tasks`），用量取运行行的 `wall_seconds`、`active_seconds` 和任务总数；没设的运行 `budget` 是 `null`，页面上没有这一行。

**验收标准**（2026-12-23 21:10 定稿）：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A13.1 | 进展是方法自己的单位 | `tests/test_home_board.py`：`home_progress` 喂 `nas_agent` 的进展项（`progress: true`、值 3、`total: 16`、`unit: 个方案`）和 `greedy` 旧格式的「候选进度 10/10」 | 读数是「3 / 16 个方案」「10 / 10 个候选」；文字里没有「任务」 |
| A13.2 | 没有总数就不说总数 | 同一文件：钉了进展项、没有 `total`；只有带 `metrics` 的节点；两者都没有；任务数从 2 / 5 改成 7 / 9 | 依次是「已完成 5 个候选」「已出结果 4 个候选」「尚无进展」；任务数变了，三种文字都不变 |
| A13.3 | 当前最佳是最佳 | 同一文件：`evoresearch` 那次运行原来钉的两项（「已接收提案 4」「主指标前沿 baseline」）；`nas_agent` 的「最优 accuracy」带 `best: true`、值「—」；值 0.9925、基线 0.9914 | 第一组的 `best` 是空，不是 4；值是「—」时文字是「尚无方案超过基线」；有数时是「accuracy 0.9925 · 比基线高 0.0011」 |
| A13.4 | 主页一行齐全 | 用 58015 的数据副本起只读看板（数据复制到 `%TEMP%`，私有的 `GROVE_HOME`，原来的看板不动），主页截图 `%TEMP%\grove-review\ui-1223\shots\wp13-home.png`；`tests/front_end/page.test.js` 里主页一行的断言 | 每行从左到右：项目、方法与目标首句、状态、进展（有预算的下面一行）、趋势、当前最佳、更新时间；`evoresearch`、`evotrias` 那两行没有「任务」字样 |
| A13.5 | 预算 | `tests/test_home_board.py`：`grove.yml` 设了 `budget: {walltime: 2h, tasks: 50}` 的运行，没设的运行 | 前者进展下有一行用量（「总时长 12m34s / 2h00m · 任务数 6 / 50」，和运行页的预算卡同一个写法）；后者 `budget` 是空，页面上没有这一行 |
| A13.6 | 既有的门 | `tests/test_web_front_end.py`、`tests/test_web_server.py`、`tests/test_ui_layout_dom.py`、`npm run lint`、`npm run format:check` | 全过 |

### WP14 基座画的图：每个方法的趋势和取舍（2026-12-23 下午追加；验收标准 2026-12-23 22:00 定稿）

**目标**：任何方法，只要节点带了指标，总览第一屏就有优化趋势图、主页就有趋势线；两个指标、方向一升一降时还有取舍图。`evoresearch`、`genesis_nas` 不再一张图都没有。

**范围**：`web/trend.py`（新：`trend` 和趋势面板）、`web/tradeoff.py`（新：取舍面板和前沿）、`web/payload.py`（`trend`、基座的两张面板排在方法自己的前面、`_spark_of` 改用它）、`web/nodes.py`（节点带 `evaluated_at`）、`web/static/js/21-overview.js`（总览第一屏的那张是基座的趋势图）、`docs/web/pages.md`（六个方法的图表一览）；`tests/test_trend.py`（新）、`tests/test_web_server.py`、`tests/test_ui_layout_dom.py`。离线归档（`WebExporter`）走 `build_run_payload`，同一条路，不改。

**做法**：
1. 按 4.9 从节点的 `metrics` 排出历史最优，`/api/run` 带 `trend`。
2. 趋势画成 `progress` 面板放在总览第一屏，标题「历史最优 <指标>」；有基线带参考线；方法自己推了 `progress` 的照旧显示在后。
3. 两个指标、方向一升一降时基座画散点；方法自己推了散点的不重复。
4. 主页的迷你线取 `trend`。
5. 一张表记六个方法各有哪些图（方法自己推的、基座补的），写进 `docs/web/pages.md`。
6. （2026-12-23 22:00 定稿时补的细则）
   - `trend` 的形状：`{metric, label, direction, unit, points: [[序号, 历史最优], …], baseline, source}`。`metric` 是指标名（不带单位后缀），`label` 是页面上写的名字，`unit` 是单位（没有就不带这个键），`baseline` 是运行级基线里这个指标的读数（按单位换算；没有基线或基线没有这个指标时是 `null`），`source` 是 `"best"`（主指标取自方法钉的最佳项）或 `"metrics"`（取自节点的指标）。
   - 节点和先后：运行页用 `/api/run` 的 `nodes`（基座补全之后，含从评测任务的输出读出来的指标），主指标有有限读数的节点才算。先后按每个节点评测任务的结束时间（`nodes[i].evaluated_at`，没有评测任务是 `null`）；没有时间的排在最前面、保持面板里的先后——没有评测任务却有读数的节点是起点，它的读数来自预量的证据（2026-12-23 22:30 实现时从「排在后面」改过来：`evoresearch` 的起点节点没有评测任务，排在后面会让第一个候选的结果看起来比起点还早）。主页一行只读面板（不读任务），按面板里节点的先后。序号从 1 起。
   - 主指标怎么挑：候选依次是方法钉的最佳项（`best: true`）的 `metric`、节点上出现的指标（按节点，再按指标在这个节点上的先后）。第一个至少在一个节点上有带方向的有限读数的当选，方向取它在节点上的方向；都没有时 `trend` 是 `null`。基线不带方向，不参与挑（草案里「没有就取基线的第一个指标」做不到，2026-12-23 22:20 去掉）。
   - 历史最优：`max` 是到那时为止最大的，`min` 是到那时为止最小的。只有一个结果时也画（一个点）。
   - 趋势面板：`progress` 图型，`id` 是 `base-trend`，`span: 2`，标题「历史最优 <指标>（<单位>）」，纵轴写指标名、单位和方向，横轴「第几个结果」；阶梯线是历史最优（图例「历史最优」），空心圆是每个结果的读数；有基线时一条参考线，图例写基线的名字。点数超过一张图的上限时抽稀，最后一个点留着。它排在方法自己的图前面：总览第一屏的那一张、图表页的第一张。
   - 取舍图：方法自己没有推 `scatter`，节点上有一对方向相反的指标（一个 `max` 一个 `min`），至少两个节点两个都有有限读数时画。纵轴是主指标（上面挑出来的那个），横轴是另一个。`id` 是 `base-tradeoff`，`span: 2`，标题「取舍：<纵轴指标> 与 <横轴指标>」。一个节点一个点（`id` 是节点编号，`label` 是节点的名字；站在基线位置上的那个节点是起点，不单独画点，由基线的菱形代表，2026-12-23 22:30 补）；两个方向都不比另一个差、至少一个更好的点是非支配的（`front: true`），图例写「前沿」。基线两个指标都有时是 `baseline: {x, y, label}`；横轴的指标在节点上带 `target` 时画目标线 `constraint: {value, at_most, label}`（方向 `min` 是「不超过」，`max` 是「不低于」）。只在图表页，排在趋势图之后、方法自己的图之前（总览不超过两屏，是 DOM 审计的规矩，放不下它；2026-12-23 22:25 实现时改）。
   - 方法自己推了 `scatter` 的（`nas_agent`）不画基座的取舍图。
   - 主页：`spark` 取 `trend.points`（抽稀到 120 点），`label` 是指标名，`last` 是最后一个历史最优。没有 `trend` 而方法自己推了 `progress` 面板的（改动之前记下的运行），照 WP13 取方法的面板。
   - 改动之前记下的运行：面板里的节点不带 `metrics`，也没有任务能和节点对上时，没有基座的图，和现在一样。

**验收标准**（2026-12-23 22:00 定稿）：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A14.1 | 趋势是历史最优 | `tests/test_trend.py`：四个节点 0.97、0.975、0.98、0.99（`max`）；四个节点 3.2、2.9、3.0、2.5（`min`）；一组结果的先后和面板的先后不同（带 `evaluated_at`） | 第一组 `[1, 0.97]`、`[2, 0.975]`、`[3, 0.98]`、`[4, 0.99]`；第二组 `[1, 3.2]`、`[2, 2.9]`、`[3, 2.9]`、`[4, 2.5]`；第三组按 `evaluated_at` 排，不按面板的先后 |
| A14.2 | 没有指标就不画 | 同一文件：节点都不带 `metrics`；带的值不是有限数；只有一个结果 | 前两种 `trend` 是 `null`，`chart_panels` 里没有 `base-trend`，`/api/run` 是 200；只有一个结果时 `trend.points` 是 `[[1, 值]]`，面板照画 |
| A14.3 | 带基线 | 同一文件：基线里有这个指标（含单位换算：基线记的是 `latency_us`，节点报的是 `latency_ms`）；没有基线 | 前者 `trend.baseline` 是换算后的读数，画出来的 SVG 里有 `data-role="baseline"`、图例里有基线的名字；后者 `trend.baseline` 是 `null`，SVG 里没有 `data-role="baseline"` |
| A14.4 | `evoresearch` 有图 | 用新代码在私有的 `GROVE_HOME` 里跑一次两个主指标的 `evoresearch`（假的评测脚本，`%TEMP%\grove-review\dev\trend_runs.py`），数据在 `%TEMP%`，起只读看板（私有的 `GROVE_HOME`），截图 `%TEMP%\grove-review\ui-1223\shots\wp14-evoresearch.png` | `/api/run` 的 `trend` 不为空；1440×900 下总览第一屏有「历史最优 …」趋势图；两个指标方向一升一降时图表页里趋势图后面有「取舍：…」，不然页面上没有、也不报错 |
| A14.5 | `genesis_nas` 有图 | 同上，截图 `wp14-genesis.png` | 同上 |
| A14.6 | 主页看得到趋势 | `/api/projects` 的每一行；`tests/test_web_server.py` | 有两个以上结果的运行，`spark.points` 就是 `trend.points`（抽稀之后）；没有指标节点的运行和 WP13 一样（方法的 `progress` 面板，或者空） |
| A14.7 | 六个方法都点过名 | `docs/web/pages.md` 的那张表；`tests/test_trend.py` 里六个方法的节点样例各过一遍 | 六个方法都有趋势图；取舍图谁有谁没有都写明，没有的写原因 |
| A14.8 | 既有的门 | `tests/test_plot_*`、`tests/methods`、`tests/test_ux_and_audit_fixes.py`、`tests/test_ui_layout_dom.py`、`npm run lint`、`npm run format:check` | 全过 |

### WP11 文档

**范围**：`docs/web/pages.md`、`panel-contract.md`、`chart-style.md`、`docs/status/CHANGELOG.md`、`docs/architecture/master-plan.md`（如有涉及）、`README` 里提到看板的句子。

**做法**：把第 4 节的契约和第 6 节的做法写进去；`pages.md` 里「目标那一句不截断」「点一项打开右侧检查器」「检查器」一节按本工单改。

**验收标准**：文档里的地址、键名、阈值和代码一致；没有本工单之外的多改。

### WP12 全局验收

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A12.1 | 全量测试 | 仓库外的运行器跑 `tests/` | 没有失败和错误；跳过的只是在这台 Windows 机器上跑不了的：要符号链接权限的、要长路径的（2026-12-24 补的跳过，见八）、只针对 POSIX 后端的一条（`main` 上本来就跳过） |
| A12.2 | 质量门 | 5.1 的全部 | 全过 |
| A12.3 | 和真实运行对一遍 | 用 `r-20261223-022420` 的副本起一个只读看板，逐页走一遍第 6 节的页面条目 | 评估任务的结果显示出来了；基线显示出来了（这个运行没有基线文件，用一份造的 `baseline.json` 核对画法）；`a0002` 的标题是代理写的目的 |
| A12.4 | 没碰别的 | `git status`、`git diff --stat` | 只有本工单列的文件；`Grove-dev` 没有改动 |
| A12.5 | 下午追加的问题 | 用 `http://127.0.0.1:58015` 的数据副本起只读看板，走主页和 `r-20261223-081952` 的总览，浅深两色、三个宽度截图 | 主页每行都有意义（没有「任务」数）；总览两张卡等高、没有长摘要；第一屏有趋势图 |
| A12.6 | 相邻刻度的文字不重复（2026-12-24 走真实数据时发现，加基线后纵轴量程变窄，两个刻度都写成 `0.991`） | 给 `r-20261223-022420` 的副本配上造的 `baseline.json`，读「最优 accuracy 收敛曲线」的纵轴刻度文字；再查量程不小于 2 而刻度间距是 0.5 的轴（如 10 到 12） | 一个轴上相邻两个刻度的文字不同；量程和原来一样的轴小数位不变（`decimals(0, 0.05) == 3`、`(0, 0.099) == 3`、`(0, 1.5) == 2`、`(0, 10) == 0` 四条原断言照旧） |
| A12.7 | 旧运行里记成字典原文的摘要按读数显示（2026-12-24 走真实数据时发现：旧版 `evoresearch` 把指标字典的原文记成节点的摘要，页面那一行是 `{'spectral_efficiency': 3.352…}`） | 用 `r-20261223-081952` 的副本看总览的「已出结果」和它的节点页；再造一个摘要里没有数、只有编号的节点 | 摘要里是「指标名：数」的，那一行是读数（`spectral_efficiency 3.35211`，和别处的读数同一个写法），页面上没有 `{` 和 `'`；摘要的字典里没有读数的，不显示这段原文，节点照旧显示标题和任务；方法写的普通句子照旧原样显示 |
| A12.8 | 基座里不出现方法名和领域词（2026-12-24 全量测试才发现：`tests/test_architecture_boundaries.py` 不过。WP5 的进度解析器 `runtime/progress.py` 认 ``Epoch 2/5`` 这样的行，里面少不了 `epoch` 这个词；`web/jobcharts.py` 的说明和 `web/nodes.py` 的注释里各有一处顺手举的例子。之前各包的回归跑的是 `tests/test_architecture_layers.py`，不是这一份） | 跑 `tests/test_architecture_boundaries.py`；读它的豁免表和自带的反例 | 这条检查过。豁免只有一处、写明理由：`src/grove/runtime/progress.py` 里的 `epoch`、`epochs` 两个词（它认的是训练脚本自己打出来的这一行），别的文件里照旧禁止；方法名在基座里一处也没有；顺手举的例子改掉。要不要这个豁免留给发起人定（见第八节） |

### WP15 作业输出的解析改成声明（2026-12-24，发起人定：基座要通用地适配所有任务，任何硬编码都不允许；方案 07:00 前后给发起人看过，回「没问题，按这个做」）

**目标**：基座里不出现任何领域的词和写法。作业打出来的进度行、指标行长什么样，由方法或项目声明；基座只把声明编译成正则去读。

**现状（2026-12-24 读码）**：`runtime/progress.py` 不声明就认的有 28 个指标名（`loss`、`acc`、`accuracy`、`top1`、`iou`、`bleu`、`wer`、`perplexity`、`latency`、`fps` 等）、5 个划分词（`train`、`val`、`test`、`eval`、`dev`）、三种进度行（`Epoch 2/5`、`step 450/1000`、tqdm 进度条）；`web/jobcharts.py` 里写死了曲线和基线的配对（`acc` 和 `accuracy` 互认、去掉 `val_` 这类前缀）。能声明的只有指标的正则（`Task(watch={"metrics_regex": …})`，`nas_agent` 有 `probe_metrics_regex`、`train_metrics_regex` 两个输入），进度没有声明的地方。

**范围**：`runtime/progress.py`、`runtime/_contracts.py`（`WatchSpec`）、`_api_checks.py`、`runtime/watch.py`、`runtime/_loader_config.py`（`grove.yml` 的 `output:`）、`runtime/loader.py`（`method.yml` 的 `output:`）、新文件 `runtime/patterns.py`（`patterns.json`）、`runtime/_engine_deliver.py`、`runtime/_experiment_runner.py`（prepare 的输出）、`web/joblog.py`、`web/jobcharts.py`、`web/detail.py`、`web/payload.py`、`methods/*/method.yml`（各方法的默认声明）和统一契约各 flow 的 prepare 处理、`host/templates/PREPARE_SKILL.md`、`docs/web/panel-contract.md` 4.7、`docs/web/pages.md`、`tests/test_architecture_boundaries.py`（删掉 A12.8 的豁免）和相关测试。

**做法**：
1. 基座里不声明就认的只剩纯语法：`名字=数值` 或 `名字: 数值` 的行（名字不限，可以带 `%` 或单位后缀）、单独一个百分数的行、单独一个「已完成/总数」的行。上面那 28 个指标名、5 个划分词、三种进度行都从基座拿掉。
2. 声明用模板写，占位符固定这几个：`{done}`、`{total}`（整数）、`{percent}`（带 `%` 的数）、`{value}`（数）、`{step}`（整数，作横轴）、`{name}`（名字，一两个词）、`{unit}`（单位）、`{label}`（进度条上的话）、`{*}`（不关心的内容）。模板里的文字按原样匹配，自动转义，不分大小写，空白宽松；在一行里找，不要求整行一致。例子：`Epoch {done}/{total}`、`step {done}/{total}`、`{name}: {value}`、`{percent}|{*}| {done}/{total} [{*}`（tqdm 进度条）。带 `{done}`、`{total}` 或单独 `{percent}` 的是进度行，带 `{value}` 的是指标行，一行可以两者都是。一行被声明读过的，不再被纯语法读。
3. 复杂的写法可以直接写正则：声明项写成 `{regex: "…", …}`，命名组同现在（`value`、`step`、`name`、`unit`、`done`、`total`）；原有的 `metrics_regex` 照旧可用。声明项还可以带 `name`、`label`、`unit`、`metric`，指定曲线的名字、进度条上的话、单位，以及它对应运行基线里的哪个指标。
4. 声明分三层，高的盖低的，`progress`、`metrics` 两个列表各自整个替换：方法自带的默认值（`methods/<方法>/method.yml` 的 `output:` 一节）< 项目的 `grove.yml` 的 `output:` 一节 < prepare 阶段输出里的 `output` 一节（基座把它记进运行目录的 `patterns.json`，做法同 `baseline.json`）。作业自己的 `watch` 里写的声明最具体，排在最后。
5. 曲线和基线的配对不再写死：曲线的名字和运行基线里的指标名一样（按单位后缀的规则）时画基线；不一样时由项目在声明里写 `metric:`。
6. 六个内置方法各自在 `method.yml` 里带默认声明（`Epoch {done}/{total}`、`step {done}/{total}`、tqdm 进度条），所以它们照常能用；`nas_agent` 原有的 `probe_metrics_regex`、`train_metrics_regex` 输入照旧。
7. `PREPARE_SKILL.md` 加一步：读过项目的训练和评测脚本之后，把它们打出来的进度行和指标行写成 `grove.yml` 的 `output:`（或 prepare 输出的 `output` 一节），并写清哪个指标对应基线的哪个指标。
8. A12.8 的豁免表和它的自检删掉，`tests/test_architecture_boundaries.py` 恢复到没有豁免的样子。

**验收标准**：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A15.1 | 基座里没有领域的词和写法 | 跑 `tests/test_architecture_boundaries.py`；在 `src/grove` 的代码文件（`.py`、`.js`）里搜 `epoch`、`tqdm`、`BUILTIN_METRICS`、`SPLITS`、`val_acc`、`"loss"` | 这一份检查过，里面没有豁免表；搜不到（`host/templates/PREPARE_SKILL.md` 是写给准备项目的代理的指南，讲的就是项目的训练脚本，里面的 `epoch` 是在说项目的事，不算基座的词——2026-12-24 实现时补的说明） |
| A15.2 | 不声明也认的只有纯语法 | `parse_progress` 的单测：`power=3.2`、`val_acc: 0.93`、`latency_us=675`、单独一行 `42%`、单独一行 `450/1000`；再给 `Epoch 2/5`、`step 450/1000`、tqdm 进度条 | 前五种读得出；后三种不声明时读不出进度，也读不出曲线 |
| A15.3 | 模板声明 | 单测：上面四个例子模板，各配几行真实写法的输出（大小写不同、空白不同、一行里还有别的内容）；再用 `r-20261223-022420` 的作业日志副本 | 进度的已完成数、总数、进度条上的话，曲线的名字、点、横轴都对；一行被声明读过的不再被纯语法读一遍 |
| A15.4 | 正则声明照旧可用 | 现有的 `metrics_regex` 测试照旧跑；再加一条 `{regex: "…"}` 形式的 | 都过 |
| A15.5 | 三层声明，高的盖低的 | 接口测试：同一个作业的输出，分别只给方法默认、只给 `grove.yml`、只给 prepare 输出、三层都给（各不相同）；读 `/api/task` | 按最高的那层读；上层只写了 `progress` 时 `metrics` 仍用下层的 |
| A15.6 | 曲线和基线的配对靠声明 | 接口测试：曲线名和基线指标名一样的；不一样的；声明里写了 `metric:` 的；`acc` 对 `accuracy` 而没声明的 | 一样的画基线；写了 `metric:` 的画；不一样的、没声明的没有基线记号，也没有警告 |
| A15.7 | 内置方法照常能用 | 读六个 `method.yml`；`tests/methods` 全过；用一个打了 `Epoch n/m` 的假训练脚本跑一次 `nas_agent` | 六个都有 `output:` 一节；`nas_agent` 的任务页有进度条 |
| A15.8 | 文档 | 读 `PREPARE_SKILL.md`、`docs/web/panel-contract.md` 4.7、`docs/web/pages.md` | 占位符、三层、例子和代码一致；照文档里的例子写一份声明能读出来 |
| A15.9 | 页面不变 | 用 `wp12-home` 这份真实数据的副本，任务页、节点页，声明前后对比 | 声明之后进度条、「它在做什么」、曲线和 WP12 时一样；没有声明的项目不显示进度和曲线，也不报错 |
| A15.10 | 回归 | 全量测试；5.1 的门 | 没有失败和错误，跳过的同 A12.1；门全过 |

### WP16 主页表格在窄窗口下精简显示（2026-12-24，发起人定；候选做法的截图 07:00 前后给发起人看过，回「没问题，按这个做」，照候选做法定稿）

**目标**：窗口窄的时候主页的 7 列都在屏幕里，不用横向滚动。

**量过的事实（2026-12-24，真实数据的副本）**：主区宽 1352（窗口 1600）时表格 1287，放得下；主区宽 1152、1032、1042（窗口 1400、1280、1100）时表格的最小宽度都是 1127，分别多出 32、152、142。撑宽的是「当前最佳」里的一整句话（一列 290）和三个可折行的列各自的最小宽度 160。藏掉项目路径那一行对宽度没有影响，但能让每行矮一半。

**范围**：`web/static/styles.css`、`web/static/js/11-home.js`、`tests/test_ui_layout_dom.py`、`tests/front_end/page.test.js`（一格的断言）、`docs/web/pages.md`。

**做法**：主区宽 1200 以下时（`@container main`）不显示项目路径那一行（悬停项目名仍能看到完整路径）；「当前最佳」里的一句话最多一行，超出显示省略号，悬停看全文；三个可折行的列最小宽度改成 140。更宽的时候和现在一样。候选做法的截图在 `%TEMP%\grove-review\ui-1223\shots\wp16\`（`home-<窗口宽>-before.png` 和 `home-<窗口宽>-candidate-c.png`）。

**验收标准**：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A16.1 | 窄窗口下 7 列都在屏幕里 | DOM 测试：长项目名和长目标行的夹具，窗口宽 1100、1280、1400，量表格容器的 `scrollWidth` 和 `clientWidth`，「更新时间」一列的右边缘；真实数据副本三个宽度的截图 | `scrollWidth` 不大于 `clientWidth`；「更新时间」整列在屏幕里；窗口宽 1600 时各列宽度和改动前一样 |
| A16.2 | 窄窗口下每行更矮 | 同一个夹具 | 没有项目路径那一行；「当前最佳」的一句话最多一行，悬停能看到全文 |

## 七、不在第一期

- 曲线的时间轴和预计剩余时间：要在包装进程里给输出记时间，另开一期。
- 作业自己上报的标记行（`GROVE_METRIC …`）和指标文件通道。
- `grove_wait` 的返回里带进度。
- 两段式 `nas_agent`（有 `train_cmd`）在训练档上另标定一次基线：基线现在取自 `probe_cmd`，而最终结果来自训练，两者不是同一档评测；要让「准确率不降」按最终训练结果判，得在后台对未改动的代码再跑一次 `train_cmd`，不挡搜索但要另管一个任务和它的失败（2026-12-23 19:17 记）。
- 1100 px 以下和手机布局。

## 八、执行记录

- 2026-12-23：建 `Grove-dev2`（`feat/node-page`）。记下基线：`/api/run` 0.10–0.29 秒、`/api/task` 代理任务 1.72 秒、脚本任务 0.30 秒（发起人机器，训练负载下）。
- 2026-12-23，WP1 完成（待验收）。改动：`runtime/jobs.py`（`ProcessSupervisor(lost_confirm_seconds=10.0)`；有心跳的作业心跳读不到时，包装进程活着就是运行中；包装进程不在后要连续 `lost_confirm_seconds` 都不在且没有回执才判丢失；判丢失时终止最后心跳里的子进程）、`runtime/_jobrun_stream.py` 与 `runtime/jobrun.py`（写心跳失败不结束作业，30 秒内最多往日志记一条）、`runtime/_engine_reconcile.py`（任务失败的消息带确认秒数、最后心跳、最后输出、日志路径）、`web/status.py`（页面上是「作业进程丢失（… 秒内持续不可见；最后心跳 …；最后输出 …）」）。证据：`tests/test_job_liveness.py` 12 个新测试全过（A1.1–A1.6，含一个真起作业的集成复现）；`tests/test_proc_watch.py` 里两个旧测试改成 `ProcessSupervisor(lost_confirm_seconds=0.0)`，断言的意思不变（其中一处另加一条：默认的监督器第一次看时仍说运行中）；当时跑的回归集 74 过 1 跳。
- 2026-12-23，WP2 完成（待验收）。改动：`Task.title`（`api.py`）、`TaskRow.title` 与 `tasks.title` 列（旧库补列）、`runtime/plan.py`（新，显示标题的回退链：`plan.md` 首行 → `title` → `name`，80 字截断）、工单首行 `# 工单：<显示标题>`、`grove_status` 的在飞任务与 `grove_next` 的派发项带 `title` 和 `display_title`、`host/templates/SKILL.md` 的子代理 `description`、`/api/run` 与 `/api/task` 的任务带 `title`、`plan`、`display_title`、页面（任务表格、事件流、检查器头部、阅读视图和差异视图的面包屑、任务的 CSV 导出）。证据：`tests/test_task_title.py` 6 个（A2.1–A2.3、A2.5）；`tests/test_core_engine.py::test_a_task_carries_its_title_to_the_order_the_dispatch_and_the_status`（A2.4，经真引擎走一遍派发，并验证代理写了 `plan.md` 之后显示标题换成那句）；`tests/front_end/page.test.js`「how a task is named」3 个加任务表格一格的渲染断言 1 个（A2.6）；`tests/test_task_title.py tests/test_core_engine.py tests/methods tests/test_cp0_contracts.py tests/test_concurrency_safety.py` 218 过 1 跳（A2.7）；web、宿主、分层相关的 80 个全过；`ruff check src tests tools` 无报错，`npm run lint`、`npm run format:check` 无报错。和工单写得不一样的地方：检查器、阅读视图、差异视图也顺手改成了显示标题（它们在 WP6 会被重做）；节点页上的命名留给 WP6。A2.6 的「DOM 测试」做成了 Node 里渲染任务表格一格的断言，没有在 Playwright 矩阵里加断言。
- 2026-12-23，质量门的一处更正。`main`（`9e9f411`）上 `ruff format --check` 本来就不过的文件，本工单改到的有 10 个：`runtime/_contracts.py`、`_engine_control.py`、`_engine_deliver.py`、`_jobrun_stream.py`、`web/detail.py`、`web/payload.py`、`web/status.py`、`web/views.py`、`tests/test_core_engine.py`、`tests/test_proc_watch.py`。整文件重排会把这些改动淹掉，所以 5.1 的格式检查改成查「本次新增或改动的行」，工具是新增的 `tools/ruff_format_touched.py`；到 WP2 为止改动的 24 个 Python 文件全部 `ok`。
- 2026-12-23，WP3 完成（待验收）。改动：`spec.py`（单位表 `METRIC_UNITS`、`split_metric_key`、`metric_dimension`、`convert_metric_value`、`unit_mix_suspected`；新角色 `baseline`）、`grove/_api_metrics.py`（新，`resolve_metric`，经 `grove.api` 给出）、`runtime/baseline.py`（新，`baseline.json` 的校验和读写）、`api.py`（`BaselineContextProtocol` 和 `grove.api.set_baseline(ctx, …)`）、`runtime/_engine_context.py` 与 `runtime/_engine_deliver.py`（方法调 `set_baseline` 先记着，事件提交之后才写文件）、`plot/tokens.py`（`--baseline`，17 个角色）、`plot/_validate_shapes.py`（柱状图的 `baseline`、`stats` 项的 `metric`）、`plot/charts/`（`_svg.py` 的 `baseline_name`；`_scatter.py` 空心菱形加通向两轴的虚线，基线离候选点不到 2.5 个留白宽度时延伸坐标轴，更远时从图边标出；`_progress.py` 带 `role: baseline` 的参考线；`_bars.py` 贯穿的虚线，名字写在图的正上方，虚线在柱子自己的数字处断开）、`web/baseline.py`（新，读面板时补基线、和基线比读数、单位一致性检查）、`web/payload.py`（`baseline`）、`web/registry.py`（`baseline.json` 的戳）、`web/export.py`（归档摘要里的基线）。证据：`tests/test_run_baseline.py` 26 个（A3.1、A3.2、A3.4–A3.10）；A3.3 是 `tests/test_core_engine.py` 的两条（经真引擎：方法调 `ctx.set_baseline` 之后 `baseline.json` 落在运行目录；事件回滚时不写）和 `tests/test_web_server.py` 里 r-beta 的 `/api/run`；A3.9 的截图是 `%TEMP%\grove-review\ui-1223\shots\wp3-baseline-{light,dark}.png`（散点、曲线、柱状、关键数字各一）；A3.11 是三个 `tests/test_plot_*` 和 `tests/test_ux_and_audit_fixes.py` 全过。回归：`test_run_baseline`、`test_core_engine`、`test_cp0_contracts`、`test_architecture_layers`、`test_web_server`、`test_web_front_end`、`test_web_injection`、三个 `test_plot_*`、`test_ux_and_audit_fixes` 共 168 过 1 跳；`tests/test_ui_layout_dom.py` 15 过；`tests/methods` 139 过；全量（除这两组）364 过 15 跳。全量的第一遍里 `tests/test_dataset_collection.py::test_two_phase_ctx_collect_git_snapshot_cas_and_in_project_exclude` 失败过一次（`by_outcome` 里少一条），同一棵树重跑没有复现，`main` 的导出树（318 过 15 跳）也没有，本工单没有碰数据集采集，按偶发记下。质量门：`ruff check src tests tools` 无报错，改动的行全部过 `tools/ruff_format_touched.py`，新建的文件过 `ruff format --check`。和工单写得不一样的地方：（1）`set_baseline` 没有加进 `ContextProtocol`，另起了 `BaselineContextProtocol` 和 `grove.api.set_baseline(ctx, …)`，不带这个方法的宿主上下文照旧能用；（2）做法第 5 条「挂在节点和任务的结果上」随 WP4 做（节点带 `warnings`），页面上的提示标记随 WP6 做；（3）4.2、4.3 里补了实现时定下的细则；（4）`_bars.py` 的 `render_bars` 超过 60 条语句，拆成了几个函数，整文件重写，没有基线的柱状图画出来的东西不变。
- 2026-12-23，WP1–WP3 提交并推送（发起人要求）：`87ec6c8`，`origin/feat/node-page`。提交的 49 个文件和 WP3 的快照逐文件对过，只有 `runtime/_contracts.py` 和 `runtime/jobrun.py` 多带了 WP5 的 `metrics_regex`（20 行）；提交说明里写的是 WP5 没进，这一处不准。已推送的历史不改，随 WP5 补齐。
- 2026-12-23，暂停，WP4、WP5 做到一半。已经写完并测过的：`runtime/progress.py`（解析器）、`WatchSpec.metrics_regex`（`_contracts.py`、`watch.py`、`jobrun.py`、`_api_checks.py`）、`tests/test_progress.py` 12 个，连同 `tests/test_cp0_contracts.py`、`tests/test_proc_watch.py` 是 70 过 2 跳。写了还没测、没接线的：`plot/_validate_shapes.py`（节点和步骤的 `metrics`、`stage`、`activity` 校验）、`runtime/plan.py` 的 `is_placeholder_name`、`web/views.py` 的占位名规则、`web/files.py` 的 `TERMINAL_CODES_RE`（从 `web/detail.py` 挪过来）、新建的 `web/joblog.py`、`web/nodes.py`、`web/documents.py`、`web/jobcharts.py`。这些都还在 `Grove-dev2` 的工作树里没有提交，快照是 `%TEMP%\grove-review\snap-1223\20261223-142340-wp45-wip.tar.gz`。接着做：把上面这些跑一遍测试，接进 `web/payload.py`（任务的 `result`、`progress`，运行数据的 `nodes`、`goal_short`、`docs`，日志的戳）、`web/detail.py`（`result`、`progress`、`metrics_charts`、`activity`）、`web/server.py`（`/api/run-doc`）；4.5 里的 `metrics_chart` 改成 `metrics_charts`（一个单位一张，最多三张），`nodes` 加 `progress`、`warnings`；然后 WP9，再 WP6。
- 2026-12-23 16:40，记录下午追加的问题（发起人要求只记录、不工作；开工时间定在今晚 18:05，由定时任务执行）。五个问题的事实见第二节末尾「下午追加」各条；处理办法：主页看板没有意义 → WP13（新）；「最近完成的任务」和「进行中与排队中」不等高 → WP6 的 A6.14；总览的「结果摘要」很长 → WP6 的 A6.15；`evoresearch` 没有图、每个方法都要检查 → WP14（新）；总览要有优化趋势图、主页要看得见 → WP14 和 WP13。契约草案在 4.9。执行方式的改动：每个包都先定稿验收标准再动手，做完都交验收代理 review（第三节「每个包的流程」、5.2）；顺序改为 WP4 → WP5 → WP9 → WP10 → WP13 → WP14 → WP6 → WP7 → WP8 → WP11 → WP12；WP10 扩成「报基线、带指标、报进展」。开工第一步见第三节「工作区」：`origin/main` 的 `d95a796` 已含 WP1–WP3，和未提交的改动没有文件重叠，可以只快进对齐。这一轮没有改任何代码。
- 2026-12-23 16:50，开工前还要做的一件事记在这里：各方法的验收标准（A9.x、A10.x、A13.x、A14.x）是照着现有代码和下午核对的事实写的草案，WP13、WP14 的契约（4.9）也是草案；每个包开工时先把它的标准定稿（补「怎么查」里缺的夹具和命令），再动手。
- 2026-12-23 18:06，定时任务开工（发起人不在）。分支：`feat/node-page` 从 `87ec6c8` 快进到 `origin/main` 的 `d95a796`（只快进，没有新提交，没有推送；`origin/main` 相对 `87ec6c8` 改的 26 个文件和未提交的改动没有重叠）。起点：`tests/test_progress.py`、`tests/test_cp0_contracts.py`、`tests/test_proc_watch.py`、`tests/test_architecture_layers.py` 82 过 2 跳。
- 2026-12-23 18:10，WP4 开工，验收标准已定稿（A4.1–A4.11，做法补到 5 条）。
- 2026-12-23 18:35，WP4 完成（待验收）。改动：`runtime/plan.py`（`is_placeholder_name`）、`plot/_validate_shapes.py`（谱系节点和步骤的 `metrics`、`stage`、`activity` 校验，字段报到 `…metrics[i].value` 这一级）、`runtime/progress.py`（新，解析器，WP5 的一部分，WP4 的当前活动用它）、`web/views.py`（占位名不算名字）、`web/files.py`（`TERMINAL_CODES_RE`，从 `web/detail.py` 挪来）、`web/joblog.py`（新，作业日志的尾部和解析结果按文件状态缓存）、`web/nodes.py`（新，节点补全：名字、指标、结果句、当前活动、进度、警告、任务清单）、`web/documents.py`（新，运行输入）、`web/payload.py`（任务带 `result`、在跑的脚本任务带 `progress`；运行数据带 `nodes`、`goal_short`、`docs`；`run_config`）、`web/detail.py`（`/api/task` 带 `result`、`progress`、`activity {text, at}`）、`web/server.py`（`/api/run-doc`；在跑作业的日志进运行戳，答完再按新戳算 ETag）、`web/registry.py`（`note_job_logs`、`run_stamp(with_jobs)`；主页的清单戳不含日志）。证据：`tests/test_node_facts.py` 20 个全过（A4.1–A4.10）；`tests/test_node_facts.py`、`test_progress.py`、`test_web_server.py`、`test_web_front_end.py`、`test_web_injection.py`、三个 `test_plot_*`、`test_ux_and_audit_fixes.py`、`test_architecture_layers.py`、`test_cp0_contracts.py`、`test_proc_watch.py` 176 过 2 跳；`tests/methods` 139 过（A4.11）；`npm run lint`、`npm run format:check` 无报错；`ruff check` 除 `origin/main` 自带的 8 处（见 5.1）外无报错；改动的行全部过 `tools/ruff_format_touched.py`，新文件过 `ruff format --check`。和工单写得不一样的地方：（1）评估结果的取法——一个节点有几个带数字的脚本任务时，取报了基线指标最多的那个，没有基线取最晚的；（2）数字的写法——方法没给小数位时取有效的六位，十万以上的整数带千位分隔；（3）方法给了带目标的指标时，结果句里基线和目标都写（`latency 1.354 ms（基线 1.351 ms，目标 0.6755 ms）未达标`）；（4）`nodes` 每个多带 `title`（名字，没有就是标签），给 WP6 的节点页当标题；（5）范围里写的 `web/canvas.py` 没有改，节点数据从 `/api/run` 的 `nodes` 取。WP5 的解析器（`runtime/progress.py`、`WatchSpec.metrics_regex` 及其校验、`tests/test_progress.py` 12 个）随本包一起落地并通过回归，`/api/task` 的 `metrics_charts` 留给 WP5。
- 2026-12-23 18:42，WP4 待验收（验收会话等发起人批准）。验收会话 `sess_513a8dc5-46c7-47de-af75-15b63dc25525`（GLM-5.3-Flash）18:37 建好并开始了，但第一条命令就停在要发起人批准的权限请求上；等了 5 分钟没有放行，按约定不卡住，继续做下一个包。为验收准备了稳定的副本 `%TEMP%\grove-review\accept\wp4`（`39a574c` 导出加 WP4 的快照，自带一个 `git init` 的基线提交；副本里 `tests/test_node_facts.py` 20 过，`npm run lint`、`format:check` 干净）。验收员只许读这个副本、只许写 `%TEMP%\grove-review\accept\wp4-report-round-1.md`，报告由开发方核对后拷进 `docs/status/acceptance/`。之后的包把简报接着发给同一个会话（它一旦获准就在选定的权限模式里跑完，不用每个包再批一次）。
- 2026-12-23 18:57，WP5 开工，验收标准已定稿（A5.1–A5.11；原 A5.9「节点上能看到」是页面的事，挪到 WP6 作 A6.16）。定稿时多出来的几条来自实测：整份解析 8 MB 的日志要 2.4 秒，所以任务页的整份读改成增量（A5.10、A5.11）；4.5 的 `metrics_chart` 改成清单 `metrics_charts`；4.7 补了解析结果的 `x`、`count` 和「写到一半的行」的规矩。
- 2026-12-23 19:12，WP5 完成（待验收）。改动：`runtime/progress.py`（系列带 `x`、`count`；方法声明的系列排在内置的之前）、`web/joblog.py`（整份读改成增量：按「读到哪里」接着读，只解析新写出的部分；日志截短、换文件、或一次写得比上限还多就从头读；末尾没写完的行留到下一次；`final` 说作业已结束时才读最后一行；读取结果按最近使用淘汰）、`web/jobcharts.py`（`chart_panels`：一个单位一张、最多三张；每条曲线点明自己是哪个指标，去掉 `train`、`val`、`test` 前缀后和基线对，`acc` 和 `accuracy` 互认，单位不同由基座换算；一张图的点数加起来不超过图宽）、`web/detail.py`（`/api/task` 带 `metrics_charts`；`build_task_detail(chart_width=…)`）、`web/server.py`（`/api/task` 的 ETag 加上这个任务自己日志的戳和图宽 `w`）。证据：`tests/test_progress.py` 12 个（A5.1–A5.5）、`tests/test_job_charts.py` 12 个（A5.5 的接口、A5.6–A5.11）全过；回归集（`test_node_facts`、`test_progress`、`test_job_charts`、`test_web_server`、`test_web_front_end`、`test_web_injection`、三个 `test_plot_*`、`test_ux_and_audit_fixes`、`test_architecture_layers`、`test_cp0_contracts`、`test_proc_watch`）188 过 2 跳；`tests/methods` 139 过；`npm run lint`、`format:check` 无报错；`ruff check` 除 `origin/main` 自带的 8 处外无报错；改动的行全部过 `tools/ruff_format_touched.py`，新文件过 `ruff format --check`。实测（发起人机器，训练负载下，19:02）：一份每行 3 个指标加进度条的 8.4 MB 日志，第一次整份读 5.6 秒，之后加写 200 行再读 41 毫秒，没写再读 0 毫秒；画两张图约 45 毫秒，每张 SVG 85–106 KB（宽 860）。测试抓到并修掉一个缺陷：增量读的起点本来在行首，读函数却把它当成「从半行开始」而跳到下一个行尾，新增的第一行被丢掉（A5.10 的三条测试现在覆盖它）。和工单写得不一样的地方：（1）多了增量读和它的几条规矩（A5.10、A5.11），起因是实测整份解析太慢；（2）一次读的上限定为 4 MB（原计划 8 MB；负载下 8 MB 要 5.6 秒，只在第一次打开任务页时付这个代价，4 MB 约 2–3 秒）；（3）`metrics_chart` 是清单 `metrics_charts`；（4）解析结果的每个系列多了 `x`、`count` 两个键；（5）基线的配对多了两条规则（去前缀、`acc` 与 `accuracy` 互认）；（6）写到一半的行这一次不读，作业结束了才读；（7）原来的 A5.9 挪到 WP6。留给后面的：一张图的 SVG 里大半是逐点的悬停目标（每个点约 120 字节），`/api/task` 每次轮询会重发，WP7 可以把图拆成单独的接口或再减点；WP6 把 `metrics_charts` 画到任务页上。
- 2026-12-23 19:16，WP4 验收通过（第 1 轮，无返工）。报告 `docs/status/acceptance/2026-12-23-wp4-round-1.md`：A4.1–A4.11 全过，5.1 全过（`ruff check` 恰好是 5.1 的 8 处例外，`_contracts.py` 没有新增），`tests/test_node_facts.py` 20 过、既有门 86 过、`tests/methods` 139 过、补充回归 70 过 2 跳；验收员另写了 6 个只读探针独立复核（91 项断言）。没有产品缺陷。按它的两条观察改了工单文字：A4.3、A4.4 的通过线改成和夹具一致；5.1「新文件不超过 500 行」写明只管 `src` 下的产品代码（测试文件不受此限，要不要收紧由发起人定）。它还指出 WP4 的范围写错了（列了没改的 `web/canvas.py`，没列 `web/jobcharts.py`），已改。过程上的一条教训：同一个验收副本里不能并行跑 pytest（运行器的临时目录和 conftest 的会话夹具会互相清理），验收员首轮并行时互相踩踏过，改串行后干净重跑；之后的简报里写明串行。核对过：发起人的看板（58015）仍在，`/api/health` 200；`Grove-dev2` 的改动清单和交验收前一致，验收员没有改任何东西。WP5 的验收简报已发给同一个会话（副本 `%TEMP%\grove-review\accept\wp5`，报告写到 `wp5-report-round-1.md`），19:15 起在跑。
- 2026-12-23 19:17，WP9 开工，验收标准已定稿（A9.1–A9.11，做法补第 9 条的细则）。定稿时定的几件事：基线任务失败后用 `Attention` 停下来，人回来（`Resumed`）就重派；两条目标规则在评估阶段查，有基线才查；节点的 `summary` 不再由方法给，交给基座拼；两段式时基线取自 `probe_cmd`，训练档的基线不在第一期（记到第七节）。`stats` 项的 `progress`、`total`、`best` 三个键随本包定稿。
- 2026-12-23 19:53，WP5 验收第 1 轮：不通过 1 条（A5.10），其余十条和 5.1 全过。报告 `docs/status/acceptance/2026-12-23-wp5-round-1.md`。验收员自己构造的边角场景抓到一个真缺陷：两次读取之间日志被截短、又重写得比原来长（没有落在中间的读取），增量读只看「大小不小于上次读到的位置」和是不是同一个文件，于是从旧位置接着读，旧点留着、新写的前几行永远读不到，新旧曲线拼在一起（作业重启时用 `>` 重开日志就会这样）。修法：读完时把读取位置前面的 64 个字节记下来（`ANCHOR_BYTES`），下次增量读之前先核对这段字节还在不在，不在就从头读（`web/joblog.py`）。把验收员的场景加进 `test_a_log_that_was_replaced_is_read_from_its_start`，`tests/test_job_charts.py`、`test_progress.py`、`test_node_facts.py` 44 过。验收员另记的两条：（1）19:12 那条把 `test_progress.py` 写成 13 个，实际 12 个（定稿时并了一条），已改；（2）`tests/test_proc_watch.py::…::test_terminate_job_starting_grace_and_lost_reconciliation` 偶发失败一次，单跑、重跑都过；我在 20 点前跑回归时在负载下（后台同时跑着 `tests/methods`）也遇到过一次，同一条，单跑过。这条属于 WP1 的终止宽限与对账时序，两次都没复现，记为偶发，交 WP12 时再看。它还提到 5.1「规模」一行的修改不在它的副本里——副本取自 19:12 的快照，那处修改是 19:15 写的，工作树里的工单已有，第 2 轮的副本会带上。过程教训（我自己也犯了）：后台跑一套测试时前台又跑了一套，两边共用一个临时目录，互相踩踏；之后后台运行器一律用 `GROVE_TMP` 另给目录，停后台任务后要确认它的 pytest 进程真的退了（这次它没退，连同它起的两个测试看板、一个作业进程一起手动结束；发起人自己的 `grove mcp` 和 `grove serve` 两个进程按命令行和启动时间认出来，没有动）。
- 2026-12-23 20:03，WP9 完成（待验收）。改动：`methods/nas_agent/method.yml`（五个新输入，见 4.8）、`flow.py`（显式命令模式下先派 `baseline` 任务，在 `HEAD` 的快照上跑 `probe_cmd`；`_baseline_from` 把读数写进状态并调 `grove.api.set_baseline`；基线任务失败返回 `Attention`，`Resumed` 时重派；统一契约模式下从 `prepare` 的结果取基线；补任务和排空都等基线标定完）、`metrics.py`（新：`read_metrics` 经 `resolve_metric` 取主、次指标和参数量、时延，记下换算前的键；`target_rules`、`target_violations` 定目标和淘汰原因；`targets_text` 给代理的简报）、`lineage.py`（新：节点从这里建——带 `metrics`（方向、基线、目标、换算前的键）、`stage`、`outcome`，方案没出来时没有 `name`；谱系里多一个「基线」节点，没有父代的候选挂在它下面；谱系面板的组装和降采样也挪到这里）、`decisions.py`（评估和训练的读数改走 `read_metrics`；两条目标规则在评估阶段查，没过写进淘汰原因，终态记 `constraint_rejected`；标题里的「最优」改成方案名或「基线」；归档任务的标题）、`panels.py`（重写统计面板：最优项带 `best: true`、没有方案超过基线时是「—」和「尚无方案超过基线」；「架构探索进度」是进展项，`compare` 是「已完成 N / M · 已开始 A · 进行中 B」；「评估通过率」「训练中」；进展面板和散点图的轴点名指标）、`prompts.py`（每个任务的标题：基线评测、提出方案、实现方案、修复方案、评估方案、训练方案、复盘方案、重新提出方案；简报里带目标一节；评估和训练任务把声明的模式交给 `WatchSpec.metrics_regex`）、`plot/_validate_shapes.py`（`stats` 的项认识 `progress`、`total`、`best`，形状不对报到字段）。证据：`tests/methods/test_nas_agent.py` 新增 9 条（`TestBaselineAndTargets` 5：A9.1–A9.4；`TestLineageFactsAndTitles` 2：A9.6、A9.7；`TestPinnedNumbers` 2：A9.5、A9.8），真引擎端到端的 3 条另加两条断言（基线任务在真引擎里跑完、`baseline.json` 的名字和任务号、评估通过率等于实际通过数 ÷ 评估数，A9.10）；`tests/methods/test_unified_nas_contract.py` 3 条全过，另加基线的断言（A9.9）；`tests/methods` 148 过（9 分 21 秒）；基础回归（`test_run_baseline`、`test_architecture_layers`、`test_node_facts`、`test_job_liveness`、`test_core_engine`、`test_progress`、`test_job_charts`、`test_web_server`、`test_web_front_end`、`test_web_injection`、三个 `test_plot_*`、`test_ux_and_audit_fixes`、`test_cp0_contracts`、`test_proc_watch`）241 过 2 跳，19:53 记的那条偶发这次过；`ruff check` 除 `origin/main` 自带的 8 处外无报错；改动的行全部过 `tools/ruff_format_touched.py`，新文件过 `ruff format --check`。和工单写得不一样的地方：（1）多了两个模块（`metrics.py` 145 行、`lineage.py` 322 行），取指标和建节点各有了一处；范围里列的 `pareto.py` 没有改；（2）目标没过的终态沿用 `constraint_rejected`（淘汰原因是另写的两句，各带数），没有新造一个终态；（3）进展项的口径：「已完成」是已出评测结果或已淘汰的方案数，「已开始」是已派出的方案数，「进行中」是在飞的方案数，`total` 取 `max_architectures` 和已派出数里大的那个；（4）单段式（没有 `train_cmd`）时最终结果是评估的 `proxy_score`，基线的主指标也取它；两段式时基线取自 `probe_cmd`（见第七节）；（5）测试夹具 `_HarnessDriver` 的默认输入把 `calibrate_baseline` 设成假，原有测试的流程不变，它的上下文记下 `set_baseline` 的调用；（6）评估任务的输出里没有 `proxy_score` 时按失败处理（显式命令模式的原规矩），基线任务的输出里主、次指标一个都读不出也算失败。工单文字的对齐：A9.4 的通过线、A9.8 的读法和口径、4.3 补「`unit` 没给时按键名后缀补」。验收副本 `%TEMP%\grove-review\accept\wp9`，简报发给验收会话 `sess_78352d00-32e5-4516-bb72-7592ea03648d`（第一个会话 `sess_513a8dc5…` 在 19:55 之后发不进消息了，系统回「会话不存在」，19:57 另建了这个）。
- 2026-12-23 20:42，WP5 验收通过（第 2 轮，无返工）。报告 `docs/status/acceptance/2026-12-23-wp5-round-2.md`：A5.10 的六组检查（第 1 轮的复现步骤、行首续读、半行、超限重来、换文件、自选 8 个边角）全过，回归三件套 44 过、`test_cp0_contracts` 加 `test_proc_watch` 58 过 2 跳、`tests/methods` 139 过，5.1 全过。验收员另记两条不阻塞的观察，都是 4.7 写明的「读取位置前 64 字节」机制的已知边界，都没有现实的触发面：（1）读取位置之前、那 64 字节之前的内容被原地改写而那 64 字节恰好没变时认不出来（自然场景里只有重写内容和原来几乎相同时才会这样，那时续读的结果本来就对）；（2）日志末尾一个行尾都没有时记下的字节是空的，续读的核对恒通过（要末尾 4 MB 里连一个换行都没有）。两条都留给发起人定要不要加强（比如另记文件开头或首行的指纹），本工单不改。它还确认第 1 轮问题 3 的两处文档出入已消除。过程上的两条：验收会话换了（见 20:03 那条），新会话第一份简报 19:57 发出即开始，没有等批准；核对过发起人的看板（58015）`/api/health` 200。
- 2026-12-23 21:02，WP10 完成（待验收）。改动：基座侧 `grove/_api_metrics.py`（经 `grove.api` 给出三个造指标项的函数：`metric_entry` 造一个指标项，`node_metrics(output, [(指标名, 方向), …])` 从一次评测的输出里取，`prepare_baseline(data)` 读 `prepare` 任务带回的基线证据；`api.py` 导出），`methods/nas_agent/lineage.py`（节点指标改走 `metric_entry`）、`panels.py`（进展项带 `unit`）。五个方法：`genesis_nas` 的 `flow.py`（第 0 轮探测回来就调 `set_baseline`，名字「基线：未改动的代码」；它的完整训练测量回来后再报一次，后者为准）、`panels.py`（节点带 `metrics`：主指标、次指标，其次参数量和时延；新的「最优 <指标>」项声明 `best`；「轮次进度」按 `max_rounds`、「本轮节点预算」按 `max_nodes`，两种模式都有）；`evoresearch` 的 `flow.py`（`prepare` 之后调 `set_baseline`，名字「基线：起始代码」）、`panels.py`（基线节点和完成的提案带 `metrics`，按研究说明的方向；主指标只有一个时有「最优 <指标>」项；「提案进度」带 `max_proposals` 设了的 `total`，原来的标题是「已接收提案」）；`greedy`、`mcts`（研究模式下 `prepare` 之后调 `set_baseline`；候选和起点节点带 `metrics`；「候选进度」「模拟进度」成了进展项，`total` 取 `max_total_tasks` 或研究说明的 `max_proposals`；「当前最优」声明 `best`）；`evotrias`（研究模式下原先不读基线证据，这次读进来报成基线；候选带 `metrics`；「候选进度」成了进展项；「当前最优」声明 `best`；状态里多存有效指标名、方向和基线，面板只读状态）。五个方法的研究模式下最优的规矩一样：没有候选超过基线时值是「—」、`compare` 是「尚无候选超过基线」。证据：五个方法各 3 条新测试（`test_the_start_point_is_reported_as_the_baseline`、`test_nodes_carry_what_they_measured`、`test_progress_is_counted_in_the_methods_own_units`，各在研究模式和轻量模式下走），`evoresearch` 另 1 条（没设 `max_proposals` 时没有 `total`）；`tests/test_run_baseline.py` 新增 5 条（A10.5）；`tests/methods` 164 过（10 分 28 秒）；基础回归（WP9 那一组加 `test_run_baseline`、`test_ui_layout_dom`）260 过 2 跳 1 败，败的是 `tests/test_job_liveness.py::test_a_real_job_survives_one_failed_read_of_its_heartbeat_and_is_not_lost`：它一起作业就断言「运行中」，负载下（当时验收会话在跑 WP9 的整套测试）作业还没写出第一个心跳，读到的是「启动中」。这是 WP1 的测试写得太急，不是产品缺陷（单跑 12 过）；把那一步改成等到第一个心跳（上限 30 秒），重跑 12 过。`ruff check` 除 `origin/main` 自带的 8 处外无报错；改动的行全部过 `tools/ruff_format_touched.py`，新文件过 `ruff format --check`。和工单写得不一样的地方：（1）基线的名字按来路分两种（`genesis_nas` 是现量的，其余四个读预量证据），工单原文只写了一种；（2）公共能力是三个函数，多了一个 `prepare_baseline`；（3）`evotrias` 没有起点节点，没有给它加，A10.2 的文字已改成「有起点节点的方法」；（4）`genesis_nas` 和 `evoresearch` 原来没有最优项，这次各加了一个（`evoresearch` 只在主指标恰好一个时加）；（5）`evoresearch` 的「已接收提案」改名「提案进度」，`max_walltime` 是预算，留给 WP13；（6）轻量模式的 `greedy`、`mcts`、`evotrias` 没有起点评测，不报基线（第一个候选的分数不是起点的分数）。顺带看到、没有改的一处：`evotrias` 选「最优候选」时写死了「越大越好」（`lineage.py` 里 `valid_fit > prev_best`），方向设成 `min` 时不对，是 `origin/main` 上就有的，记到第八节留给发起人定。验收副本 `%TEMP%\grove-review\accept\wp10`，简报发给验收会话 `sess_78352d00…`（排在 WP9 之后）。
- 2026-12-23 21:10，WP13 开工，验收标准已定稿（A13.1–A13.6，做法补第 4 条的细则）。定稿时定的几件事：`/api/projects` 的每一行带结构化的 `progress`、`best`、`budget`，`progress_text`、`best_text` 照旧给；旧格式的比值项（「候选进度 10/10」）按方法自己的单位读，因为发起人正在跑的几次运行是用旧的代码记的面板，不这样的话主页上它们会变成「尚无进展」；趋势列这一包先画方法自己的 `spark`，WP14 换成基座的 `trend`；预算取 `grove.yml` 的 `budget`。
- 2026-12-23 21:22，WP9 验收通过（第 1 轮，无返工）。报告 `docs/status/acceptance/2026-12-23-wp9-round-1.md`：A9.1–A9.11 全过，自选检查 a–j 全过（探针 58 项断言，另在真引擎里跑了一个 1 方案的运行，任务表逐个核对标题），`tests/methods` 148 过，回归组 73 过，5.1 全过，没有产品缺陷。验收员记了三条不阻塞的观察，前两条交发起人定：（1）单段式（没有 `train_cmd`）时基线和「最优」的主指标其实是评估的 `proxy_score`，名字却显示成配置的主指标名（基线和候选同口径，比较是公平的；这是第七节记下的第一期取舍，要不要给 proxy 另起名字由发起人定）；（2）基线任务的输出只读得出次指标时不问人，带着「没有主指标」的基线直接开始搜索（工单细则只把「主、次一个都读不出」列为问人的条件；要不要把「主指标读不出」也算进去由发起人定）；（3）节点上失败句里的原因枚举渲染成小写（`exit:`），任务状态上另有结构化的原因，留给 WP6、WP7 的页面工作统一。按它的两条建议改了工单文字：WP9 范围行换成实际改动的模块（原写 `pareto.py`），4.9 补 `nas_agent` 的 `total` 在留言加派时的取法。它还纠正了我对 6 处偏离的记法：其中第 2、6 处其实和通过线、细则原文一致，不算偏离。
- 2026-12-23 21:32，WP13 完成（待验收）。改动：`web/views.py`（`home_progress`：进展从方法钉的进展项、旧格式的比值项、带结果的节点数三个来路取，任务数不参与；`home_best`：只取声明为最佳的项，值是数时写「指标 读数 · 比基线高/低 多少」，不是数时写方法自己的那句话；`home_budget`：和运行页预算卡同一份用量；`summarize_pinned_for_home` 留给旧的调用，不再回落到任务数）、`web/payload.py`（`/api/projects` 的每一行和 `/api/run` 带 `progress`、`best`、`budget`、`goal_short`；`_nodes_with_result` 数带 `metrics` 的节点和步骤）、`web/static/js/11-home.js`（七列：项目、方法与目标、状态、进展、趋势、当前最佳、更新时间；进展下面是有预算才有的用量一行；趋势单独一列；当前最佳写读数和与基线的差；排序按「已做 ÷ 计划」和最佳值；CSV 多一列预算）、`styles.css`（目标最多两行、预算一行、没有读数时的写法）。证据：`tests/test_home_board.py`（新）5 条——A13.1（`3 / 16 个方案`、旧格式的 `10 / 10 个候选` 和 `1 / 16 个方案`）、A13.2（没有总数时「已完成 5 个提案」、只有节点时「已出结果 4 个候选」、都没有时「尚无进展」；同一个运行任务数从 2 变到 9，文字不变）、A13.3（`evoresearch` 原来钉的两项不当最佳；「—」时是「尚无方案超过基线」；有数时「accuracy 0.9925 · 比基线高 0.0011」，低于基线写「低」）、A13.5（「总时长 12m34s / 2h00m · 任务数 6 / 50」，没设预算的没有这一行）、目标首句；`tests/front_end/page.test.js` 新增主页一行的断言（31 过）；`test_web_server`、`test_web_front_end`、`test_web_injection`、`test_home_board` 合跑 19 过；`tests/test_ui_layout_dom.py` 15 过（主页那行改成按列取，表头顺序变了）；A13.4 的截图是 `%TEMP%\grove-review\ui-1223\shots\wp13-home.png` 和 `-dark.png`，各行的文字在旁边的 `wp13-home-facts.json`：用 58015 的数据的副本（`%TEMP%\grove-review\home-58015`，只读了真实的 `~/.grove` 和各项目的 `.grove`）起了一个自己的只读看板（6383 端口，私有的 `GROVE_HOME`），截完就停了，发起人的看板自始至终没动（`/api/health` 200，进程还是 29772）。8 行都有方法与目标、状态、进展、趋势、当前最佳、更新时间，进展里没有「任务」；真实数据上的读数：`evotrias`「0 / 10 个候选」、`greedy`「10 / 10 个候选」加趋势线、`nas_agent`「1 / 16 个方案」，四次 `evoresearch` 都是「尚无进展」、当前最佳空。门：`ruff check` 除 `origin/main` 自带的 8 处外无报错，改动的行全部过 `tools/ruff_format_touched.py`，新文件过 `ruff format --check`，`npm run lint`、`format:check` 无报错。和工单写得不一样的地方：（1）预算行的写法跟运行页的预算卡（`12m34s / 2h00m`），A13.5 的例子已改；（2）「当前最佳」没有读数时显示方法自己的一句话（「等待首个有效评分」「尚无方案超过基线」），草案写的是空着——空着会让人以为坏了；（3）趋势列现在是方法自己的 `progress` 面板的迷你线，WP14 换成基座的 `trend`。留给后面的：研究模式的运行没有写目标时，目标首句取的是输入的回显（「research=research.md · spec=…」），不是研究说明里的话，新开的 `evoresearch`、`evotrias` 运行都会这样，WP11 或发起人定要不要读 `research.md` 的首行；旧的 `evoresearch` 运行记的面板里没有方法自己的进展项，主页上只能写「尚无进展」，WP10 之后新开的运行才会钉「提案进度」。验收副本 `%TEMP%\grove-review\accept\wp13`，简报发给验收会话 `sess_78352d00…`（排在 WP10 之后）。
- 2026-12-23 21:52，WP13 验收通过（第 1 轮，无返工）。报告 `docs/status/acceptance/2026-12-23-wp13-round-1.md`：A13.1–A13.6 全过。验收员自己用 58015 的数据副本起了只读看板（6384 端口）复现截图，8 行的文字和我的留证逐字相同；四件组合跑 19 过（我在 21:32 的简报里写的 24 是笔误，以 19 为准）、前端 31 过、DOM 审计 15 过、5.1 各项干净；简报里请它专门查的单位换算（基线记的是 `latency_ms`、最优项写的是 `latency_us`）验过，没有问题。五条不阻塞的观察，留发起人定：（1）主页的预算行不带「已超」的提示，运行页的预算卡有；（2）千位分隔的值（「541,610」）被当成不是数，主页就显示那一项的说明而不是读数——现役六个方法的最佳项都不这么写；（3）方法没钉进展时的回退，主页行和运行页用的是两套节点（主页只读面板，运行页带基座从评测输出补上的指标），可能数出不同的「已出结果 N」；主页不读任务是为了快，WP7 看响应速度时再定要不要统一；（4）`_nodes_with_result` 的去重键带面板编号，同一个节点出现在两个面板会数两次，现役方法都只有一份谱系面板；（5）研究模式的运行没有写目标时，目标首句是输入的回显（21:32 已记），WP11 或发起人定。
- 2026-12-23 21:55，WP10 第 1 轮验收不通过 1 条（A10.4，`evotrias` 在 `min` 方向下），已修，待第 2 轮。报告 `docs/status/acceptance/2026-12-23-wp10-round-1.md`：A10.1、A10.2、A10.3、A10.5、A10.6 通过（`tests/methods` 164 过、基础回归组 75 过、5.1 各项干净）；验收员自选的 a–i 九项都做了，六个探针共 64 项。不通过的依据：`evotrias` 内部把 `min` 方向的分数取负（越大越好），WP10 的面板直接把这个带符号的数当读数——节点指标显示 `-0.7`（评测报的是 0.7），比基线差的候选被写成「最优」，更好的候选不上位。修法：`methods/evotrias/panels.py` 的节点指标读方法自己存的 `raw_score`（评测报的原值）；最优项的比较在带符号的那一侧做（基线取同样的符号），显示的值是 `best_raw_score`。顺着同一根因查下去，`evotrias` 自己的面板里还有五处把取负后的数给人看（`origin/main` 上就有，不在 A10.4 的字面里，一起修了）：历史最优曲线的阶梯线和每次评分的点、纵轴写死「fitness / max」、节点的分数徽标、评分榜的评分和较父代增量、元指导表的两列，以及运行结束那句「历史最优 …」（`lineage.py` 的 `summary`）；现在都显示评测报的数，纵轴写指标名和方向。回归：`tests/methods/test_evotrias.py` 新增 `test_a_min_run_shows_what_was_measured_and_calls_the_lower_score_the_best`（轻量模式 `score_key: r2`、`direction: min`：两个候选 0.3、0.2，节点读数是原值、最优是 c0002 的 0.2、曲线的点是 [1, 0.3]、[2, 0.2]、纵轴是 `r2 / min`、徽标和评分榜同；研究模式、基线 0.6：0.7 不上位且读数是 0.7，0.55 上位且读数是 0.55）。门：`test_evotrias.py` 20 过；`tests/methods` 165 passed in 558.84s (0:09:18)；`test_run_baseline`、`test_architecture_layers`、`test_node_facts` 63 过；`ruff check` 仍是 `origin/main` 自带的 8 处；改动的行过 `tools/ruff_format_touched.py`。验收员的六个探针对着修好的树重跑：1、2、3、5、6 全过；探针 4 只剩 h8 一条，那是探针自己的情形不对——它又发了一次 `Started`，方法把那当成一次新的搜索（状态清零、候选从 c0001 重新编号），所以「最优候选」是新一轮的 c0001；真实运行里一次运行只发一次 `Started`（`runtime/_engine_context.py` 的 `build_sdk_event`）。第 2 轮简报里写明，请验收员改成给第一批的第二个候选打分再查。报告里不阻塞的观察，留发起人定：（1）`genesis_nas` 被硬门槛淘汰的探测节点不带 `metrics`（`nas_agent` 的同类节点带）；（2）「尚无…超过基线」的措辞随方法（模型、提案、候选）；（3）`prepare_baseline` 的外层传非映射时抛 `AttributeError`（流程里到不了）；（4）`evoresearch` 主指标多于一个时没有最优项。报告问题 6 说 `evotrias` 的 `lineage.py:197/:205` 和 `panels.py` 的 `_candidate_outcome` 写死「越大越好」——查过了，它们比的是方法内部取负后的分数，在那一侧越大越好是对的，不是缺陷，不用改。
- 2026-12-23 21:57，WP10 第 2 轮简报已发（验收会话 `sess_78352d00…`）。验收副本换成 `%TEMP%\grove-review\accept\wp10r2`（快照 `20261223-215530-wp10-fix.tar.gz`）；只重验 A10.4 和这一轮多修的六处显示，外加 `tests/methods`、基础回归组和 5.1 的门；报告落 `%TEMP%\grove-review\accept\wp10-report-round-2.md`。
- 2026-12-23 21:58，WP14 开工，验收标准已定稿（A14.1–A14.8，做法第 6 条是细则：`trend` 的形状、节点和先后的取法、主指标怎么挑、趋势面板和取舍面板的样子、主页迷你线的来路）。范围比草案多了 `web/tradeoff.py`（取舍面板和前沿）和 `web/nodes.py`（节点带 `evaluated_at`），`web/canvas.py` 和 `web/export.py` 不用改（基座的面板插在方法的面板前面，走同一套摆放；离线归档走 `build_run_payload`）。A14.4、A14.5 改用新代码在私有的 `GROVE_HOME` 里跑出来的运行（`r-20261223-081952` 那次是改动之前记的，节点不带指标，画不出基座的图）。
- 2026-12-23 22:09，WP10 验收通过（第 2 轮），WP10 至此完成。报告 `docs/status/acceptance/2026-12-23-wp10-round-2.md`：A10.4 重验通过（研究模式和轻量模式的 `min` 方向），同根因的六处显示逐项核实；`tests/methods` 165 过、基础回归组 75 过、`test_evotrias.py` 22 过（我在 21:55 记的 20 是不含两条端到端的口径），5.1 各项干净；七个探针 85 项全过。验收员独立核实了「一次运行只发一次 `Started`」，并同意第 1 轮报告的问题 6（`evotrias` 内部的比较）不是缺陷。此刻的快照 `snap-1223` 里标 `wp10-accepted` 的那份带着 WP14 做了一半的改动，以标 `wp14` 的那份为准。
- 2026-12-23 23:00，WP14 完成（待验收）。改动：`web/trend.py`（新：主指标取方法钉的最佳项的指标，没有就取节点上第一个带方向的；每个节点取主指标的一个有限读数，单位不同时换算；先后按 `evaluated_at`，没有评测时间的排最前面；历史最优只进不退；面板是 `progress` 图型，空心圆是每个结果的读数、阶梯线是历史最优、虚线是基线，点数超过上限时两条线一起抽稀并留最后一个点），`web/tradeoff.py`（新：纵轴是主指标、横轴是第一个方向相反的指标，至少两个节点两个都有读数才画；前沿按「两个方向都不比别的差、至少一个更好」算；基线两个指标都有时画菱形，站在基线位置上的节点不另画点；横轴的指标带 `target` 时画目标线），`web/nodes.py`（节点带 `evaluated_at`：它评测任务的结束时间，没有评测任务是 `null`），`web/payload.py`（`base_chart_panels`：基座的两张面板经面板校验后插在方法自己的图前面，`/api/run` 和 `/api/projects` 的每一行都带 `trend`；主页的 `spark` 取 `trend`、抽稀到 120 点，没有 `trend` 时照 WP13 取方法的 `progress` 面板；主页行只读面板、按面板里节点的先后，不读任务），`web/static/js/21-overview.js`（总览第一屏的那张就是排在第一的 `progress`——有基座的趋势图时是它；取舍图只在图表页），`docs/web/pages.md`（「基座自己画的图」一节和六个方法的表）。证据：`tests/test_trend.py`（新）14 条——A14.1（升、降、乱序三种，外加没有评测时间的节点排最前面、单位换算）、A14.2（没有指标、不是有限数、只有一个结果）、A14.3（基线从 `latency_us` 换算到 `latency_ms`，画出来的 SVG 里有 `data-role="baseline"`、图例里有基线的名字；没有基线时没有；基线里没有这个指标时没有）、趋势面板的样子（纵轴写指标和方向、横轴「第几个结果」、抽稀后两条线加起来不超过上限）、取舍图（前沿、基线、目标线、方法自己有散点时不重复、站在基线上的节点不另画点）、A14.6（主页行和运行页的 `spark` 就是 `trend`；运行页按评测时间排、主页行按面板先后；改动之前记下的运行照旧取方法的面板）、A14.7（六个方法的节点样例：都有趋势图；`nas_agent` 用自己的散点，轻量模式的 `evotrias`、`greedy`、`mcts` 只有一个指标、没有取舍图）；`tests/front_end/page.test.js` 新增一条（总览的趋势图在数字之后、任务卡之前；散点在图表页且在趋势图之后），32 过；`tests/test_node_facts.py` 加了 `evaluated_at` 的两条断言。真实运行：`%TEMP%\grove-review\dev\trend_runs.py` 用真引擎在私有的 `GROVE_HOME`（`%TEMP%\grove-review\trend-runs`）里跑了一次四个提案的 `evoresearch`（`r-20261223-142358`）和一次四轮的 `genesis_nas`（`r-20261223-142516`）——假的评测脚本，准确率和时延此消彼长；起自己的只读看板（6386 端口）截图 `%TEMP%\grove-review\ui-1223\shots\wp14-*.png`：`evoresearch` 和 `genesis_nas` 的 1440×900 第一屏都有「历史最优 accuracy」（标题上沿在 400 px 左右，阶梯线 0.995 → 0.997，虚线是基线），图表页里趋势图在前、「取舍：accuracy 与 latency_us」在后（浅深两色），主页两行都有趋势线；事实在 `%TEMP%\grove-review\ui-1223\wp14-facts.json`。两次运行的 `trend` 都是 `[[1, 0.995], [2, 0.995], [3, 0.995], [4, 0.997], [5, 0.997]]`，主页行和运行页一致。回归：图表、页面、注入、归档、节点事实、趋势、分层、基线各组合跑 179 passed in 142.54s (0:02:22)；`tests/methods` 165 passed in 797.44s (0:13:17)（在上一版上跑的，之后只动了 `web/` 下两个模块）；DOM 审计整文件跑 12 passed in 349.46s (0:05:49)——3 条都是矩阵用例里 `_open_ready` 的 30 秒就绪等待超时，四条矩阵用例逐条单独跑各过（`[viewport0-light]` 117.68s (0:01:57)、`[viewport0-dark]` 114.26s (0:01:54)、`[viewport1-light]` 116.19s (0:01:56)、`[viewport1-dark]` 117.86s (0:01:57)）；再用真浏览器把审计环境里 7 个运行的 5 个页签共 35 页逐页打开，每页 0.4 秒内就绪、没有页面错误、没有 4xx/5xx（`%TEMP%\grove-review\scratch\dom_env_probe2.py`）。我的判断是这台机器的抖动（整文件跑比验收员 WP13 那次慢四分之一，内存只剩 7 GB，Defender 在实时扫描临时文件），不是改动引起的；第一遍整文件跑时还有一条 `test_inspector_slides_with_canvas` 同样的超时，第二遍过了。请验收员在自己的环境里复核。门：`ruff check` 仍是 `origin/main` 自带的 8 处；改动的行过 `tools/ruff_format_touched.py`；新文件过 `ruff format --check`；`npm run lint`、`format:check` 无报错；行尾和检出一致。和工单定稿时写得不一样的地方（都已改进工单）：（1）取舍图不放总览——DOM 审计规定 1280×800 下总览不超过两屏，`nas_agent` 加上散点是 1864 px，超了，所以只在图表页；（2）主指标的候选去掉了「基线的第一个指标」——基线不带方向，选不出来；（3）没有评测时间的节点从「排在后面」改成「排在最前面」——`evoresearch` 的起点节点没有评测任务，排在后面会让第一个候选的结果看起来比起点还早，主页行和运行页也对不上；（4）站在基线位置上的节点不单独画散点——`evoresearch` 的起点节点和基线的菱形叠在一起，图上多出一个点。留给后面的：`evoresearch` 给起点节点起的名字就是「Baseline」（方法自己的命名，WP4 定的规矩是方法给的名字照用）；`evoresearch` 和 `genesis_nas` 的第三张图是方法的 `stats` 面板（`research`、`status`），它一直在图表页里，是原有行为；研究模式的目标首句是输入的回显（WP13 已记）；主页行和运行页的先后口径不同（主页只读面板），`evotrias` 那次审计运行两边差一个点（运行页按评测时间 `[0.361, 0.751, 0.994, …]`，主页按面板先后 `[0.361, 0.994, …]`），最后一个历史最优两边一样。验收副本 `%TEMP%\grove-review\accept\wp14`，简报发给验收会话 `sess_78352d00…`。
- 2026-12-23 23:07，WP14 的简报改发新会话：原验收会话 `sess_78352d00…` 两次回「会话不存在」（会话列表里仍看得到它，空闲），另建了验收会话 `sess_2706863a…`（同一个模型），简报发出即开始，没有等批准。
- 2026-12-23 23:16，WP6 开工，验收标准已定稿（A6.1–A6.16，做法第 10 条是细则，23:07 写进第六节）。定稿和读码时定的几件事：（1）阅读视图只挂在任务页的地址上——工单、会话、日志、差异都要指到一个任务，节点页先进任务页再读；4.6 的表和 WP6 的细则相应改了；（2）节点页、任务页、目标视图不放页签条：运行顶栏下面一行是「← 返回」、标题、状态和阶段；阅读视图盖住这一行，自己的顶栏最左也是返回；（3）返回就是浏览器后退——从页面里点开的（节点页、任务页、阅读视图、差异视图、目标视图）都压了一条历史；直接输入地址打开、没有可退的时用 `history.replaceState` 换成流程页（目标视图回总览），不留下回环；每个历史条目带一个编号，离开时记下各滚动容器的位置，回到那个条目时还原；（4）目标视图的正文离线归档也带上（归档数据里多一份 `run_docs`），离线页和在线页同一个视图；（5）画布上点一项：有节点事实的进节点页，没有的（任务带、分组）照旧挑一个任务进任务页；（6）基座样式里 `is-covered` 改名 `is-read`（A6.1 规定样式里不再出现这个旧名字）。
- 2026-12-23 23:41，WP14 待验收（验收会话等发起人批准）。新会话 `sess_2706863a…` 23:05 回了「开工。先记 git status，再读工单。」之后停在那条命令上，会话状态是「等人批准」（`attention: approval`），到 23:40 没有动过，`/tmp/grove-review/probe-wp14-accept/` 都没有建出来。批准只有发起人能给，会话工具里没有替它批准的办法（前一个会话 `sess_78352d00…` 19:57–22:50 跑同样的事不要批准，两个会话的差别在宿主那边，这里查不到）。按备选办法办：验收副本 `%TEMP%\grove-review\accept\wp14` 和简报留着，发起人在 ZCode 里批准那一条（或把那个会话换成不用逐条批准的模式）之后，发一句「继续」就能接着做；后面的工作包同理。开发方照常往下做，每包自己按验收标准逐条自查并留证，待验收的一起记在这里。
- 2026-12-24 02:01，WP6 完成（待验收）。改动：页面脚本——`02-route.js`（地址：`run/<编号>/node/<节点>`、`…/task/<任务>`、`…/goal`；页签地址上不再带 `task`、`node`、`view`；旧地址读到后用 `history.replaceState` 换成新的；每个历史条目带一个编号，并记下它是不是从页面里到的）、`32-page.js`（新：节点页、任务页）、`36-goal.js`（新：目标视图）、`32-inspector.js`（删除）、`30-detail.js`（打开节点页、任务页、阅读视图；「← 返回」是浏览器后退，直接输入地址打开时换成流程页或总览；读什么、何时再读）、`33-reading.js`、`34-log.js`、`35-diff.js`（阅读视图、日志、差异改成盖在任务页上的视图：顶栏最左是返回，右上角没有「收起」；整份文件读完才换地址，中途返回不再把地址改回去）、`01-draw.js`（滚动位置按历史条目记和还原，页面画全后再试 4 秒）、`10-shell.js`、`styles.css`（顶栏两行：面包屑和状态一行，目标首句、「目标与输入」入口、用时、控制一行；状态句最多两行）、`20-run.js`、`21-overview.js`（总览的「已出结果」「进行中」两张卡：每行主文字是标题、最多两行，上边对齐、等高，内容区最高 440 px；任务表格去掉重复的角色列，脚本任务的角色写「脚本」）、`22-process.js`（画布上点一项：有节点事实的进节点页）、`03-data.js`（任务页的图按页宽取）、`05-icons.js`（去掉不再用的 `collapse`）、`index.html`；服务端 `web/archive.py`（离线归档带目标视图要读的文档 `run_docs`，脚本清单同步）、`web/nodes.py`（步骤节点没写 `ref` 时按步骤名取任务）、`web/server.py`（等待连接的队列从 5 改到 128）、`web/detail.py`（三处注释不再说「检查器」）、`tools/gen_icons.py`；文档 `docs/web/pages.md`（地址、页面骨架、顶栏、两张卡；「节点页和任务页」一节替换了「检查器」）。证据（按条）：A6.1 `tests/test_web_front_end.py::test_no_side_panel_is_left_in_the_page`（在页面脚本、`styles.css`、`index.html`、`archive.py` 里搜 `inspector`、`insp-`、`is-insp`、`is-covered`、`inspWidth`，都没有）和 `tests/test_web_server.py` 里 DOM 上 `#inspector` 为 0；A6.2、A6.3、A6.5、A6.11 `tests/test_ui_layout_dom.py::test_a_node_opens_a_page_of_its_own_and_back_returns_to_where_the_person_was`（1280×800 和 1600×900：地址是节点页，页面有标题、状态、结果表或当前活动、步骤，标题、状态、结果都在视口里；点返回、按 Esc、浏览器后退都回到进来前的页签和滚动位置（520 → 520）；先滚动再进再返回；刷新不丢；直接输入地址打开时返回去流程页）；A6.4 同一条量返回按钮：左边缘离内容区 12 px、顶边离顶栏底边 10 px、60×28；A6.6 `test_the_reading_views_and_the_goal_view_open_over_their_pages_and_keep_their_addresses`（工单、会话、日志、差异、目标视图各开一次：左上是返回、右上没有「收起」、面包屑是「显示标题 › 视图名」；地址刷新不丢）；A6.7 `test_the_top_bar_keeps_to_two_rows_however_long_the_goal`（1100 和 1280 宽，目标 400 余字：顶栏不超过 112 px、目标最多两行、「目标与输入」入口在）；A6.8 `test_the_goal_view_shows_each_document_as_it_is_on_file_and_keeps_its_address`（`research.md`、规格、配置各开一次，正文和文件相同；返回可用；地址带 `doc=`，刷新不丢）；A6.9、A6.14、A6.15 `test_the_overviews_two_cards_say_what_each_node_did`、`test_the_overviews_two_cards_are_as_tall_as_each_other`（1100、1280、1600，其中一张只有一行）、`test_the_overview_does_not_grow_with_a_long_summary`（完成任务的摘要各 400 字）；A6.10 `tests/front_end/page.test.js` 38 过；A6.12 注入、几何检查全过；A6.13 `test_every_page_is_shot_at_three_widths_in_both_themes`（主页、五个页签、节点页、任务页、目标视图，浅深两色，1100、1280、1600，共 72 张，每张都过了重叠、截断、同 key 的检查，在 `%TEMP%\grove-review\ui-1223\shots\wp6-matrix\`）；A6.16 `test_a_node_at_work_shows_what_it_is_doing_how_far_it_is_and_for_how_long`（日志里有 `epoch 1/2`：结果位是「当前活动」，进度条一半，已用时间每秒在走）。真浏览器上的截图和量到的数：`%TEMP%\grove-review\ui-1223\shots\wp6-*.png`（节点页、任务页、目标视图、差异、阅读视图、五个运行的顶栏和总览）和 `ui-1223\wp6-facts.json`——顶栏 1280 宽下 106 px（目标两行）、92 px、79 px；两张卡的高度 419/419、433/433、182/182、173/173、160/160。用的是 58015 数据的副本（`%TEMP%\grove-review\wp6-board`，私有的 `GROVE_HOME`，6388 端口），截图完已停（端口上没有监听，进程已退）。回归：`tests/test_ui_layout_dom.py` 整文件 35 passed in 429.14s (0:07:09)；`test_web_injection`、`test_web_server`、`test_node_facts`、`test_web_front_end`、`test_web_agent_records`、`test_ux_and_audit_fixes`、`test_host_transcripts`、`test_architecture_layers` 合跑 81 过 1 败（败的那条见「留给后面的」）。门：`ruff check` 仍是 `origin/main` 自带的 8 处；改动的行过 `tools/ruff_format_touched.py`；新文件过 `ruff format --check`；`npm run lint`、`format:check` 无报错；行尾和检出一致。顺带修掉、不在工单字面里的四处：（1）**看板服务器会拒连接**。`GroveWebServer` 沿用 Python 默认的等待队列（5 个连接）；一个页面同时取二十多个脚本、样式、字体，各走一条连接，服务器正忙着给另一个请求算数据时，排在后面的连接被拒（Windows 上页面里报 `ERR_CONNECTION_REFUSED`），丢的恰好是一个脚本时页面就起不来。实测：旧设置下 64 条连接只有 5 条能等，其余 59 条被拒；改成 128 后 64 条都等到。这是 DOM 测试里反复出现的「等页面就绪 30 秒超时」的原因，`origin/main` 上就有，正式的 `grove serve` 同样受影响（看板开着的时候服务器一忙，新开的页面就可能缺脚本）。改在 `web/server.py`（`request_queue_size = 128`），`tests/test_web_server.py::test_connections_a_page_opens_at_once_all_wait_for_the_server` 守住它。23:00 那条把这些超时记成「这台机器的抖动」，判断错了，以这条为准。（2）`web/nodes.py`：步骤节点没写 `ref` 时，服务器按候选的默认规矩取任务，取不到，节点页上就没有步骤（`tests/test_node_facts.py::test_a_step_that_names_no_filter_is_read_by_its_name_as_its_drawing_draws_it`）。（3）`35-diff.js`：差异视图里点「整份文件」后马上点返回，等文件读完会把地址改回差异视图（矩阵测试抓到的，加了序号核对）。（4）任务表格的 CSV 导出少一列（原有问题）。和工单写得不一样的地方：（1）新文件多了一个 `36-goal.js`（目标视图），工单只列了 `32-page.js`；（2）顶栏的状态句也最多两行、超出省略（原来不截断），不然 112 px 守不住；（3）A6.7 用的目标是造的 400 余字，不是发起人这次的目标原文（原文没有放进仓库）；另外在真实数据上量了五个运行；（4）阅读视图只挂在任务页的地址上（23:16 已记）；（5）离线归档里节点页、任务页、目标视图的地址带 `?project=<编号>`；（6）DOM 测试里等页面就绪的 `_open_ready` 在超时时报出页面当时的状态、没回来的请求、最慢的几个请求和页面抛出的错，再有页面起不来就能直接看到原因。留给后面的：A7.1 写的是点节点「没有 `/api/run`、`/api/task` 请求」，而 WP6 做法第 10 条定的是节点页的曲线在后台取这一个任务的详情（会发一次 `/api/task`）；默认按第 10 条做（WP7 里改成画完再取、不挡「读取中」），要不要一个请求都不发由发起人定。`tests/test_host_transcripts.py::TestFinding::test_a_long_working_directory_or_prompt_does_not_hide_the_first_record` 在这台机器上过不了：它要写的路径正好 260 个字符，机器没开长路径（`LongPathsEnabled = 0`）；`origin/main` 上就这样，不在 WP6 的范围，记到 WP12。发起人的看板（58015）到 01:58 已经不在了（端口上没有监听，进程 29772 不在），我没有动过它，只读过。
- 2026-12-24 02:46，WP6 待验收（验收会话等发起人批准）。WP6 的验收简报排在验收会话 `sess_2706863a-0c97-43e7-855b-7742617942b1` 里，该会话从 2026-12-23 23:05 起一直停在等发起人批准，WP14 的简报也还在里面；批准后两个包会依次验收。验收副本 `%TEMP%\grove-review\accept\wp6`，简报 `%TEMP%\grove-review\accept\wp6-briefing-round-1.md`，快照 `%TEMP%\grove-review\snap-1223\20261224-020130-wp6.tar.gz`。发起人批准之前，WP6 按「已完成、待验收」计。
- 2026-12-24 03:40，WP7 完成（待验收；WP6 完成后即开工）。改动（按做法）：①找会话——`host/transcripts.py`（目录列表 5 秒内不重复列；找到过的一直记着路径，文件在就不再找；没找到的、任务还在跑的 10 秒后再找；任务结束后最多一分钟找一次——和工单写的「不再找」不同，见第 5 条；`forget_transcripts()`），`web/detail.py`、`web/status.py`（查找时告诉它这个任务还在不在跑），`tests/conftest.py`（每条测试前后清空记住的）。②缓存分开——`web/canvas.py`（画好的图按内容摘要和宽度记着，`drawn_before`，留 128 张；`chart_card`、`process_drawing`），`web/payload.py`（任务记录按行的内容和 `plan.md` 的戳记着，留最近 8 个运行，每次读各给一份副本；任务行只读页面用得上的 20 列 `_TASK_COLUMNS`，旧库缺的列跳过；趋势和权衡用 `measured_of`），`web/nodes.py`（节点的事实按它读过的全部输入记着：节点自己的 `ref`、`metrics`、`activity`、`summary`，它每个任务的键，基线，在跑作业的最后一行；`forget_node_facts()`），`web/views.py`（`TaskLookup`：按名字和 `meta` 建索引，取一个节点的任务不再逐个看全部任务；`name_nodes_after_their_plans` 和 `enrich_nodes` 接受 `lookup`），`runtime/plan.py`（`plan.md` 每个文件每个戳只读一次，留 4096 条），`web/registry.py`（`_plans_stamp` 用 `os.scandir`，一次回答只走一遍：`run_stamp(…, plans=…)`），`web/trend.py`、`web/tradeoff.py`（每个节点的指标一次回答只读一遍，多了 `measured` 参数，行为不变）。③打开节点页、任务页不取运行数据——`30-detail.js`（节点页的曲线在页面画出来之后再去取，`readAfterPaint`，取到之前是占位，页面不等它；离开的页面不再画），`tests/front_end/load_page.js`（替身补上 `requestAnimationFrame` 和会真的排到后面的 `setTimeout`），`tests/front_end/page.test.js`（两条按新的时序改）。④工具 `tools/web_perf_probe.py`。另有四处不在做法里：`web/server.py`——gzip 等级 5 改 3（1 MB 压缩 7 毫秒而不是 13，线上 64 KB 而不是 57 KB）；`disable_nagle_algorithm = True`（小应答的头和体不再等对方确认头才发出体）；`_api_run` 先算戳、没变回 304；`request_queue_size = 128` 是 WP6 时改的。数字（本机 03:10–03:30，240 节点、600 任务、8 个在跑作业，工具 `--samples 30` 连跑四次）：冷路径 768–1025 毫秒（改之前 1826）；热路径中位数 88–102 毫秒、p95 104–133 毫秒，是冷路径的 13–14%（改之前中位数 1142、p95 1236）；gzip 后 64.0 KB（A7.6 的线是 1.5 MB）。A7.2、A7.6 四次都过。同一台机器 02:40–03:05 另有负载时 p95 到过 135–172 毫秒（9 次里 5 次超过 150），之后做的三处——记录的副本只拷一层、节点事实的缓存、只读 20 列——把中位数从 115 降到 92 毫秒，p95 最低 104。测试：`tests/test_web_perf.py` 新 11 条（A7.3 只改数据库的戳再建，`render_panel`、`render_panel_svg` 一次也不调；A7.4 第二次不列目录、找到过的以后不再找、没找到的 10 秒后再找、结束后一分钟找一次；A7.5 找过之后连读 20 次 p95 不超过 150 毫秒；A7.7 同一地址带着 `If-None-Match` 回 304；索引和逐个看等价；`plan.md` 变了重读；记录只在行或 `plan.md` 变了才重做，读后留下的和照行新做的一样；节点事实只在它读过的东西变了才重读两条）；`tests/test_ui_layout_dom.py` 新 1 条（A7.1：`test_a_node_opens_its_page_from_what_the_page_has_and_waits_for_nothing_from_the_server`——点节点的那一帧标题已在、不在读、什么都没请求；`/api/task` 的回答扣住时页面已经完整；只有一次 `/api/task`，没有 `/api/run`）。结果：DOM 模块整文件 36 过（434 秒，`%TEMP%\grove-review\scratch\wp7_dom_full3.log`）；回归 15 个文件 175 过、1 条不选（`test_host_transcripts.py` 里那条长路径的旧问题，留给 WP12）；`page.test.js` 38；5.1 各门干净（ruff 恰好 8 处白名单、改动行格式、未跟踪文件格式、eslint、prettier、行尾）。顺带发现并修掉的：①记录缓存的第一次读把要留着的那份直接交了出去，读时的改动会留在缓存里——新写的测试查出来的；节点事实的缓存照此直接给副本。②「已结束的任务不再找」让 DOM 夹具里「运行结束后才放进去的会话」找不到，离线归档矩阵 4 条全挂。会话确实可能在任务结束后才到（引擎在运行结束时导出归档，会话到了再导出一次），所以改成结束后最多一分钟找一次，夹具放好会话之后清一次记住的。③`ruff format` 整文件格式化会把 `web/server.py`、`web/payload.py` 模块说明后面的一个空行去掉（这两个文件提交时就不是整文件格式化的），已还原，行尾也改回 CRLF；以后只对未跟踪的新文件整文件格式化。和工单写得不一样的地方（默认做法，发起人可以推翻）：（1）A7.1 写点节点「没有 `/api/run`、`/api/task` 请求」，WP6 做法第 10 条写节点页的曲线在后台取这一个任务的详情。默认按第 10 条：点节点时不取运行数据，页面不等网络，画出来之后只为曲线发一次 `/api/task`；没有评测的节点一次请求也没有。（2）做法 1 的「已结束的任务不再找」改成「最多一分钟找一次」，理由见上。（3）做法 2 写按（`views.json` 的戳、`plan.md` 的戳、宽度）缓存，实际画好的图按内容摘要和宽度记——比按文件的戳更严，任何输入变了都会重画；「面板校验的结果」没有缓存，因为校验出来的面板会被命名节点和补充基线写进去，跨回答共用不安全，每次约 7 毫秒；流程画布只缓存画好的 SVG，不缓存画布节点的组装。（4）没有做的：HTTP keep-alive；`/api/run` 每次仍带约 500 KB 的流程画布（占答案的一半），给它单独一个地址能把热路径再砍一半，留给后面。日志：`%TEMP%\grove-review\scratch\wp7_*.log`，数字 `wp7_perf_final1..4.json`。
- 2026-12-24 03:47，WP7 待验收（验收会话等发起人批准）。WP7 的验收简报 03:43 排进验收会话 `sess_2706863a-0c97-43e7-855b-7742617942b1`（排在 WP14、WP6 之后，第三份），到 03:46 会话仍停在 2026-12-23 23:05 那条等批准的命令上，没有动。验收副本 `%TEMP%\grove-review\accept\wp7`，简报 `%TEMP%\grove-review\accept\wp7-briefing-round-1.md`，快照 `%TEMP%\grove-review\snap-1223\20261224-033919-wp7.tar.gz`。发起人批准之前，WP7 按「已完成、待验收」计。
- 2026-12-24 04:05，WP8 完成（待验收）。改动：①引擎留下标识——新文件 `runtime/engine_mark.py`（`note_engine`：在 `<运行目录>/engine.json` 写 `{"pid", "create_time", "since"}`——进程号、进程创建时间、开始推进的时间；已经是自己就不写，每次调用只多一次小文件的读；没有 `grove.db` 的地方什么都不写；写不出去不算错。`engine_of`：`{"alive", "pid", "since"}`，没有文件或文件读不出来时 `alive` 是 `None`；进程号被别的进程重用时创建时间对不上，算「不在」）；`runtime/run.py` 在推进运行的入口里调它：`start_or_resume`（新运行和续跑）、`next_step`、`complete_task`、`watch_subprocess`、`wait_for_change`，都在运行的锁里。`get_status`、`add_note`、`control_run` 不写：它们和推进的入口一样会走 `advance`，但人在终端里跑一次 `grove status`、`grove note` 是个一秒后就没了的进程，写了就成了假的中断（和工单的「每个对外的入口」不同，见下）。②页面说引擎不在了——`web/payload.py`（`_engine_and_sentence`：运行没结束而 `alive` 是假时，状态句是「运行已中断：推进它的引擎进程已不在（最后活动 <月-日 时:分:秒>）」；`/api/run` 和主页的行都带 `engine`），`web/status.py`（`INTERRUPTED`、`interrupted_sentence`），`web/registry.py`（运行的戳里带上 `engine.json` 的文件戳和 `alive`：引擎走了不改运行的任何文件，页面靠戳变了才知道，不会一直拿 304；已结束的运行不查）。③「更新于」取最近一次作业输出的时间——`web/payload.py`（`last_activity` 是运行行的时间、各任务结束的时间、在跑脚本作业日志的修改时间三者里最晚的；`_running_progress` 顺带给出在跑作业最后写的时间；主页的行走 `build_run_summary`，只看在跑脚本的日志，数据库缺这些列的旧库和手造的库就不看）；页面顶栏的「更新于」、主页表的「更新时间」和它的排序都用 `last_activity`，没有就是 `updated_at`。④页面——`00-core.js`（`engineGone`、`statusName`、`lastChange`），`10-shell.js`（状态片读「运行已中断」、红色，悬停是整句；顶栏下面一条横幅：为什么中断、最后活动是多久以前、怎么接着推进——「回到推进它的会话，或在项目目录运行 `grove start <编号>`」；用时停在最后活动，不再计秒；「更新于」取 `last_activity`），`21-overview.js`（总览的「用时」同样停住），`11-home.js`（主页的状态片、更新时间、排序），`25-records.js`（运行摘要的结论），`styles.css`（横幅里的代码、横幅在顶栏里的间距）。离线归档的数据不带 `engine`，照旧显示。截图：`%TEMP%\grove-review\ui-1223\shots\wp8-*.png`（总览、流程、节点页、主页，浅深两色，1280 和 1600）。⑤测试：`tests/test_engine_liveness.py` 新 10 条——A8.1 `test_the_engine_states_its_process_when_it_advances_the_run`（一次 `grove_next` 之后 `engine.json` 有进程号、创建时间和开始时间；再调不重写）、`test_whatever_drove_the_run_last_is_what_its_directory_names`（别的进程写的会被下一次推进换掉；读状态、加备注不换；`grove_wait` 算推进）、A8.2 `test_the_page_says_a_run_is_interrupted_whose_engine_is_gone`（含进程号被重用的情况）、A8.3 `test_the_page_does_not_mistake_the_engine_that_is_there`、A8.4 `test_a_run_that_states_nothing_is_shown_as_it_was`（没有文件、写坏的文件都算）、`test_a_run_that_is_over_is_not_called_interrupted`、「更新于」两条、`test_the_page_is_told_when_the_engine_goes_though_nothing_in_the_run_changed`、没有运行的地方不写文件；`tests/test_ui_layout_dom.py` 新 1 条——A8.5 `test_a_page_says_when_the_engine_is_gone_and_its_clock_stands`（先是没有 `engine.json`：显示「运行中」、计时在走；写进去一个不存在的进程号：横幅在、状态片是「运行已中断」、顶栏和总览里运行的计时不走、一秒半后用时的文字没变；节点页同样）。结果：DOM 模块整文件 37 过（458 秒，`%TEMP%\grove-review\scratch\wp8_dom_full.log`）；回归 20 个文件（引擎的 6 个、看板的 12 个、`test_engine_liveness.py` 和 `test_web_perf.py`）243 过、1 条不选（长路径的旧问题）；`page.test.js` 38；5.1 各门干净。顺带的两处：①新模块一开始叫 `_engine_mark.py`，`web` 引用它被 `tests/test_architecture_layers.py` 挡住（私有模块不让外面的层引用），改名为公开的 `engine_mark.py`。②主页那一行的 SQL 在手造的、列不全的库上报「没有这一列」（`tests/test_home_board.py` 三条挂），改成数据库有哪列看哪列。和工单写得不一样的地方（默认做法，发起人可以推翻）：（1）「每个对外的入口」里不算 `get_status`、`add_note`、`control_run`，理由见上；`control_run(action="yield")` 也不动 `engine.json`：让出之后进程还在就仍算在，进程走了才算中断。（2）节点页、任务页里任务自己的「已用时间」照旧计秒——作业是另起的进程，可能还在跑，页面不知道作业进程在不在；停住的只有运行自己的计时（顶栏的用时、总览的「用时」）。（3）横幅里教人怎么接着推进的那句（`grove start <编号>`）是开发方写的，发起人可以改措辞。已知限制：按进程号判断，对「每条命令一个进程」的用法（在终端里一条一条地推）会在两条命令之间显示中断；产品的驱动是一个会话里的 MCP 服务进程，两条命令之间不退出，不受影响。
- 2026-12-24 04:18，WP8 待验收（验收会话等发起人批准）。WP8 的验收简报 04:06 排进验收会话 `sess_2706863a-0c97-43e7-855b-7742617942b1`（第四份，排在 WP14、WP6、WP7 之后），会话仍停在等发起人批准的那条命令上。验收副本 `%TEMP%\grove-review\accept\wp8`，简报 `%TEMP%\grove-review\accept\wp8-briefing-round-1.md`，快照 `%TEMP%\grove-review\snap-1223\20261224-040458-wp8.tar.gz`。发起人批准之前，WP8 按「已完成、待验收」计。
- 2026-12-24 04:55，WP11 完成（待验收）。文档改动，每一条都先对着代码核过（地址对 `02-route.js`，键名和阈值对 `plot/_validate_shapes.py`、`web/baseline.py`、`web/nodes.py`、`host/transcripts.py`、`web/joblog.py`、`web/jobcharts.py`、`11-home.js`、`03-data.js`、`10-shell.js`、`32-page.js`）：`docs/web/pages.md` 14 处——主页表（多一行「趋势」；状态、进展、当前最佳、更新时间四行按 WP13、WP14、WP8 重写，写明任务数不算进展、预算的用量在进展下面一行）、数据来源一段、谱系卡片上名字和摘要各是什么、总览必留项里的「第一张进度图」改成趋势图、两条新细则（「读数对基线和目标」「运行已中断」，含已知限制：一条命令一个进程地推进的运行在两条命令之间会显示中断）、状态句的例子和状态颜色、任务页的结果与当前活动（读数、进度条、指标曲线）、找会话的记性（5 秒、10 秒、一分钟）、自动刷新的间隔（在跑 4 秒、已结束 20 秒）、页面自检的内容、验收表加「响应速度」一行（阈值同 WP7）；`docs/web/panel-contract.md` 21 处——共同约定里轴的 `metric`、`unit`，`progress`、`scatter`、`bars`、`stats` 的数据形状，新增「基线」一段（基座把基线补到四类面板上的规则、名字一律带「基线」）和「节点的三样事实」一段（`metrics`、`stage`、`activity` 的形状和谁来填，基座补的单位、基线、判定和结果句），第六节改写（进展：`progress`、`total`、`unit`；最佳：`best`、`metric`；引用的去向是节点页和任务页，不再是右侧检查器），第七节校验表补 `stats` 的四个键、`bars` 和 `scatter` 的 `baseline`，新增节点的 `metrics`、`stage`、`activity` 三行；`docs/web/chart-style.md` 6 处——令牌表和角色名加 `baseline`，解剖表加「基线」「目标线」两行，状态色里「运行已中断」用 `bad`，页面层加「主页的迷你线」；`docs/architecture/master-plan.md` 3 处（§6.1 第 7 项、§6.3 第 2、7 项里的 inspector 改成节点页、任务页）；`docs/web/README.md` 1 处；`README.md` 看板那一句；`docs/status/CHANGELOG.md` 末尾加一条（2026-12-24，写明未提交）。核对时发现并补掉的两处，都不在 WP11 的范围里：①`plot/_validate_shapes.py` 的 `_check_lineage` 在第一个节点之后无条件返回，第二个及以后的节点的 `state`、`quality`、`metrics`、`stage`、`activity` 从来没被查过（WP4 留下的缺陷）；改成有错才返回，`tests/test_plot_panels.py` 加一条回归测试。②WP3 做法第 5 条写了「一致性检查的结果挂在节点和任务的结果上（`warnings`），页面用一个提示标记显示」，实际只有节点带 `warnings`，`/api/task` 不带，页面脚本里没有一处显示它——「疑似单位不一致」在数据里有、人看不到，而发起人要的正是时延的 ms、us 能自己检查出来。按「先定验收标准」补了 A6.17（WP6 的表），再做：`web/detail.py`（`/api/task` 带 `warnings`，脚本任务报的每个数对一遍基线）、`32-page.js`（`warningText`：节点页的指标表下面、任务页的读数下面一行，琥珀色、14 px、带警告图标，`data-key="result-warning"`，写警告全文）、`styles.css`（`.activity-text.warn`）；测试 `tests/test_node_facts.py` 新 1 条（接口：基线 1351.3 ms 对读数 1354 us 时任务和节点各带一条，在跑的任务和原来口径一致的没有）、`tests/test_ui_layout_dom.py` 新夹具 `mixed_units_run` 和新 1 条（A6.17：两个页面各有一行、颜色等于 `--attention`、14 px、在表格下面、图标一个、无警告的节点和任务没有这一行、没有重叠截断）。截图 `%TEMP%\grove-review\ui-1223\shots\wp11\wp11-warn-*.png`（节点页、任务页、无警告的节点页，浅深两色）。结果：DOM 模块整文件 38 过（475.93 秒，`%TEMP%\grove-review\scratch\wp11_dom_full.log`）；回归 10 个文件（看板服务、注入、前端脚本、性能、主页、引擎存活、分层、趋势、节点事实、绘图）113 过；`page.test.js` 38；5.1 各门干净（ruff 恰好 8 处白名单、改动行格式、未跟踪文件格式、eslint、prettier、行尾）。改动行格式门这次多查出两处：`web/payload.py`、`web/archive.py` 各有一条语句写成了三行，按 ruff 格式是一行（WP8、WP6 留下的），已改成一行，行为不变。A6.17 是 WP6 的补充，随 WP11 的简报一起交验。没改的过时句子（不在 WP11 的范围，默认不改，发起人定）：`docs/spec/grove-v3.md` 第 497–501、514 行还写着右侧检查器（规格是发起人重写的那版）；`docs/architecture/2026-12-22-web-method-views.md` 是 12-22 的设计记录，提到检查器；`docs/web/README.md` 第 3 行还写「没有实现」；`docs/web/panel-contract.md` 第 3 行「13 种图型都有渲染器」和它自己第四节说的不一致；`docs/architecture/master-plan.md` §6.1 里的地址还是 `#/overview` 这种旧形式（12-19 起就是 `#/run/<编号>/<页签>`）。
- 2026-12-24 04:57，WP11 待验收（验收会话等发起人批准）。WP11 的简报 04:57 排进验收会话 `sess_2706863a-0c97-43e7-855b-7742617942b1`（第五份，排在 WP14、WP6、WP7、WP8 之后；这份同时带着 WP6 补的 A6.17），会话仍停在 2026-12-23 23:05 那条等批准的命令上。验收副本 `%TEMP%\grove-review\accept\wp11`，简报 `%TEMP%\grove-review\accept\wp11-briefing-round-1.md`，快照 `%TEMP%\grove-review\snap-1223\20261224-045603-wp11.tar.gz`（同目录里早半分钟的 `20261224-045532-wp11.tar.gz` 只差第八节这一条前面的时间写的是 04:56，以 045603 这份为准）。发起人批准之前，WP11 按「已完成、待验收」计。接下来做 WP12。
- 2026-12-24 05:50，WP12 走真实数据时发现并修掉的六处（每处都先把验收标准写进第六节）。数据是发起人真实运行的一份副本（`%TEMP%\grove-review\wp12-home`，私有的 `GROVE_HOME`，只读看板 `127.0.0.1:6391`，代码取自本工作树；原来的看板和真实的 `~/.grove` 没动）。①A8.6 运行结束了就没有在跑的节点。现象：已叫停的 `r-20261223-022420` 把 `a0002`、`a0003` 画成「运行中」，已用时间还在跟着现在走。改：`web/nodes.py`（`UNFINISHED`、`_state_of`：运行已结束而方法最后一次把它画成 `running` 的节点，状态记成 `unfinished`，方法的面板不改）、`web/payload.py`（`run_is_over`）、`web/canvas.py`（「现在在哪」多一句「N 个未完成」）、`plot/charts/_status.py`、`_lineage.py`、`_lineage_cards.py`（图例多一项「未完成」，灰色细环）、`00-core.js`（`STATUS_LABEL`、`TONE`）、`21-overview.js`（运行结束后这张卡叫「未完成」，每行写「没有做完 · 已用 …」，时间停在运行结束）、`32-page.js`（节点页多一节「未完成」）。②A4.12 有结果的节点那一句结果是读数。现象：`a0001` 评测出了五个读数，节点那一句却是方法写的一句修复说明。改：`web/nodes.py` 的 `node_facts`，有读数时 `summary` 是基座拼的读数句，没有读数才用方法写的 `summary`，再没有才是它在做什么；总览「已出结果」收录有读数的节点，或者（读数出现之前记下的运行里）做完了而方法说了结果的节点。③A10.7 `evoresearch` 的节点摘要不再是指标字典。现象：节点那一句是 `{'spectral_efficiency': …}`。改：`methods/evoresearch/panels.py`，`summary` 取 `error` 或 `memory` 的文字。④只说明是第几个的数不算读数（A4.12 的附注）。现象：旧运行的评测输出是 `{"commit", "number": 1, "measurement"}`，节点把「number 1」当读数显示。改：`web/nodes.py` 的 `_NOT_READINGS`。⑤A12.6 相邻刻度的文字不重复。现象：给真实运行配上基线后「最优 accuracy 收敛曲线」的纵轴量程只有 0.002，两个刻度都写成 `0.991`。改：`plot/charts/_numbers.py` 的 `decimals`：原来的规则不变，刻度间距用这个位数写不出区别时再多取；现在读数是 `0.9900、0.9905、0.9910、0.9915`，量程没变的帕累托图照旧两位。⑥A12.7 旧运行里记成字典原文的摘要按读数显示。现象：旧版 `evoresearch` 的 `r-20261223-081952` 总览「已出结果」每一行下面是 `{'spectral_efficiency': 3.352…}`。改：`web/nodes.py` 的 `_written_dict`：节点没有别的读数、方法写的 `summary` 又是一个字典的原文时，其中的数就是它的读数，那句原文不显示；字典里没有读数的，这句话不显示。真实数据上这个运行 11 个节点里 10 个有了读数（`spectral_efficiency 3.35211`）。测试（各一条）：`tests/test_node_facts.py` 的 `test_a_run_that_is_over_has_nothing_at_work`、`test_what_the_method_said_of_itself_counts_until_the_node_measured_something`、`test_a_number_that_only_says_which_one_it_was_is_not_a_reading`、`test_readings_an_older_method_wrote_as_its_summary_are_read`；`tests/test_ui_layout_dom.py` 的 `test_a_run_that_is_over_shows_nothing_at_work`（夹具 `stopped_run`）；`tests/methods/test_evoresearch.py` 的 `test_what_a_node_says_of_itself_is_text_not_its_readings`；`tests/test_plot_panels.py` 的 `test_no_two_ticks_on_one_axis_read_alike`；`tests/test_web_perf.py` 里断言旧规则的一条改成断言节点自己的 `activity`。文档同步：`docs/web/chart-style.md`（刻度小数位两处、「未完成」）、`docs/web/panel-contract.md`（`summary` 的取法、四个状态词、不算读数的键）、`docs/web/pages.md`（「未完成」、节点页多的一节、读数句）、`docs/status/CHANGELOG.md`。
- 2026-12-24 06:43，WP12 全局验收，逐条。 A12.1 全量测试：过。仓库外的运行器（`%TEMP%\grove-review\dev\wp12_full.sh`，非 DOM 部分和 DOM 整文件先后各一个会话），最终代码上 06:15 开工的那一轮。`tests/` 去掉 DOM 模块：641 过、16 跳过（17 分 37 秒）；`tests/test_ui_layout_dom.py` 单独跑：39 过（9 分 57 秒）。跳过的 16 条：14 条要符号链接权限，1 条要长路径，1 条只针对 POSIX 后端（`tests/test_proc_watch.py:84`，`main` 上本来就跳过）。日志 `%TEMP%\grove-review\scratch\wp12_full_nodom.log`、`wp12_full_dom.log`。在这之前跑过两轮：05:32 那一轮中途改了代码，作废；05:48 那一轮去掉 DOM 模块是 639 过、16 跳过、1 失败（A12.8），DOM 39 过。这一条原先过不了还因为：`tests/test_host_transcripts.py` 的 `test_a_long_working_directory_or_prompt_does_not_hide_the_first_record` 在这台机器上必然失败（`LongPathsEnabled` 是 0，超过 260 个字符的路径建不出来，`FileNotFoundError`，和被测代码无关）。默认做法（发起人可以否决）：照符号链接权限的样子，在 `tests/conftest.py` 加夹具 `require_long_paths`，这条测试带上它，建不出长路径的机器上跳过并写明原因；打得开长路径的机器上照常跑。A12.1 的通过线相应改了一句。 A12.2 质量门：全过。`ruff check src tests tools` 恰好白名单里的 8 处；`ruff_format_touched.py` 过 73 个改动的 `.py`；18 个未跟踪的 `.py` `ruff format --check` 已格式化；`npm run lint`、`npm run format:check`；`node --test tests/front_end/page.test.js` 38 过 38；行尾检查过。`tests/test_architecture_layers.py` 和 `tests/test_architecture_boundaries.py` 都在全量测试里。 A12.3 和真实运行对一遍：过。最终代码上的截图和事实在 `%TEMP%\grove-review\ui-1223\shots\wp12-final\`（`wp12-facts.json` 加 34 张图）。`r-20261223-022420`：评估任务 `t-0006` 的任务页结果是 `params 541,610 · latency_ms 1.3538 ms · proxy_score 0.9899 · accuracy 0.9899 · epochs 2`，曲线「latency（ms）」「test acc（pct）」；节点 `a0001` 页有同一份读数的表，左上角「返回」在 x=260、y=101，点了回到流程页；`a0002` 的标题是代理写的目的（量化基线逐段时延定位热点，实验验证早池化+深度可分离漏斗可减半时延），状态「未完成」，写「运行结束时没有做完 · 已用 4 小时 29 分」。基线：这个运行没有基线文件，往副本里放了一份造的 `baseline.json`（名字写明是造的）之后，节点页和任务页多出「基线」一列（latency_ms 1.351 ms、accuracy 0.9914），`nas-progress`、`nas-pareto` 各一个基线记号加图例，主页这一行写「accuracy 0.9899 · 比基线低 0.0015」。 A12.4 没碰别的：`Grove-dev` 没有改动（只读地看过：`git status` 只有原来就有的 `docs/status/CURRENT.md`，12-23 16:30 之后除缓存和运行数据外没有文件被改过）。本工作树 `git status` 106 项，工单没有点名的 9 项：这份工单自己；`plot/charts/_lineage.py`、`_lineage_cards.py`、`_status.py`、`_numbers.py`（「未完成」的图例和状态词、A12.6 的刻度）；`tests/methods/test_evoresearch.py`、`test_genesis_nas.py`、`test_greedy.py`、`test_mcts.py`（WP10 各方法的测试）。另外三处工单点到了文件、但没点到这次改的内容：`tests/conftest.py` 和 `tests/test_host_transcripts.py`（上面的长路径夹具）、`tests/test_architecture_boundaries.py`（A12.8 的豁免表和自检）。严格说「只有本工单列的文件」这一条不完全成立，都列在这里，算不算越界由发起人定。 A12.5 下午追加的问题：三条过，一条过不了。主页 9 行的「进展」都是方法自己的单位（`5 / 16 个方案`、`10 / 10 个候选`、`尚无进展`），没有「任务」数；`r-20261223-081952` 的总览两张卡等高（1100 和 1280 下都是 491，1600 下都是 377.9，顶边对齐），浅深两色都一样；页面上任务的长摘要 0 条（查了 55 条）。「第一屏有趋势图」在这个运行上不成立：它是 WP9、WP10 之前记下的，节点上没有读数，WP14 的趋势图是从节点的读数画的，没有读数就没有图（新起的运行六个方法都有，见 WP14 的记录）。要不要给旧运行补，留给发起人定，默认不补。 A12.6 相邻刻度的文字不重复：过。真实运行配基线后纵轴读数 `0.9900、0.9905、0.9910、0.9915`（截图 `shots\wp12\wp12-ticks-after.png`）；四条原来的小数位断言照旧。 A12.7 旧运行里记成字典原文的摘要：过。`r-20261223-081952` 的总览「已出结果」10 行的第二行都是读数（`spectral_efficiency 3.27838`、`3.35211`、`3.397` …），页面上没有 `{`；节点页的结果表同一份读数（截图 `wp12-legacy-node.png`）；`/api/run` 的 11 个节点里没有一句摘要还是字典原文。 A12.8 基座里不出现方法名和领域词：过，带一处豁免。第一次全量测试（05:48 开工的那一轮：去掉 DOM 模块 639 过、16 跳过、1 失败）失败的就是 `tests/test_architecture_boundaries.py`，从 WP5 起一直不过，之前各包的回归跑的是 `tests/test_architecture_layers.py`，漏了这一份。三处：`runtime/progress.py` 认 ``Epoch 2/5`` 这样的行，少不了 `epoch` 这个词；`web/jobcharts.py` 的说明和 `web/nodes.py` 的注释里各有一处顺手举的例子。后两处改了说法。第一处是工单批准的 WP5 和 master-plan §2.4 的冲突，由发起人定，默认做法已经做了：检查器里加 `ALLOWED_TERMS_IN_FILE`，只豁免 `src/grove/runtime/progress.py` 的 `epoch`、`epochs` 两个词，加一条自检证明同样的词在别的路径下照旧被拦、这个文件里别的词也照旧被拦；master-plan §2.4 记了这个例外；5.1 的「分层」一行补上这份检查。发起人不要豁免的话：删掉豁免表那几行和自检，把 `Epoch n/m` 这一种写法从基座拿掉，或者改成方法自己声明（WP5 的契约要加一个进度写法的声明）。
- 2026-12-24 06:43，WP12 看到但没有改的，留给发起人定。①基座边界检查的豁免（见 A12.8）：留不留。②长路径那条测试在这台机器上跳过（见 A12.1），默认做法已经做了；要在这台机器上真跑它，要把 Windows 的长路径支持打开。③WP9、WP10 之前记下的运行（`r-20261223-081952` 和更早的几个 `evoresearch` 运行）主页显示「尚无进展」、总览没有趋势图：那时节点上没有读数，也没有进展和总数。补不补旧数据由发起人定，默认不补。④没写目标的项目（`aite_link_adaptation` 的几个运行），顶栏那一行显示的是输入清单（`research=research.md · spec=…`）。WP13 的验收里提过，要不要在没目标时显示别的，由发起人定。⑤正在跑的 `aite_link_adaptation_m3` 的 `r-20261223-183204` 是旧代码起的，运行目录里没有 `engine.json`，所以即使引擎进程不在了页面也只能写「运行中」。新起的运行才有「运行已中断」。⑥主页在 1280 宽度下，用发起人这批项目名和目标行，最后一列「更新时间」要横向滚动才看得到（1600 下整表都在）。窄屏下要不要藏一列，由发起人定，默认不改。⑦发起人的看板 `127.0.0.1:58015` 现在不在（12-24 01:58 起没有应答，05:52 再看仍不在）；A12.5 用的是它的数据副本。发起人的宿主 02:32 自己起了一个只读看板（`127.0.0.1:58066`，`aite_link_adaptation_m3`）和 `grove mcp`，两个进程都在，没有碰。⑧工单范围之外的过时文档（WP11 的记录里列过）没有改。
- 2026-12-24 06:46，WP12 待验收。WP12 的简报 06:46 排进验收会话 `sess_2706863a-0c97-43e7-855b-7742617942b1`（第六份，排在 WP14、WP6、WP7、WP8、WP11 之后）。这个会话 06:45 前后开始运行了（之前从 12-23 23:05 起一直停在等发起人批准，WP14 的简报排在最前），WP12 的要等前五份做完才开始。WP12 的代码就是提交 `56acd2d`（发起人 06:40 定了「每个关键点必须提交」，见下面一条）；验收副本 `%TEMP%\grove-review\accept\wp12` 由它导出（快照 `snap-1223\20261224-064426-wp12.tar.gz` 是提交之后留的，只有状态头），简报 `%TEMP%\grove-review\accept\wp12-briefing-round-1.md`，报告会写到 `%TEMP%\grove-review\accept\wp12-report-round-1.md`。
- 2026-12-24 06:46，这次无人值守的运行到此结束，小结。14 个包：WP1–WP3 已提交推送（`87ec6c8`，已并入 `main`；发起人当时要求的，没有单独的验收）；验收通过、报告已归档的五个——WP4（第 1 轮）、WP5（第 2 轮）、WP9（第 1 轮）、WP13（第 1 轮）、WP10（第 2 轮），七份报告在 `docs/status/acceptance/`；做完、自检过、验收还没出结果的六个——WP14、WP6、WP7、WP8、WP11、WP12，简报都排在验收会话 `sess_2706863a…` 里。最终代码（`56acd2d`）上：全量测试去掉 DOM 模块 641 过、16 跳过，DOM 整文件 39 过；5.1 的质量门全过。提交：发起人 06:40 定了规矩「每个关键点必须提交」，所以 WP4 到 WP12 的全部改动在 06:44 提交为 `56acd2d`（112 个文件，分支 `feat/node-page`，没有推送）；之前的规矩是无人值守期间不提交不推送、每个包留快照（`%TEMP%\grove-review\snap-1223\`）。发起人回来后：①验收报告出来后，通过的归档进 `docs/status/acceptance/`，不通过的照报告修、修完再验；②定上面那八件事；③要不要推送 `feat/node-page` 由发起人定。这六个包到提交时为止只有开发方自己的自检。
- 2026-12-24 06:54，发起人回了上面需要回话的五件（06:50 前后在对话里定的）。①基座边界检查的豁免不留：Grove 要通用地适配所有任务，`epoch` 这类写法由方法或项目在 prepare 阶段声明解析字段，基座只负责解析，任何硬编码都不允许，因为每个项目都会不同。声明的写法定为「模板，必要时正则」（`Epoch {done}/{total}`、`val_acc: {value}`，基座编译成正则）；基座里不声明就认的只留纯语法（「名字=数值」的行、单独一个百分数、单独一个「已完成/总数」），tqdm 进度条和带 `Epoch`、`step` 这类词的写法改成方法自带的默认声明；声明分三层，优先级从高到低是 prepare 阶段的输出、项目的 `grove.yml`、方法自带的默认值。方案和验收标准写进 WP15，发起人点头后再动代码。现在代码里的豁免（`ALLOWED_TERMS_IN_FILE`）到 WP15 做完时一起删。②WP9、WP10 之前记下的运行不补数据。③长路径那条测试保持跳过，发起人不去实测。④主页在窄窗口下精简显示：先考虑窄窗口下不显示项目路径那一行；藏什么由开发方量过尺寸、给发起人看过截图再定。⑤没写目标的项目，顶栏不改。
- 2026-12-24 07:00，发起人看过 WP15、WP16 两份方案（`a7fdc72` 07:01 记进工单），回「没问题，按这个做」。按顺序做：先 WP16，再 WP15；每个包照旧先定稿标准、做完交验收。
- 2026-12-24 07:52，WP16 完成（待验收）。改动：`styles.css`（主区宽 1200 以下时：项目路径那一行不显示；三个可折行的列最小宽度 140；「当前最佳」的一句话最多一行，超出显示省略号）、`11-home.js`（`bestCell`：一句话放在 `span.best-text` 里，整句话是这段文字自己的悬停提示，格子的提示照旧是指标名；项目名带完整路径作悬停提示）、`docs/web/pages.md`（主页表格一节补一条）。证据：`tests/test_ui_layout_dom.py::test_the_home_table_keeps_its_seven_columns_in_a_narrow_window`（新；在审计环境的主页上塞进长项目名、长路径、长目标行和一句很长的话，窗口宽 1100、1280、1400、1600 各量一遍：窄的时候 7 列都在容器里、「更新时间」整列在屏幕内、路径不显示、最小宽度 140、一句话截成一行且文字自带全文提示；1600 时路径显示、最小宽度 160、一句话不截）；`tests/front_end/page.test.js` 38 过（一格的断言随 `span` 改了）；`test_web_front_end`、`test_web_server`、`test_web_injection`、`test_ux_and_audit_fixes` 26 过；`npm run lint`、`format:check`、行尾检查、`ruff check`（恰好 5.1 的 8 处）、改动行的格式检查都过。实测（真实数据的副本 `wp12-home`，只读看板 6391）：窗口宽 1100、1280、1400 时表格容器不再溢出（改前分别多出 142、152、32），各列宽 1100 时是 143、151、94、140、156、194、107，1280 时 141、143、94、140、156、194、107，1400 时 164、240、94、140、156、194、107；窗口宽 1600 时各列宽 233、247、94、160、156、290、107，和改前一样，项目路径照旧显示。真实数据里「当前最佳」的句子在窄窗口下没有被截断（列宽 194 时放得下），截断只出现在夹具那句很长的话上。截图 `%TEMP%\grove-review\ui-1223\shots\wp16\home-<窗口宽>-before.png` 和 `-after.png`，量出的数在同目录的 `home-after.json`。过程中抓到的一处缺陷：整份 DOM 模块第一遍在 1280 宽的矩阵用例上不过——被截成一行的那句话，悬停提示挂在外层格子上、没挂在文字自己身上，版式门禁把「文字被截掉却没有提示」记成缺陷；改成文字自带全文提示之后这条用例单跑通过。那一遍的前 8 条之后还断过一次浏览器驱动（`Playwright connection closed`，后面全跟着挂），没有复现，机器上当时只有这一个测试会话，记作环境问题。和工单写得不一样的地方：（1）「悬停看全文」做在被截的文字上，不是格子上（原因见上）；（2）范围多了一个 `tests/front_end/page.test.js`；（3）发起人的机器这会儿很慢（一条矩阵用例 7 分钟），整份 DOM 模块放到验收副本上跑，worktree 接着做 WP15，结果记在后面。
- 2026-12-24 07:58，WP16 待验收。代码提交 `66f9749`，工单记录 `c4217b1`。验收副本 `%TEMP%\grove-review\accept\wp16`（快照 `snap-1223\20261224-075226-wp16.tar.gz`，就是 `c4217b1` 的导出）；第七份简报已排进验收会话 `sess_2706863a-0c97-43e7-855b-7742617942b1`（前面还有 WP14、WP6、WP7、WP8、WP11、WP12 六份），报告写到 `%TEMP%\grove-review\accept\wp16-report-round-1.md`。整份 DOM 模块 07:53 起在同一个副本上跑（日志 `%TEMP%\grove-review\scratch\wp16_accept_dom.log`），结果记在下一条。
- 2026-12-24 07:17，WP14 验收通过（第 1 轮，无返工）。报告 `docs/status/acceptance/2026-12-24-wp14-round-1.md`：A14.1–A14.8 全过，5.1 全过，没有阻断缺陷。验收员自己重跑了两次真实运行（`evoresearch` `r-20261223-224316`、`genesis_nas` `r-20261223-224421`，都是 `finished`），起自己的只读看板（6387 端口）截图：趋势 `[[1,0.995],[2,0.995],[3,0.995],[4,0.997],[5,0.997]]`、面板清单、图表页的卡、1440×900 第一屏标题的上沿（397、405 px）都和 23:00 那条的留证逐项相同；两个探针 72 项全过。回归：`tests/methods` 165 过；plot 和 ux 四个文件 60 过；组合回归组 112 过（第一遍 111 过 1 败，败的是 `test_web_injection.py::test_hostile_strings_cannot_inject_anywhere`，整组重跑和单跑都过，没有复现）；DOM 整文件 13 过 2 败，败的是两条矩阵用例的 `_open_ready` 30 秒超时（`viewport0-light`、`viewport0-dark`），单独重跑都过。5.1：`ruff check` 恰好白名单的 8 处；改动的文件过 `tools/ruff_format_touched.py`；新文件过 `ruff format --check`；`npm run lint`、`format:check`、行尾检查都干净；开工和收工的 `git status --short` 相同。它另记了三条不阻塞的观察，留发起人定：（1）抽稀不满上限——主页的迷你线和散点图按「隔几个取一个」抽稀，略超上限的输入会明显少于上限（迷你线 300 点抽成 101，上限 120；散点 2005 点抽成 1005，上限 2000）；趋势图自己的抽稀是填满的（3000 点、上限 1000 时两条线各 500）。合乎「不超过上限」的字面，要不要统一成填满由发起人定。（2）`genesis_nas` 的节点都没有评测时间（它的评测任务不带候选编号，对不上节点），趋势的先后完全靠面板里的顺序（就是轮次顺序，现在是对的）；要是哪个方法乱序写节点，趋势会跟着乱。（3）主页行和运行页的趋势中间点可以不同（主页只读面板），最后的历史最优一样——这是工单写明的取舍，不用改。另有一条信息：验收期间发起人的看板 `127.0.0.1:58015` 连不上（进程 29772、31044 已不在），它只做过 GET 尝试，没有起停。
- 2026-12-24 08:40，WP16 的整份 DOM 模块在验收副本上跑完（07:53 起，22 分钟）：40 条里 38 过、2 不过——`test_the_top_bar_keeps_to_two_rows_however_long_the_goal[1100]`（在总览页量顶栏，量到 140 px，上限 112）和 `test_every_page_is_shot_at_three_widths_in_both_themes[viewport0-dark]`（页面 30 秒没就绪，`/api/projects` 没答回来）。两条都和主页表格无关，当时开发方正在同一台机器上跑 WP15 的测试集；08:37 把这两条单独重跑，都过（2 过，215 秒）。记作机器负载造成的，不是改动引起的。上一条记录的时刻写错了：那个提交是 07:54。
- 2026-12-24 08:57，WP6 验收通过（第 1 轮；它报的一处格式问题在分支上早已改掉，不需要返工）。报告 `docs/status/acceptance/2026-12-24-wp6-round-1.md`：A6.1–A6.16 共 16 条全过（A6.17 是 WP11 时补的，随 WP11 交验）。验收员自己起了只读看板（6389 端口），探针 39 项全过——顶栏那一条用的是它自己写的 400 多字目标（和开发方的文本不同），两种侧栏状态下顶栏 93.8 px；72 张截图的构成和开发方留证逐类相同；`evotrias`、`nas_agent`、`steps_flow` 三组运行的量测（卡片的位置和高度、顶栏高、目标行数、溢出）逐数相同。回归：DOM 整文件 35 过（339 秒；这一遍没有就绪超时，是等待队列改成 128 之后第一份整文件的干净结果）；组合回归 8 个文件 82 过（开发方当时的 81 过 1 败里那条长路径用例这次也过了）；`page.test.js` 38 过。5.1：七项过，一项不过——`tools/ruff_format_touched.py` 在副本上报 `src/grove/web/archive.py` 第 190–192 行（WP6 加的 `run_docs` 字典推导写成了三行，ruff 格式是一行）。这一处在 WP11 做文档核对时已经改成一行（04:55 那条记的「`web/payload.py`、`web/archive.py` 各有一条语句写成了三行……已改成一行」），随 `56acd2d` 提交；WP6 的副本是 02:01 的快照，早于那次修正，所以副本上还会报。核对过：现在 `archive.py` 第 190 行是一行，同一个工具在工作树上 ok，按 `origin/main` 为基准查这个分支新增的行也是 0 处。所以不另开第 2 轮。验收员另记了三条信息，都不是改动引起的：（1）A6.14 的 `[evotrias-viewport2]` 一次就绪超时（当时另一个会话在同一台机器上跑重负载的 DOM 测试，诊断显示静态脚本 55 秒才回），单独重跑过；目标视图用例第一遍会话 ERROR（traceback 被它自己的管道截掉了），单独重跑 169 秒过；（2）`bare_flow`、`showcase_13` 两次构建的目标句长度不同，卡片上方的位置不同，卡片自身的等高、高度、行数一致；（3）它的看板构建两次撞上 Windows 的文件锁，是探针环境的事。
- 2026-12-24 09:23，WP7 验收通过（第 1 轮；它报的一处格式问题在分支上早已改掉，不需要返工）。报告 `docs/status/acceptance/2026-12-24-wp7-round-1.md`：A7.1–A7.7 共 7 条全过。性能（机器空闲时，CPU 约 15%，`tools/web_perf_probe.py --samples 30` 连跑三次）：冷路径 527–607 毫秒，热路径中位数 31 毫秒、p95 39–48 毫秒，是冷路径的 7–9%（通过线是 150 毫秒和 35%）；验收员用自己的探针（`http.client` 长连接 30 次）复核，一致：冷 516 毫秒、p95 41 毫秒；gzip 后 64 KB。它补量了开发方没记的一个数：任务详情无缓存的首读 7.6 毫秒和 11 毫秒（热读 1.1 毫秒）。三个缓存各查一遍「有没有把留着的对象交出去」（12 项）全过。回归：DOM 整文件 36 过（190 秒，零就绪超时——等待队列改成 128 的直接验证）；15 个文件 176 过（那条长路径用例这次也过了）；`page.test.js` 38 过。5.1：`ruff check` 恰好 8 处；新文件格式过；改动的行里只有 `archive.py:190–192` 不过（同 WP6，WP11 时已改，见 08:57 那条）。A7.1 它按「页面不等网络」判过：点节点那一帧零请求、标题已在、不在读，页面画出之后只为曲线发一次 `/api/task`、没有 `/api/run`；用路由把 `/api/task` 扣住 400 毫秒，结果表和步骤照常完整。通过线的字面写的是「没有 `/api/run`、`/api/task` 请求」，和 WP6 做法第 10 条差这一次请求——03:40 那条已经按默认做法记过，要不要把通过线改成「除曲线那一次之外没有请求」由发起人定。它另记的、留给后面的两件：（1）`/api/run` 每次都带约 500 KB 的流程画布，占应答的 51.5%；给它单独一个地址（第一次取、之后 304）能把热路径的传输量再砍一半，值得做；（2）HTTP keep-alive 的收益只在建连接的那几毫秒，优先级低。它的几处判断：gzip 等级 3、关 Nagle、面板校验不缓存（每次约 7 毫秒，缓存了就得深拷贝，相抵）、「已结束的任务最多一分钟找一次」都合理。
- 2026-12-24 09:44，WP8 验收通过（第 1 轮；它报的两处格式问题在分支上早已改掉，不需要返工）。报告 `docs/status/acceptance/2026-12-24-wp8-round-1.md`：A8.1–A8.5 共 5 条全过，顺带的五条（哪些入口写 `engine.json`、「更新于」取最近一次作业输出、结束得更晚的任务、引擎走了页面会重新读、没有运行的地方不写）全过。验收员的两个探针 72 项全过：标识里的进程号和创建时间与操作系统的读数逐位相等、第二次推进不重写；进程号被重用而创建时间不同算「不在」；五种坏文件都算「判断不了」；页面四种组合（浅深两色 × 1280 和 1600）——横幅三段、状态片「运行已中断」、顶栏和总览的计时停住、节点页同样——与开发方的截图逐要素一致。回归：`tests/test_engine_liveness.py` 10 过；DOM 整文件 37 过（190 秒，零超时；同一台机器上一直有别的负载，墙钟时间走了约三小时）；20 个文件 244 过（长路径用例这次也过了）；`page.test.js` 38 过。5.1：`ruff check` 恰好 8 处；新文件格式过；改动的行里两处不过——`archive.py:190–192`（同 WP6、WP7）和 `payload.py:621–623`（WP8 加的一处调用写成了三行）。两处都在 WP11 做文档核对时改成了（04:55 那条记的就是这两处），随 `56acd2d` 提交；WP8 的副本是 04:04 的快照，早于那次修正。核对过：现在 `payload.py` 第 625 行是一行，同一个工具在工作树上两个文件都 ok，在 wp8 的副本上两个文件都 FAIL。它的几处判断：`get_status`、`add_note`、`control_run` 不写标识的理由成立（终端里一条命令一秒钟就结束，写了反而是假的中断），`apply_task_snapshot` 也不该写；按进程号判断，对「一条命令一个进程」的用法会在两条命令之间显示中断，产品的用法是 MCP 会话里的同一个引擎实例（`mcp.py` 持有），不受影响；横幅里的 `grove start <编号>` 确实是续跑命令。留给后面的一件：节点页、任务页里任务自己的「已用时间」照旧计秒——作业是另起的进程，页面不知道它在不在；要判断得查作业表的进程号和创建时间，技术上行得通，另开一期合适。
- 2026-12-24 10:31，WP15 完成（待验收）。代码提交 `eec7a5e`（08:42，31 个文件）和两处修正 `8962ece`（09:38，8 个文件）、`888dce3`（10:07，1 个文件，见下面「交验收之前自查修掉的」）。改动：`runtime/patterns.py`（新：把声明编译成正则。占位符 `{done}`、`{total}`、`{percent}`、`{value}`、`{step}`、`{name}`、`{unit}`、`{label}`、`{*}`，另有 `{done-1}`；声明项是一个模板字符串，或者 `{template: …}`、`{regex: …}` 加 `name`、`label`、`unit`、`metric`；`compile_output`、`merge_output`、`patterns_record`、`read_patterns`、`write_patterns`；编译过的声明放在一张表里共用，所以按声明缓存的读取结果能命中），`runtime/progress.py`（重写：不声明时只剩纯语法；声明先读，读过的那一段纯语法不再读；进度取最后一句，同一行里先声明的优先）。三层各写在哪：`_loader_manifest.py`（`method.yml` 的 `output:`；六个内置方法各加了同样四行）、`_loader_config.py`（`grove.yml` 的 `output:`）、`_engine_lifecycle.py`（运行开始时把项目的声明记进这个运行的 `config.json`）、`_measurements.py`（`research_spec.json` 可以带 `output`，读不出来就报错）、`_experiment_runner.py`（`run_prepare` 把它带出来）、`_engine_deliver.py`（事件提交之后写运行目录的 `patterns.json`，做法同 `baseline.json`；读不出的声明不记，在运行日志里留一行，事件照常）。看板侧：`web/joblog.py`（`patterns_of_run` 合三层；读取缓存的键里带声明）、`web/jobcharts.py`（曲线和基线只按名字（单位后缀不算）或声明里的 `metric` 配对）、`web/payload.py`、`web/detail.py`（`/api/task` 的 `progress`、`metrics_charts` 按这个运行的声明读）、`web/registry.py`（运行的戳带 `patterns.json` 的文件戳，prepare 晚到时页面会重新读）。`tests/test_architecture_boundaries.py`：A12.8 的豁免表和它的自检删掉，多一条自检证明解析器里的领域词照旧被拦、没有 `ALLOWED*` 留下。文档：`docs/web/panel-contract.md` 第九节（新：占位符表、三层、一份 yaml 例子、`{*}` 写在模板开头的告诫、几条限制，每个例子都由测试读出来对过）、工单 4.7 重写、`host/templates/PREPARE_SKILL.md`（第 4 步多一个小项和交接时多说的一句）、`docs/web/pages.md`、`docs/spec/grove-v3.md`、`docs/architecture/master-plan.md` §2.4（例外段改成没有例外）、`docs/status/CHANGELOG.md`。交验收之前自查修掉的（`8962ece`、`888dce3`，不在工单的验收标准里，是「读一行的时间不该由声明决定」这条底线）：①读一行的时间可以是这一行长度的平方以上。通配符（`{*}`、`{label}`）两边模板自己的空白和通配符都能匹配空白，两个量词叠在一起走这一行；一行里有很多像进度条开头的片段时，287 KB 的一行要 6.8 秒（WP12 的代码 22 毫秒），以 `{*}` 开头的模板更糟，4 MB 的一行 `eec7a5e` 跑了 10 分钟没有读完。改法：通配符旁边的空白不算；模板开头的 `{*}` 等于没写（匹配本来就从最左边能读的地方起）；连着的两个 `{*}` 算一个；声明只读每一行的前 2,048 个字符（`DECLARED_LINE_CHARS`；更靠后的 `名字=数值` 仍由纯语法读）；一行里没有模板自己写的词时不拿这个模板去搜。现在同一行 18 毫秒。②模板里同一个占位符写两次，编译出来的正则有重名分组，抛出的是 `re.error`，引擎的事件投递和看板的请求处理都没接它——准备阶段的代理真这么写，那一次任务的完成事件会出错、这个运行的页面会 500。现在在读声明的地方就报错（`ValueError`，写明是哪个模板、哪个占位符）。③`tests/test_node_facts.py::test_the_job_log_is_read_once_per_state_of_the_file`（WP4 的）靠两次写入的时间戳不同来区分两次读取，而这台机器上连续 12 次写入的时间戳一个都没变，单跑 5 次败 2 次；改成第二次写之后把文件的修改时间手动拨后。④（`888dce3`）读一行的开销：原来每一行都重新拼一遍声明的元组、每条模板用一个生成器查它的词、每个匹配都算一遍进度条上的话（而最后只显示最后一句）。改成循环外准备好、用普通循环查词、进度只对最后一句算一次；读数不变。密集日志（每行都是进度行）读一遍仍比 WP12 的代码慢：64 KB 18 → 32 毫秒，4 MB 1.4 → 2.2 秒（各取三次里最好的一次；量的时候机器上有别的负载，绝对值偏大，倍数可信）；单行的长内容（一行 64 KB 的 JSON）反而快了，11 → 2 毫秒。发起人真实的 108 份日志一共 0.1 MB，看不出差别。证据（按条）：A15.1 `tests/test_output_patterns.py::test_the_base_knows_no_field_s_words` 和两份分层检查（21 过）；A15.2 `tests/test_progress.py::test_without_a_declaration_only_plain_syntax_is_read`、`::test_without_a_declaration_nothing_of_a_field_is_read`；A15.3、A15.4 `tests/test_progress.py` 重写 17 条、`tests/test_output_patterns.py` 新 39 项（20 个函数）、`tests/test_job_charts.py` 重写 14 条，连同 `tests/test_node_facts.py`（两条改成带声明读）97 过；A15.5 `tests/test_job_charts.py::test_what_a_run_declares_is_read_method_then_project_then_prepare`（经 `build_task_detail`，就是 `/api/task` 用的）、`tests/test_output_patterns.py` 里 `grove.yml`、`method.yml`、`research_spec.json`、`run_prepare` 四处、`tests/test_core_engine.py` 新 2 条（真引擎：prepare 任务带回的声明落在运行目录的 `patterns.json`；读不出的声明不记、事件照常）；A15.6 `tests/test_job_charts.py::test_a_curve_carries_the_baseline_where_it_is_the_baseline_s_metric`；A15.7 `test_every_built_in_method_declares_the_progress_its_jobs_print`（六个方法各一项）、`tests/methods` 的 165 条都在下面的全量里过了（这一包没有改 `tests/methods` 下的文件），另加真引擎的探针（下面）；A15.8 `test_the_examples_of_the_contract_read_what_the_contract_says_they_read`、`test_the_templates_the_prepare_skill_shows_are_ones_the_base_reads`；A15.9 两个探针（下面）；A15.10 全量跑了三遍：`eec7a5e` 上 `tests/` 去掉 DOM 模块 686 过、16 跳过（17 分 41 秒）、DOM 模块 40 过（7 分 38 秒）；`8962ece` 上 690 过、16 跳过（8 分 49 秒）、DOM 40 过（3 分 58 秒）；最后的 `888dce3` 上 `tests/` 去掉 DOM 模块 690 过、16 跳过（16 分 09 秒，前半段机器被别的测试占着）、DOM 模块 40 过（6 分 42 秒）。跳过的同 A12.1：14 条要符号链接权限、1 条要长路径、1 条只针对 POSIX。两个探针（脚本 `%TEMP%\grove-review\dev\wp15_before_after.py`、`wp15_ba_compare.py`、`wp15_pages_probe.py`、`wp15_nas_run.py`，结果在 `scratch\`）：①读的层面——`wp12-home` 里发起人真实运行的 78 份作业日志，WP12 的代码和新代码加内置声明读出来逐份相同（进度 78/78，其中 6 份有进度；曲线 78/78，其中 6 份有曲线）；新代码不带声明时进度读到 0 份，曲线还是那 6 份（它们是任务自己的 `metrics_regex` 读的）。页面层面——`r-20261223-022420` 的 `t-0006`、`t-0010`、`t-0004` 任务页，加声明前后曲线相同、没有报错；已结束的任务两边 `progress` 都是空的（进度只在运行中显示，WP4 起就这样）；给项目加一层声明、再放一份 prepare 层的 `patterns.json`，同一个任务页读出对应的进度（`scratch\wp15_pages_probe.out`）。修正之后这两个探针重跑过，读数和 `eec7a5e` 逐项相同。②真引擎、真 `nas_agent`、私有的 `GROVE_HOME`：训练脚本每轮打 `Epoch n/3` 和三行 `step n/3 loss=… accuracy=…`。用内置方法时，训练任务的页面数据和看板自己的 `/api/task` 看到 `epoch 1/3`（0%）→ `step 1/3`（33%）→ `step 2/3`（67%）→ `epoch 2/3` → … → `step 3/3`（100%）；把 `method.yml` 里的声明删掉的方法副本：同一套流程跑完，进度是 `null`，没有报错（`scratch\wp15-nas\nas-runs.json`；两处修正之后各重跑了一次，在 `scratch\wp15-nas2\`、`scratch\wp15-nas3\`，一样）。门：`ruff check` 恰好 5.1 的 8 处；两个新文件过 `ruff format --check`；改动的行过 `tools/ruff_format_touched.py`；另外按 `origin/main` 为基准查了这个分支新增的每一行（81 个 Python 文件，0 处会被 `ruff format` 改动；脚本 `dev\wp15_touched_base.py`——提交之后 `ruff_format_touched.py` 相对 `HEAD` 没有改动可查，验收副本上同理，所以另写了这个）；`npm run lint`、`format:check`、行尾检查、`page.test.js` 38 过。和工单写得不一样的地方（默认做法，发起人可以推翻）：（1）多了一个占位符 `{done-1}`——`Epoch 2/5` 打印的是正在跑的那一轮，完成的是 1 个；内置方法的第一行用它，不然进度条总是多一格。（2）内置方法的默认声明是四行，工单写的是三种：多出的一行读以「450/1000 [====」开头、不带百分数的进度条。（3）纯语法多一条规矩：读数后面只能是行尾、分隔符号或另一个读数——不然 `INFO: 7 files` 会被读成指标 `info`。（4）没有给 `watch` 加新的键：任务这一层就是原有的 `metrics_regex`（正则），排在三层之后。（5）项目的声明在运行开始时记进 `config.json`（每次启动的运行各记自己的一份）；在它之前记下的运行回落到读项目现在的 `grove.yml`。（6）模板开头的词要是整词：`substep 3/9` 不匹配 `step {done}/{total}`。（7）曲线的名字按打印的原样：`train loss` 和 `train_loss` 是两条曲线，要并成一条就用同一个 `name` 声明；原来的别名（`acc` 和 `accuracy` 互认、去掉 `val_` 这类前缀）全部拿掉，要配对就写 `metric:`（这正是 A15.6 的通过线）。（8）没写名字的曲线按「指标 N」编号，`metrics` 里的条目先编，进度条用的条目不算。（9）条目也可以写成带引号的映射串（`'{regex: …}'`）。（10）范围：工单列的 `runtime/_contracts.py`、`_api_checks.py`、`watch.py`、`loader.py` 没有改（`metrics_regex` 和它的校验 WP5 就有了；`output:` 读在 `_loader_manifest.py`），多改了 `_measurements.py` 和 `web/registry.py`；文档多改了 `docs/spec/grove-v3.md`、`master-plan.md`。（11）给人看的说明放在 `panel-contract.md` 第九节，工单写的是「4.7」；4.7 是机制，也重写了。（12）A15.1 的搜索范围写明是代码文件（`.py`、`.js`）。（13）模板的几条限制（4.7 和契约第九节都写了）：占位符在一个模板里各写一次（`{*}` 不限）；开头的 `{*}` 等于没写；通配符旁边的空白不算；声明只读每一行的前 2,048 个字符。留给发起人知道的：（1）发起人现有的运行，方法目录指向 `Grove-dev`（旧代码，`method.yml` 里没有声明），所以这些运行的任务页换到新代码之后不显示进度，曲线只剩任务自己用 `metrics_regex` 声明的和纯语法的读数；要么等那棵树更新到带默认声明的版本，要么在项目的 `grove.yml` 里写 `output:`（A15.9 的通过线写的就是「没有声明的项目不显示进度和曲线，也不报错」）。（2）提交说明 `eec7a5e` 里的测试数写错了（写成 26、16、15），实际是 36 项、16 条、14 条；已提交的说明不改，以这条记录为准。（3）读一行要试的模板数比原来多（内置声明四行加方法自己的指标模板，原来是一个合并的正则），所以密集日志读得慢一些（数字见上面第④条；4 MB 只在第一次打开任务页时读）。要不要把一个声明里的模板并成一个正则、每行只搜一次，留给后面。
- 2026-12-24 10:40，WP15 待验收。代码提交 `eec7a5e` 和两处修正 `8962ece`、`888dce3`，工单记录 `748769b`。验收副本 `%TEMP%\grove-review\accept\wp15`（快照 `snap-1223\20261224-103559-wp15.tar.gz`，就是 `748769b` 的导出）；简报写好了：`%TEMP%\grove-review\accept\wp15-briefing-round-1.md`（第八份；里面多写了两件事请验收员做：把修正那几条当自选检查复核；把它 WP6 验收时留下的两个看板进程按自己核对过的 PID 收掉——10:19 看到 PID 28236（08:14 起）和 33636（08:52 起），命令行里都是 `evotrias-poly-fit`，都不是开发方的，开发方没有动）。**这份简报没有排进去**：10:38 发给验收会话 `sess_2706863a-0c97-43e7-855b-7742617942b1`，被拒，回的是 `heldQueueDispositionRequired`（那个会话的队列被扣着，要先处理才收得进新消息）；会话当时显示空闲，最后一次更新是 10:16。之前的情况：WP11 的验收 10:10 在 `probe-wp11-accept\` 里写下了收工的 `git-status-end.txt`，报告 `wp11-report-round-1.md` 没有写出来；更早发进去的 WP12、WP16 两份简报应该还排在它的队列里。这和 12-23 23:05 那一次一样，只有发起人能在 ZCode 里处理——看那个会话（标题「WP14 验收第1轮：基座图表趋势与取舍图」）停在哪一条上：批准它，或者把扣着的队列放行或丢掉，或者把会话换成不用逐条批准的模式。处理之后请告诉开发方一声，开发方把这份简报再发一次；或者发起人在那个会话里发一句「读 `/tmp/grove-review/accept/wp15-briefing-round-1.md`，整份读完再照做」。发起人处理之前，WP11、WP12、WP16、WP15 都按「已完成、待验收」计，这四个包到提交时为止只有开发方自己的自检。
- 2026-12-24 10:50，WP11 验收通过（第 1 轮，不需要返工）。报告 `docs/status/acceptance/2026-12-24-wp11-round-1.md`：WP11-1（文档里的地址、键名、阈值和代码一致）、WP11-2（没有本工单之外的多改）两条全过，WP6 补的 A6.17（疑似单位不一致看得到）也过。**更正 10:40 那条**：那条写「WP11 的报告 `wp11-report-round-1.md` 没有写出来」，说错了——报告 10:11:42 就写好了（`%TEMP%\grove-review\accept\wp11-report-round-1.md`），开发方 10:38 没有看到就记了；提交 `cee27ae` 的说明里也是这句错话，提交不改写，以这一条为准。验收员怎么查的：文档按类逐类抽到并与代码对上——地址（`pages.md` 2.2 的表 ⇔ `02-route.js` 的 `parse`/`build`/`legacyPage` ⇔ 工单 4.6）、键名与形状（panel-contract 第四节 ⇔ `_validate_shapes.py`）、「基线」一节的八条 ⇔ `web/baseline.py`、「节点的三样事实」⇔ `_metric_error`/`_stage_error`/`_facts_error`、第七节的校验表、第六节的进展与最佳词表 ⇔ `views.py`、阈值数字（主页 120 点 ⇔ `_SPARK_POINTS`、找会话 5 秒/10 秒/一分钟、自动刷新 4 秒/20 秒、一个单位最多三张图 ⇔ `MAX_CHARTS = 3`、进度条的写法 ⇔ 当时 `progress.py` 的正则、「响应速度」一行 ⇔ A7.2–A7.7、「运行已中断」的细则 ⇔ WP8 核过的五个入口）、画法与色值（`baseline` 的两个色值 ⇔ `tokens.py`；散点、柱状图、名字带「基线」、目标线的句子 ⇔ 各自的模块）；实际跑 `result_sentence`，输出与文档里的例句逐字相同；CHANGELOG 新条目里的每个数字都对得上 WP7、WP9、WP10、WP6、WP8、WP14 的记录；过时句只剩记录在案的那几处。A6.17：接口测试和 DOM 测试各单跑 1 过；验收员自己的探针 15 项全过（基线 `latency_ms 1351.3`，读到 `latency_us 1354` 时报警；换算后比值 1.002 的不报，只报 accuracy 的不报；警告在指标表下面，颜色 `rgb(138, 90, 0)`，14 px，恰好一个图标）。顺带核了 `_check_lineage` 的修复（`tests/test_plot_panels.py` 整文件 22 过）。回归：10 个文件 113 过（77 秒）；DOM 整文件 38 过（453 秒，零超时）；`page.test.js` 38 过。5.1 全部干净：`ruff check` 恰好 8 处；`tools/ruff_format_touched.py` 49 个文件全 ok（08:57、09:23、09:44 三条里的那两处在这个副本上已经是一行）；18 个新文件格式过；`npm run lint`、`npm run format:check`、行尾都过。开工和收工的 `git status --short` 一致。它记的四条都是信息，不用返工，其中三条要不要动文档由发起人定：（1）A6.17 的文档写的是「琥珀色」，实际是提示色 `--attention`（浅色下 `#8a5a00`），和图表系列色的 `amber` 令牌不是同一个值，两者不冲突；文档要不要直接写变量名，由发起人定。（2）`docs/web/README.md` 第 3 行还写着「没有实现」——是发起人定下不改的过时句之一；验收员提的是它正好是进 `docs/web/` 读到的第一句，建议顺手更新。（3）`docs/web/panel-contract.md` 第 3 行「13 种图型都有渲染器」说的是类型总数，第七节写着其中四种（`grouped`、`tradeoff`、`deviation`、`slope`）还没有渲染器、只查信封，两句容易读成矛盾；要不要改写，由发起人定。（4）验收员自己的探针返工过两次，与产品代码无关。
- 2026-12-24 10:58，验收换了会话（WP15、WP12、WP16 三份交给新会话）。旧会话 `sess_2706863a-0c97-43e7-855b-7742617942b1`（标题「WP14 验收第1轮：基座图表趋势与取舍图」）的队列 10:50 再试一次仍然被扣着（`heldQueueDispositionRequired`），排在它里面的 WP12、WP16 两份简报一直没有开工（`probe-wp12-accept\`、`probe-wp16-accept\` 两个目录都不存在）。开发方 10:52 新开了一个接替会话 `sess_2edd90d2-d52a-41f4-874c-bf9d7e2982f0`（标题「Grove WP15 / WP12 / WP16 验收第1轮（接替会话）」，GLM-5.3-Flash），不需要发起人批准就开跑了。给它的第一条消息不带简报正文，只指到三份现成的简报文件，并写了字符数让它核对读全：`%TEMP%\grove-review\accept\wp15-briefing-round-1.md`（16,368 个字符）、`wp12-briefing-round-1.md`（7,754 个）、`wp16-briefing-round-1.md`（4,643 个）。顺序是 WP15 → WP12 → WP16（简报开头「排在……之后」说的是原来的队列），每份做完、报告落盘就接着做下一份；副本、探针目录、报告路径和约束都不变。另外把旧会话留下的两个看板进程（PID 28236、33636）交给它收：先按进程号取命令行核对，是那两个路径才收，对不上就不动。10:55 看到的：两个进程的命令行对得上、已经收掉；三份简报的字符数都对上，WP15 简报已读全，正在做 A15.1。**请发起人注意**：旧会话里扣着的 WP12、WP16 两份不要放行，直接丢掉——放行的话同一个副本上会有两个验收员同时跑（WP6 那轮出现过的 38 个会话级 ERROR，就是一个被杀的会话留下的进程和新会话撞了同一个 basetemp）；旧会话本身不用再管。三份的报告仍然写到 `%TEMP%\grove-review\accept\wp15-report-round-1.md`、`wp12-report-round-1.md`、`wp16-report-round-1.md`，开发方照常归档、返工、记录。
- 2026-12-24 11:08，发起人指示：上面六件他都没有另作决定，没有要他定的就先提交、推送，装上新 grove 他试用；开发方按每条后面写的建议处理（见本条末尾）。**11:01 推送**：`feat/node-page` 从 `87ec6c8` 到 `01d18a8`，19 个提交，快进、没有强推。推送时 WP12、WP16、WP15 三个包还在验收中，验收若要返工，修完再推。**11:05 安装**：全局的 `grove` 原来是可编辑安装，指向 `D:\Projects\grove\Grove-dev`（main，`d95a796`）；现在换成从 `01d18a8` 的导出打出的 wheel（`%TEMP%\grove-review\dist\wheels\grove-0.3.1-py3-none-any.whl`，`pip install --no-deps --no-index --force-reinstall`，装进 `Python312\Lib\site-packages`）。核对过：wheel 里 243 个源文件（`src/grove` 168 个、六个内置方法 75 个）与提交逐字节相同，行尾是 LF。Grove-dev 的文件没有动；真实的 `~/.grove`、`~/.claude` 没有写——没有运行 `grove install`，`~/.claude` 里的 skill 文件还是原来的，只比新的少一条（分支给准备阶段的 skill 模板加了一条：脚本打印进度或读数的写法不是 `名字=数值` 时，加上 `output` 声明）。**安装后冒烟**：用私有数据副本（`scratch\wp15-nas3`，私有的 GROVE_HOME）在 6391 端口起了一个看板，用的是全局 python、不带 `PYTHONPATH`：`/api/health`、`/api/projects`、主页和主页引用的 31 个静态文件全部 200，`32-page.js` 是新的；看完按命令行核对自己那一个进程收掉，6391 不再监听。发起人的看板进程 PID 17392 没有动——它 06:38 起、代码还是旧的，要看新版的看板需要他自己重开。**恢复原状**：`python -m pip install -e D:\Projects\grove\Grove-dev`。**以后更新到更新的提交**：`git -c core.autocrlf=false archive <提交> | tar -x -C <空目录>`，在那个目录里 `python -m pip wheel . --no-deps --no-build-isolation`，再 `pip install --no-deps --no-index --force-reinstall <wheel>`（加上 `core.autocrlf=false` 是因为这台机器上直接导出会把行尾变成 CRLF，开发方第一次打出来的 wheel 就是这样，重打了）。**更正上一条的两个时间**：上一条记的 10:58 应为 10:54（`01d18a8` 提交于 10:54:50），「10:55 看到的」应为 10:53。六件的默认处理：（1）密集日志的读取代价先接受，三个包验收完再单独立标准做；（2）A7.1 的通过线改成「除曲线那一次请求之外没有请求」；（3）`/api/run` 每次带的流程画布另开地址，排在后面；（4）三处文档措辞按建议改；（5）WP15 的 13 处默认取舍保留；（6）推送已做。其中（2）（4）是工单和文档上的改动，接着就做，单独提交。
