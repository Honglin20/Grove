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

## 三、执行方式

| 项 | 做法 |
|---|---|
| 工作区 | `D:\Projects\grove\Grove-dev2`，分支 `feat/node-page`，自 `main`（`9e9f411`）。不改 `Grove-dev`：发起人当天的运行直接从那棵树加载代码，每个作业包装进程都是新进程 |
| 提交 | 不提交、不推送，等发起人发话；每个工作包完成并通过自检后，在 `%TEMP%\grove-review\snap-1223\` 留一份工作树的压缩快照 |
| 顺序 | WP1 → WP2 → WP3 → WP4 → WP9 → WP5 → WP6 → WP7 → WP8 → WP10 → WP11 → WP12。后一个包只用前面已经落地并自检过的接口 |
| 每个包的流程 | 读要改的代码 → 实现 → 补测试 → 质量门（第 5.1 节）→ 在第八节记一行 → 交给验收 |
| 依赖别人的包 | 只依赖第 4 节的契约，不依赖对方的实现细节 |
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
- 节点的 `summary` 在有 `metrics` 时是基座拼的一句结果（`accuracy 98.99%（基线 99.14%）未达标 · latency 1.354 ms（目标 0.675）未达标`），在跑而没有结果时是当前在做什么。方法显式给的 `summary` 优先。

### 4.4 任务标题

- `Task.title`（可选，一句话）。页面、`grove_status`、`grove_next` 的派发项、工单首行用同一个显示标题：代理写的 `plan.md` 首行 → `title` → `name`。角色名和编号退为小标签，仍可复制。
- `tasks` 表加一列 `title`；旧库按 `store.py` 现有的写法补列。

### 4.5 接口

- `/api/run` 新增：`baseline`、`goal_short`（目标的首句）、`docs`（`[{id, label, name, lang, size}]`，`id` 取 `goal`、`research`、`spec`、`evaluator`、`config`）、`engine`（`{alive, pid, since}`，判断不了时 `alive` 为 `null`）、`nodes`（每个节点的 `id, label, name, summary, state, stage, metrics, activity, task_ids, best, outcome, badges, clickable`）。
- `/api/run` 的每个任务新增：`title`、`plan`、`display_title`；在跑的脚本任务带 `progress`（`{done, total, percent, label}` 或 `null`）；完成的脚本任务带 `result`（`[{label, value, unit}]`）。
- `/api/task` 新增：`title`、`plan`、`display_title`、`result`、`progress`、`metrics_chart`（`{svg_html, legend_html, size}` 或 `null`）、`activity`（`{text, at}` 或 `null`）。
- 新接口 `/api/run-doc`：`run_id`、`project`、`doc`，回 `{id, label, name, lang, content, size, truncated}`，单个文件最多 256 KB。

### 4.6 地址

| 页面 | 地址 |
|---|---|
| 节点页 | `#/run/<编号>/node/<节点>?project=…` |
| 任务页 | `#/run/<编号>/task/<任务>?project=…[&node=<节点>]` |
| 目标与运行输入 | `#/run/<编号>/goal?project=…[&doc=research]` |
| 工单、会话、日志、差异 | 在上面三种地址或页签地址后加 `&view=order\|transcript\|log\|diff`，其余参数不变 |
| 旧地址 | `…/<页签>?task=…&node=…` 仍能打开：读到后换成任务页的地址，不留旧形式 |

### 4.7 进度与指标（第一期）

- 解析器 `grove/runtime/progress.py`：`parse_progress(text, metrics_regex=())` 回 `{"progress": {...} 或 None, "series": {名字: {"unit", "points": [[x, y], …]}}}`。`x` 优先用声明里的 `step`，没有就是该指标第几次出现。
- 内置的进度模式：tqdm 的 `37%|███▏| 1850/5000 [00:12<00:20, 150it/s]`、`Epoch 2/5`、`epoch 1/2`、`step 450/1000`、单独一行的 `42%`。回车符也当行尾，所以同一行里反复刷新的进度条只留最后一个。
- 内置的指标名（不分大小写，前面可带 `train`、`val`、`test`、`eval`、`dev` 等前缀）：`loss`、`acc`、`accuracy`、`top1`、`top5`、`precision`、`recall`、`f1`、`miou`、`iou`、`dice`、`psnr`、`ssim`、`mae`、`mse`、`rmse`、`bleu`、`rouge`、`wer`、`cer`、`reward`、`lr`、`grad_norm`、`perplexity`、`auc`、`latency`、`throughput`、`fps`。写法是 `名字=数值` 或 `名字: 数值`，数值后可跟 `%`、`ms`、`us`、`s`。带千位分隔逗号的数不算（`params=541,610` 这类计数不是曲线）。
- 声明的模式排在内置模式之前；同一个指标名声明了就以声明为准。
- 曲线用基座现成的 `progress` 图型画（Python 出 SVG），一个单位一张图，最多三张；有基线的指标自动带基线参考线。

### 4.8 `nas_agent` 的输入（新增）

| 输入 | 类型 | 默认 | 含义 |
|---|---|---|---|
| `calibrate_baseline` | boolean | `true` | 显式命令模式下，先在未改动的代码上跑一次 `probe_cmd`，结果作为基线 |
| `primary_must_hold` | boolean | `true` | 候选的主指标不能劣于基线 |
| `secondary_target_ratio` | number | `1.0` | 次指标要达到基线的多少：方向为 `min` 时目标是不高于「基线 × 比例」，为 `max` 时是不低于 |
| `probe_metrics_regex` | array | `[]` | 评估脚本输出的声明式模式 |
| `train_metrics_regex` | array | `[]` | 训练脚本输出的声明式模式 |

发起人这次的目标（时延减半、准确率不降）对应 `secondary_target_ratio: 0.5`。

## 五、质量门与验收方式

### 5.1 质量门（每个包自检时都要过）

| 项 | 规则 |
|---|---|
| 静态检查 | `ruff check` 在 `src`、`tests`、`tools` 上无报错；`npm run lint`、`npm run format:check` 无报错。`ruff format`：仓库里有文件在 `main` 上就不是 `ruff format` 的样子（本工单改到的有 10 个，见第八节），整文件重排会把改动淹掉，所以查的是本次新增或改动的行：仓库根目录下 `python tools/ruff_format_touched.py <改动的 .py 文件…>` 全部 `ok`；新建的文件另过 `ruff format --check` |
| 规模 | 新写的函数不超过 60 行、圈复杂度不超过 15、分支不超过 15、语句不超过 60；新文件不超过 500 行。已有的超限函数不改大 |
| 分层 | `tests/test_architecture_layers.py` 全过：`runtime` 不引上层，`host`、`plot` 只引 `runtime`，私有模块只在包内引 |
| 测试 | 包内新测试全过；`tests/test_web_front_end.py` 全过 |
| 两层不混 | 方法只推数据，画图的代码只在 `grove.plot` 和 `grove.web` |

### 5.2 验收

- 开发方自检后，交验收代理。验收代理用便宜的模型（`GLM-5.3-Flash`），只读产品代码和测试，不改。
- 验收代理按第 6 节每一条的「怎么查」执行，产出报告 `docs/status/acceptance/2026-12-23-round-<n>.md`：一张表，列是条目、结果（通过、不通过、未执行）、证据（命令输出的摘录、截图路径）。不通过的条目附复现步骤。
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

**范围**：`grove/plot/_validate_shapes.py`、`web/views.py`、`web/canvas.py`、`web/payload.py`、`web/detail.py`、`web/server.py`（`/api/run-doc`）、`web/files.py`。

**做法**：
1. 校验 `metrics`、`stage`、`activity` 的形状，不认识的键照旧放过。
2. 读面板时逐个节点补全：占位名（`pending_…`、和编号相同的名字）不算名字；没有产出的代理任务在没有别的任务写了目的时也拿来起名；方法没给 `metrics` 而它的脚本任务有输出 JSON 时，从里面取数值项；`summary` 按 4.3 拼；`activity` 取在跑任务的标题、进度和最后一行输出。
3. `/api/task` 给脚本任务带 `result`（输出 JSON 的数值项）。
4. `/api/run-doc` 按配置快照里的 `research`、`spec`、`evaluator` 和项目里的 `grove.yml` 取文件，只取存在的，限 256 KB。

**验收标准**：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A4.1 | 占位名不再挡住代理写的目的 | 测试：节点名是 `pending_a0002`，它的代理任务写了 `plan.md`、没有产出 | 节点名是 `plan.md` 的首行 |
| A4.2 | 有名字的节点仍能被代理的目的改名 | 测试：节点名是方法给的代号，第一个有产出的任务写了目的 | 名字是那句目的 |
| A4.3 | 节点带上了指标 | 测试：节点 `ref` 指向一个完成的脚本任务，输出 JSON 有三个数值 | `metrics` 有三项，标签、值、单位对 |
| A4.4 | `summary` 是结果 | 同上 | `summary` 是拼出来的结果句 |
| A4.5 | 在跑的节点有当前活动 | 测试：节点的脚本任务在跑，日志最后一行是 `epoch 1/2 test acc=98.72%` | `activity` 含这句和进度 |
| A4.6 | 脚本任务的结果 | 接口测试：`/api/task` 一个完成的脚本任务 | `result` 是输出 JSON 的数值项 |
| A4.7 | 运行输入能读 | 接口测试：`/api/run-doc` 取 `research`、`config`，取不存在的 `doc` | 内容对；不存在的回 404 |
| A4.8 | 文件太大 | 测试：放一个 300 KB 的文件 | `truncated` 为真，内容不超过 256 KB |

### WP5 进度与指标（第一期）

**目标**：不改任何脚本，作业的输出变成进度和曲线。

**范围**：`src/grove/runtime/progress.py`（新）、`runtime/_contracts.py`（`WatchSpec.metrics_regex`）、`grove/plot/`（无改动，复用 `progress`）、`web/detail.py`、`web/payload.py`。

**做法**：按 4.7。解析结果在守护进程里按（路径、大小、修改时间）缓存。

**验收标准**：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A5.1 | 内置进度模式 | 单元测试逐个喂 4.7 列的写法 | `done`、`total`、`percent` 对 |
| A5.2 | 回车刷新 | 测试：一行里用回车刷新了 30 次 | 只留最后一次 |
| A5.3 | 内置指标 | 测试：`Epoch 02/05 loss: 0.3123 - val_acc: 0.9801`、`epoch 1/2 test acc=98.7200%`、`latency_us=675.2` | 系列名、值、单位对；`test acc` 带前缀 |
| A5.4 | 不该算的不算 | 测试：`params=541,610`、日期、路径 | 不产生系列 |
| A5.5 | 声明的模式 | 测试：给一条带 `value`、`step`、`name` 的正则 | 按声明取；没 `value` 组的正则在构造 `WatchSpec` 时被拒 |
| A5.6 | 接口 | 接口测试：一个在跑的脚本任务，日志如上 | `/api/task` 的 `progress` 对；`metrics_chart` 有 SVG |
| A5.7 | 曲线带基线 | 同上，运行有基线 | SVG 里有基线参考线 |
| A5.8 | 没有可解析的输出 | 测试：日志只有启动信息 | `progress` 为 `null`，`metrics_chart` 为 `null`，不报错 |
| A5.9 | 节点上能看到 | DOM 测试：节点页在跑的节点 | 有进度条或「epoch 1/2」 |

### WP6 页面：节点页、任务页、返回、顶栏、总览

**目标**：点一个节点进一个独立页面，左上角返回；顶栏只留一句目标；总览的两张卡按节点说结果。

**范围**：`src/grove/web/static/js/`（`02-route.js`、`10-shell.js`、`20-run.js`、`21-overview.js`、`22-process.js`、`24-tables.js`、`25-records.js`、`30-detail.js`、新文件、`33-reading.js`、`34-log.js`、`35-diff.js`、`90-boot.js`、`index.html`），`styles.css`，删除 `32-inspector.js`；`tests/test_ui_layout_dom.py`、`tests/test_web_server.py`、`tests/test_web_injection.py`、`tests/front_end/page.test.js`、`tests/test_web_front_end.py`。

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

**验收标准**：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A6.1 | 没有右侧面板了 | 在 `static/js` 和 `styles.css` 里搜 `inspector`、`insp-`、`is-insp`；DOM 里搜 `#inspector` | 没有 |
| A6.2 | 节点页 | DOM 测试：点谱系上的一个节点 | 地址是 4.6 的节点页；页面上有标题、状态、结果或当前活动 |
| A6.3 | 首屏 | 1280×800 和 1600×900 下量标题、状态、结果（或当前活动）的包围盒 | 都在视口内，不用滚动 |
| A6.4 | 返回在左上 | 量返回按钮的包围盒 | 左边缘离内容区左边缘不超过 24 px；顶边离运行顶栏的底边不超过 16 px；宽高不小于 24 px |
| A6.5 | 返回管用 | 点返回；按 Esc；用浏览器后退 | 三种都回到进来前的页签和滚动位置；直接输入地址打开时，返回去流程页 |
| A6.6 | 阅读类视图 | 工单、会话、日志、差异各打开一次 | 左上是返回，右上没有「收起」；面包屑是显示标题 |
| A6.7 | 顶栏 | 用发起人这次的目标原文（400 余字），侧栏展开和收起各量一次 | 顶栏高度不超过 112 px；目标最多两行 |
| A6.8 | 目标视图 | 打开 `research.md`、规格、配置各一次 | 正文对得上文件；返回可用 |
| A6.9 | 总览的两张卡 | DOM 测试：有结果和在跑的节点各一个 | 每行主文字是标题；有结果的行有指标和判定；在跑的行有当前活动 |
| A6.10 | 地址 | Node 测试 `tests/front_end/page.test.js` | 新地址读得出、建得出；旧地址换成新的 |
| A6.11 | 状态在地址栏里 | 刷新节点页、阅读视图 | 不丢 |
| A6.12 | 既有的门 | `tests/test_web_injection.py`、`tests/test_ui_layout_dom.py` 的重叠、截断、同 key、12 px 下限 | 全过 |
| A6.13 | 截图矩阵 | 主页加五个页签加节点页、任务页、目标视图，浅深两色，1100、1280、1600 | 齐全，没有重叠和裁切 |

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

### WP9 `nas_agent`

**目标**：自己标定基线，目标相对基线，节点带结果，任务有标题。

**范围**：`methods/nas_agent/flow.py`、`decisions.py`、`panels.py`、`prompts.py`、`pareto.py`、`method.yml`，`tests/methods/test_nas_agent*.py`。

**做法**：
1. 显式命令模式下先派一个 `baseline` 脚本任务，在未改动的代码上跑 `probe_cmd`；结果写进状态并调 `ctx.set_baseline`。基线任务失败时停下来问人。统一契约模式沿用 `prepare` 的结果，同样调 `ctx.set_baseline`。
2. 取指标用 `resolve_metric`：`latency_us`、`latency_ns` 自动换成配置的单位；换算过的在节点上注明。
3. 可行性加两条：`primary_must_hold`、`secondary_target_ratio`（4.8）。原有的硬上限照旧。
4. 节点带 `metrics`（含基线、目标、方向）、`stage`（提案、实现、评估、训练、复盘）、`summary`；不再发 `pending_` 占位名，方案没出来时节点的名字留空，由基座用代理写的目的补。谱系里加一个「基线」节点，候选挂在它下面。
5. 钉上的数：「最优 accuracy」后面是和基线的差，没有超过基线的方案时写「尚无方案超过基线」；「架构探索进度」按已出评测结果的方案数算；文字改成「已开始」「进行中」「评估通过率」「训练中」。
6. 每个任务带 `title`：`提出方案 1`、`实现方案 1（NarrowVGG_ChannelHalving）`、`修复方案 1 的实现（第 1 次）`、`评估方案 1（第 2 次）`、`复盘方案 1`、`基线评测：未改动的代码`。
7. 评估和训练任务把 `probe_metrics_regex`、`train_metrics_regex` 交给 `WatchSpec.metrics_regex`。

**验收标准**：

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A9.1 | 先标定 | 测试：显式命令模式启动 | 第一个任务名是 `baseline`，基线没完成前没有方案任务 |
| A9.2 | 基线任务失败 | 测试：基线任务回失败 | 停下来问人，不派方案 |
| A9.3 | 单位换算 | 测试：输出只有 `latency_us: 675.2`，配置是 `latency_ms` | 次指标是 0.6752，节点上注明由 `latency_us` 换算 |
| A9.4 | 目标与判定 | 测试：基线 latency 1.351、accuracy 0.9914，比例 0.5；候选 latency 1.354、accuracy 0.9899 | 目标 0.6755 和 0.9914；两项都是未达标；方案不可行 |
| A9.5 | 超过基线的才算最优 | 测试：只有劣于基线的方案 | `best` 为空，钉上的数写「尚无方案超过基线」 |
| A9.6 | 节点带的东西 | 测试：推出来的谱系面板 | 节点有 `metrics`、`stage`、`summary`；有「基线」节点，候选的 `parent` 是它 |
| A9.7 | 任务标题 | 测试各阶段派出的任务 | 标题如做法第 6 条 |
| A9.8 | 进度计数 | 测试：一个方案评估完、在复盘 | 「已评估 1 / 16」 |
| A9.9 | 统一契约模式 | 既有测试 | 全过，且也调了 `ctx.set_baseline` |
| A9.10 | 存活判定修好之后 | 跑一次带脚本作业的端到端 | 「评估通过率」不再把丢的作业算成评估失败 |

### WP10 其余内置方法的基线

**目标**：有起点的方法都把起点的评测结果报成基线。

**范围**：`methods/greedy`、`mcts`、`evotrias`、`genesis_nas`、`evoresearch` 里起点被评测的那一处。

**做法**：起点评测出结果时调 `ctx.set_baseline("基线：起始代码", metrics, task_id)`。方法没有「起点评测」这个概念的，在这一节记下原因，不改。

**验收标准**：每个方法一条测试，起点评测后 `baseline.json` 在；没有的记原因。

### WP11 文档

**范围**：`docs/web/pages.md`、`panel-contract.md`、`chart-style.md`、`docs/status/CHANGELOG.md`、`docs/architecture/master-plan.md`（如有涉及）、`README` 里提到看板的句子。

**做法**：把第 4 节的契约和第 6 节的做法写进去；`pages.md` 里「目标那一句不截断」「点一项打开右侧检查器」「检查器」一节按本工单改。

**验收标准**：文档里的地址、键名、阈值和代码一致；没有本工单之外的多改。

### WP12 全局验收

| 编号 | 条目 | 怎么查 | 通过线 |
|---|---|---|---|
| A12.1 | 全量测试 | 仓库外的运行器跑 `tests/` | 没有失败和错误；跳过的只是这台机器上需要符号链接权限的那些 |
| A12.2 | 质量门 | 5.1 的全部 | 全过 |
| A12.3 | 和真实运行对一遍 | 用 `r-20261223-022420` 的副本起一个只读看板，逐页走一遍第 6 节的页面条目 | 评估任务的结果显示出来了；基线显示出来了（这个运行没有基线文件，用一份造的 `baseline.json` 核对画法）；`a0002` 的标题是代理写的目的 |
| A12.4 | 没碰别的 | `git status`、`git diff --stat` | 只有本工单列的文件；`Grove-dev` 没有改动 |

## 七、不在第一期

- 曲线的时间轴和预计剩余时间：要在包装进程里给输出记时间，另开一期。
- 作业自己上报的标记行（`GROVE_METRIC …`）和指标文件通道。
- `grove_wait` 的返回里带进度。
- 1100 px 以下和手机布局。

## 八、执行记录

- 2026-12-23：建 `Grove-dev2`（`feat/node-page`）。记下基线：`/api/run` 0.10–0.29 秒、`/api/task` 代理任务 1.72 秒、脚本任务 0.30 秒（发起人机器，训练负载下）。
- 2026-12-23，WP1 完成（待验收）。改动：`runtime/jobs.py`（`ProcessSupervisor(lost_confirm_seconds=10.0)`；有心跳的作业心跳读不到时，包装进程活着就是运行中；包装进程不在后要连续 `lost_confirm_seconds` 都不在且没有回执才判丢失；判丢失时终止最后心跳里的子进程）、`runtime/_jobrun_stream.py` 与 `runtime/jobrun.py`（写心跳失败不结束作业，30 秒内最多往日志记一条）、`runtime/_engine_reconcile.py`（任务失败的消息带确认秒数、最后心跳、最后输出、日志路径）、`web/status.py`（页面上是「作业进程丢失（… 秒内持续不可见；最后心跳 …；最后输出 …）」）。证据：`tests/test_job_liveness.py` 12 个新测试全过（A1.1–A1.6，含一个真起作业的集成复现）；`tests/test_proc_watch.py` 里两个旧测试改成 `ProcessSupervisor(lost_confirm_seconds=0.0)`，断言的意思不变（其中一处另加一条：默认的监督器第一次看时仍说运行中）；当时跑的回归集 74 过 1 跳。
- 2026-12-23，WP2 完成（待验收）。改动：`Task.title`（`api.py`）、`TaskRow.title` 与 `tasks.title` 列（旧库补列）、`runtime/plan.py`（新，显示标题的回退链：`plan.md` 首行 → `title` → `name`，80 字截断）、工单首行 `# 工单：<显示标题>`、`grove_status` 的在飞任务与 `grove_next` 的派发项带 `title` 和 `display_title`、`host/templates/SKILL.md` 的子代理 `description`、`/api/run` 与 `/api/task` 的任务带 `title`、`plan`、`display_title`、页面（任务表格、事件流、检查器头部、阅读视图和差异视图的面包屑、任务的 CSV 导出）。证据：`tests/test_task_title.py` 6 个（A2.1–A2.3、A2.5）；`tests/test_core_engine.py::test_a_task_carries_its_title_to_the_order_the_dispatch_and_the_status`（A2.4，经真引擎走一遍派发，并验证代理写了 `plan.md` 之后显示标题换成那句）；`tests/front_end/page.test.js`「how a task is named」3 个加任务表格一格的渲染断言 1 个（A2.6）；`tests/test_task_title.py tests/test_core_engine.py tests/methods tests/test_cp0_contracts.py tests/test_concurrency_safety.py` 218 过 1 跳（A2.7）；web、宿主、分层相关的 80 个全过；`ruff check src tests tools` 无报错，`npm run lint`、`npm run format:check` 无报错。和工单写得不一样的地方：检查器、阅读视图、差异视图也顺手改成了显示标题（它们在 WP6 会被重做）；节点页上的命名留给 WP6。A2.6 的「DOM 测试」做成了 Node 里渲染任务表格一格的断言，没有在 Playwright 矩阵里加断言。
- 2026-12-23，质量门的一处更正。`main`（`9e9f411`）上 `ruff format --check` 本来就不过的文件，本工单改到的有 10 个：`runtime/_contracts.py`、`_engine_control.py`、`_engine_deliver.py`、`_jobrun_stream.py`、`web/detail.py`、`web/payload.py`、`web/status.py`、`web/views.py`、`tests/test_core_engine.py`、`tests/test_proc_watch.py`。整文件重排会把这些改动淹掉，所以 5.1 的格式检查改成查「本次新增或改动的行」，工具是新增的 `tools/ruff_format_touched.py`；到 WP2 为止改动的 24 个 Python 文件全部 `ok`。
- 2026-12-23，WP3 完成（待验收）。改动：`spec.py`（单位表 `METRIC_UNITS`、`split_metric_key`、`metric_dimension`、`convert_metric_value`、`unit_mix_suspected`；新角色 `baseline`）、`grove/_api_metrics.py`（新，`resolve_metric`，经 `grove.api` 给出）、`runtime/baseline.py`（新，`baseline.json` 的校验和读写）、`api.py`（`BaselineContextProtocol` 和 `grove.api.set_baseline(ctx, …)`）、`runtime/_engine_context.py` 与 `runtime/_engine_deliver.py`（方法调 `set_baseline` 先记着，事件提交之后才写文件）、`plot/tokens.py`（`--baseline`，17 个角色）、`plot/_validate_shapes.py`（柱状图的 `baseline`、`stats` 项的 `metric`）、`plot/charts/`（`_svg.py` 的 `baseline_name`；`_scatter.py` 空心菱形加通向两轴的虚线，基线离候选点不到 2.5 个留白宽度时延伸坐标轴，更远时从图边标出；`_progress.py` 带 `role: baseline` 的参考线；`_bars.py` 贯穿的虚线，名字写在图的正上方，虚线在柱子自己的数字处断开）、`web/baseline.py`（新，读面板时补基线、和基线比读数、单位一致性检查）、`web/payload.py`（`baseline`）、`web/registry.py`（`baseline.json` 的戳）、`web/export.py`（归档摘要里的基线）。证据：`tests/test_run_baseline.py` 26 个（A3.1、A3.2、A3.4–A3.10）；A3.3 是 `tests/test_core_engine.py` 的两条（经真引擎：方法调 `ctx.set_baseline` 之后 `baseline.json` 落在运行目录；事件回滚时不写）和 `tests/test_web_server.py` 里 r-beta 的 `/api/run`；A3.9 的截图是 `%TEMP%\grove-review\ui-1223\shots\wp3-baseline-{light,dark}.png`（散点、曲线、柱状、关键数字各一）；A3.11 是三个 `tests/test_plot_*` 和 `tests/test_ux_and_audit_fixes.py` 全过。回归：`test_run_baseline`、`test_core_engine`、`test_cp0_contracts`、`test_architecture_layers`、`test_web_server`、`test_web_front_end`、`test_web_injection`、三个 `test_plot_*`、`test_ux_and_audit_fixes` 共 168 过 1 跳；`tests/test_ui_layout_dom.py` 15 过；`tests/methods` 139 过；全量（除这两组）364 过 15 跳。全量的第一遍里 `tests/test_dataset_collection.py::test_two_phase_ctx_collect_git_snapshot_cas_and_in_project_exclude` 失败过一次（`by_outcome` 里少一条），同一棵树重跑没有复现，`main` 的导出树（318 过 15 跳）也没有，本工单没有碰数据集采集，按偶发记下。质量门：`ruff check src tests tools` 无报错，改动的行全部过 `tools/ruff_format_touched.py`，新建的文件过 `ruff format --check`。和工单写得不一样的地方：（1）`set_baseline` 没有加进 `ContextProtocol`，另起了 `BaselineContextProtocol` 和 `grove.api.set_baseline(ctx, …)`，不带这个方法的宿主上下文照旧能用；（2）做法第 5 条「挂在节点和任务的结果上」随 WP4 做（节点带 `warnings`），页面上的提示标记随 WP6 做；（3）4.2、4.3 里补了实现时定下的细则；（4）`_bars.py` 的 `render_bars` 超过 60 条语句，拆成了几个函数，整文件重写，没有基线的柱状图画出来的东西不变。
