# 面板接口

2026-12-25 ｜ 状态：已实现（`grove.plot`），18 种图型都有渲染器；2026-12-19 按发起人当天的两条裁定修订；2026-12-24 按[节点页工单](../status/2026-12-23-node-page-work-order.md)第四节的契约补了节点的指标、阶段和活动、`stats` 的四个键、轴点名的指标和基线；2026-12-25 新增 `graph`/`heatmap`/`distribution`/`image`/`gallery` 五种图型、全图型节点穿透锚点、目标自适应组套与 `ctx.publish_node` ｜ 配套 [chart-style.md](chart-style.md)（长什么样）、[pages.md](pages.md)（进哪个页面）

标〔已定〕的是发起人定过的，标〔拟议〕的是设计，标〔事实〕的有出处。

## 一、三层

| 层 | 归谁 | 内容 | 方法能做什么 |
|---|---|---|---|
| 样式令牌 | 基座 | 颜色、字体、圆角、阴影、动效，浅深两套 | 不能改；只能引用角色名 |
| 渲染器 | 基座 | 封闭的图型集合，加图例、提示框、控件 | 不能新增图型；选类型、给数据 |
| 数据 | 方法 | `ctx.publish(panels)` 推上来的 JSON | 推数据。不写 HTML、CSS、SVG |

〔已定〕发起人 2026-12-09：「把本次的绘图风格固化成固定接口，后面所有工作流都可以复用」；两层不混，方法只推数据。

〔定案〕渲染器用 Python 出 SVG，网页和导出的文件共用一套。图型集合是封闭的，所以绘图不引图表库。页面上和绘图无关的通用件用成熟库，不自己写（发起人 2026-12-19：「语法高亮，增量渲染。这些有成熟的库就直接用，不要自己从头造，其他的应该类似」）：增量渲染用 morphdom，语法高亮用 highlight.js（页面不自己维护扩展名表），工单和代理正文用 markdown-it 加 DOMPurify，图标用 Lucide；浏览器构建放在 `src/grove/web/static/vendor/`，和发布的文件逐字节一致，版本和许可证记在同一目录的 `LICENSES.md`，离线归档把它们一并内嵌。〔事实：12-09 讨论稿提议的是把原型移植成 JS，这里是随 v3「基座用 Python」改的〕

渲染器只照数据画。它替方法算的只有三样：`bars` 排谁在前、`scatter` 的前沿阶梯、`stems` 的历史最优虚线，都按轴的方向算。历史最优线这类派生量由推数据的一方算好再给。基线也不是渲染器算的：它来自运行的 `baseline.json`，基座在收面板时按轴点名的指标补进去（第四节「基线」），方法自己给了的不动。

## 二、信封与推送

```json
{"id": "evo-progress", "type": "progress", "title": "历史最优", "overline": "evotrias · 进程",
 "span": 2, "height": 360, "caption": "空心圆是每次评分自己的值；阶梯线是到此为止的最优值。",
 "tools": [{"kind": "segment", "param": "exposure", "options": ["Protected", "Exposed"], "on": 0}],
 "data": { }}
```

| 键 | 必填 | 含义 |
|---|---|---|
| `id` | 是 | 这次运行里不重复。页面按它记住折叠状态 |
| `type` | 是 | 图型名，见第四节。不认识的类型原样显示 JSON |
| `data` | 是 | 数据 |
| `title` | 否 | 标题 |
| `overline` | 否 | 收下，页面不画。〔发起人 2026-12-19：不设小字备注〕来源写进标题（「贪心爬山谱系树」） |
| `span` | 否 | 1 或 2：占一列还是两列 |
| `height` | 否 | 高度提示 |
| `caption` | 否 | 收下，页面不画。怎么读这张图，由标题、轴标题、图例和图上的记号自己说（柱状图截断纵轴时，轴上有断线记号，图例里有「柱长不能按比例读」一项） |
| `tools` | 否 | 控件的声明。形状现在定，控件切换排在后面；没实现之前渲染器忽略它 |

〔拟议〕推送的规矩，四条：

1. **每次推送是全量**。`ctx.publish(panels)` 里的 `panels` 就是这次运行此刻的全部面板，换掉上一次的。所以方法每个事件后把面板从头算一遍再推，不用记「上次推过什么」。
2. **逐张校验，不过的不收**。第七节。一批里合格的面板照收，其余丢掉，上一次的面板被这一次换掉。
3. **界面的错不拦研究**。被丢掉的面板记进运行日志，图表页顶上写一句是哪一张、为什么。`ctx.publish` 返回没通过的面板和原因，全通过就是空列表；规划者可以看，也可以不管。运行不停。
4. **运行结束时**，最后一次收下的面板存进 `<运行目录>/run-page.html`。

〔事实：12-09 讨论稿沿用的是旧基座的校验，信封多一个键就报错；报错发生在规划者里，按 3.2 会回滚并等人。一张图画错就让整个运行停下，所以这里改掉〕

## 三、共同约定

- `x`、`y` 是轴的配置 `{label, direction, range, kind}`；只写一个字符串时当作轴标题。轴还可以用 `metric` 点名画的是哪个指标（指标名，可带单位后缀，如 `latency_us`、`accuracy`），用 `unit` 说明画图用的单位；`label` 只写指标名（`latency_us`、`accuracy`）时也算点名，写了别的字（「时延 (ms)」）就不算。点名是为了基线，见下面「基线」。
- 方向一律写 `"min"` 或 `"max"`。
- 时间是自运行开始的秒数。
- 角色名是封闭集合，取值见 [chart-style.md](chart-style.md) 第一节。不认识的按灰色画。
- 状态只有四个词：`pending`（还没轮到）、`running`（在跑，含等认领）、`done`、`failed`。`steps` 和 `lineage` 用同一套。运行结束后，基座把还记着 `running` 的节点读成「未完成」给页面，不改方法推来的数据（2026-12-24）。
- 格子里的 `null` 画成短横线。
- 一张面板最多 2000 个点（各系列的点、尝试、行都算）。超了由方法先抽样，并在 `data` 里写 `"sampled": true`：图例里多一项「抽样显示」，读者知道点是被抽过的。表格不画这一项，它的「看全部（共 N 行）」已经说了。
- 不认识的 `type` 显示 JSON，不报错。
- 面板里不出现回放相关的东西：没有游标、回放条、上下文卡、事件卡。

## 四、图型（13 种）

〔事实：数据形状取自 12-09 讨论稿 5.3 节和原型实际读的键；标〔拟议〕的是这次新加的〕

### 通用（6 种）

| 类型 | 一句话 | `data` 的形状 |
|---|---|---|
| `progress` | 目标值怎么走到现在 | `x`：`{label, kind, range?}`，`kind` 取 `index`（按次序，默认）或 `time`。`y`：`{label, direction, range?, tail?, tail_ticks?}`，`tail` 是断轴：`[断开处的值, 下界]`，`tail_ticks` 是压缩区里要标名字的刻度。`series[]`：`{id, name, role, draw, points, metric?, unit?}`，`draw` 取 `step` 或 `line`，`points` 是 `[[x, y], …]`，`metric` 点名这个系列画的是哪个指标（基线的参考线按它加）。可选 `attempts[]`：`[[x, y 或 null], …]`；`refs[]`：`{value, label, role?}`；`bands[]`：`{from, to, label, role?}`；`marks[]`：`{x, y, label, role?}`；`stalls[]` |
| `scatter` | 两个指标之间的取舍 | `x`、`y` 都要写方向。`points[]`：`{id, x, y, front}`，`front` 为真是记录在案的前沿成员。可选 `baseline`：`{x, y, label}`（运行有基线且两个轴都对得上基线的指标时基座自动填）；`constraint`：`{at_most, value, label}` |
| `bars` | 排名和参照 | `x`、`y`。`rows[]`：`{label, value, ref, role, delta}`。`direction` 决定谁排第一。可选 `sort`、`domain`、`dec`、`compact`（细条，一行一根）、`baseline`（数值，一条贯穿的虚线；纵轴对得上基线的指标时基座自动填）和 `baseline_label` |
| `stats` | 几个关键数字 | `items[]`：`{id, value, unit, caption, compare, pin, metric, progress, total, best}`。`value` 是数，也可以是排好版的字符串（如 `1h23m`）；`compare` 是同一个数的另一个读法（占比、基线、构成，如「接受 3 / 完成 12」），用正文字号写在标签下面，不是解释；`pin`、`progress`、`total`、`best`、`metric` 见第六节 |
| `table` | 谁好、好多少 | `columns` 是表头的字符串数组；`rows` 每行是一个数组，格子里只有标量。可选 `highlight`（排序依据那一列）、`delta`（增量列）、`direction_col` 加 `direction`、`sections`（分组标题插在第几行之前）。前两名的徽标由渲染器加 |
| `markdown` | 说明文字 | `{text}` |

〔拟议〕新加的：`stats` 每项的 `id` 和 `pin`。旧写法的 `line` 并进 `progress`（`draw: "line"`），新基座里不再有 `line` 这个类型。

`progress` 的例子（〔事实：v2 时期一次真实的 evotrias 运行，断轴加 Note 标记；点和尝试是节选，真实运行有 17 次评分〕）：

```json
{"x": {"label": "评分次数", "kind": "index"},
 "y": {"label": "tour_gap", "direction": "min", "tail": [1.2, 50], "tail_ticks": [43.6456]},
 "series": [{"id": "best", "name": "历史最优", "role": "primary",
             "points": [[0, 43.6456], [1, 0.5251], [3, 0.2501], [13, 0.0271]]}],
 "attempts": [[0, 43.6456], [1, 0.5251], [2, 1.1048], [3, 0.2501]],
 "refs": [{"value": 43.6456, "label": "基线"}],
 "bands": [{"from": 0.5, "to": 4.5, "label": "根阶段", "role": "lilac"}],
 "marks": [{"x": 11, "y": 0.0880, "label": "P1", "role": "good"}]}
```

**基线**（2026-12-25 更新）。运行有基线时（`<运行目录>/baseline.json`：`{"label", "metrics": {"accuracy": {"value", "unit"}, …}, "task_id", "at"}`，可在启动时由 `grove.yml` 的 `run.baseline`（支持 `metrics` / `file` / `from_run` 或 `"latest"`）自动解析落盘，或由方法调用 `ctx.set_baseline(label, metrics, task_id)` 写入，一次运行以最后一次为准；方法可通过 `get_baseline(ctx)` 或 `ctx.baseline` 读取以跳过重复标定），基座在收面板时把它补到四类面板上，方法自己给了的不动：

- `progress`：系列用 `metric` 点名了基线的指标时，自动加一条 `role: "baseline"` 的参考线（已经有一条带这个角色的就不加）；系列没点名的看纵轴；每个指标一条。
- `scatter`：两个轴都对得上基线的指标时自动填 `baseline`，`label` 是基线的名字。
- `bars`：先看纵轴 `y`、再看 `x`，对得上时填 `baseline`（换算到轴的单位）和 `baseline_label`。
- `stats`：项写了 `metric` 又没写 `compare` 时补 `compare`，「基线 <值> <单位>」。

基线按轴的单位换算（基线记的是 `latency_ms: 1.351`，轴画的是微秒，就画在 1351）。图上、图例里的标注一律带「基线」二字，方法自己起的名字跟在后面（「基线：未改动的代码」）；起的名字里已经有「基线」就照写。

### 有父子关系的运行（2 种）

| 类型 | 一句话 | `data` 的形状 |
|---|---|---|
| `stems` | 每次尝试比父代好多少 | `x`、`y`。`rows[]`：`{x, from, to, band, kind, label, role}`，`kind` 取 `root`、`plain`、`good`、`bad`。可选 `zones[]`：`{to, label}`。`root` 表示没有父代；`from` 为空但不是 `root`，表示父代没评分 |
| `lineage` | 候选从哪来、参考了谁 | `nodes[]`：`{id, label, name, summary, gen, lane, parent, order, quality, state, outcome, badges, insp, ref, clickable, metrics, stage, activity}`。`gen` 是第几代，`lane` 是所属谱系，`order` 是同一父代下的次序，`quality` 取 0 到 1（1 是当前最优，没评分是空），`state` 用第三节的四个词，`badges` 是短标签的数组，`insp` 是参考过的候选，`clickable` 为假时这一项没有任务可看、点不开。`lanes[]`：`{id, label, role?}`。`outcome` 取 `accepted`（方法采纳了它）或 `rejected`（方法留下了它、没有往前走），不写就不着色：卡片的边框和圆用它，图例里多「被采纳」「被淘汰」。`focus`：画谁的参考虚线。`best`：当前最优的节点，圆画最大。`col_label`：每一列是什么，可以是一个格式串（`{g}` 是从 0 数的代数，`{n}` 是从 1 数的）或者每列一个名字的数组；不写时列脚是 `G0`、`G1`… |

〔发起人 2026-12-16〕`name` 和 `summary` 是可选的两句话：`name` 说这一步的目的，`summary` 说它的结果，都不是字符串时按没写处理。节点里有 `name` 或 `summary`、且节点不超过 240 个时，渲染器把每个节点画成卡片：名字在最上面，和 `label` 同一行放得下就这么放，放不下就折成两行占满整行宽度，`label` 挪到最后一行徽标的右边；徽标因此放不下时 `label` 让位，只在悬停提示里出现。名字下面依次是 `summary` 和 `badges`：`summary` 最多两行（发起人 2026-12-16：摘要要有信息量，所以先给它两行），`badges` 一行；还放不下的截断，悬停看全文。一行放两行摘要的卡片时，整棵树的行距随之加大，上下两张卡不碰。否则还是圆。`label` 始终是短编号。基座会在读面板时做一件事：节点的 `ref` 指向的任务里，代理开工前写过 `tasks/<任务>/plan.md` 的，用最先写下的那一行替掉 `name`（每个工单都要求写，修复工单也不例外；修复不改变这个候选当初要做的事）。

方法自己给的 `name` 是代理没写目的时的底：`greedy` 给这一轮候选的切入角度（参数校准、局部精修等），`mcts` 给扩展的着眼点，`evotrias` 依次给用户插话的原文、所执行的外部指导的标题、根节点开启谱系的方向（默认方向只写“起点候选”）、子代是谱系内变异还是跨谱系借鉴以及第几代。

〔发起人 2026-12-17〕一棵树只有一个起点时，起点要画出来。`greedy` 原来只画候选，第一轮的候选没有父代，于是每张卡各自成一个根；`mcts` 也把父代是 `root` 的节点一律画成没有父代。现在两个方法都把起点发布为第一个节点：`greedy` 是第一轮出发时的代码（`id` 为 `start`，`label` 是初始程序的名字，工作树模式下是 `HEAD`），第一轮的候选挂在它下面；`mcts` 是搜索树的 `root`，各条主分支挂在它下面。起点没有派发过任务，所以 `clickable` 为假，不计数，也不进总览的流程条；候选的 `gen` 整体加一，第 1 轮在第 1 列。抽样时起点占一个名额，父代被抽掉的候选挂到最近一个还画着的祖先上，一个也没有就挂到起点。`evotrias` 的多个根是多谱系的设计，不变。

〔拟议〕新加的：节点的 `ref`（第六节）、`badges`、`state` 改用四个词。〔事实：12-09 讨论稿里还有 `cursor`、`capsule`、`events[]`，是回放用的，随「不做回放」去掉〕

**节点的三样事实**（2026-12-24，随节点页工单）。节点可以带：

| 键 | 形状 | 谁来填 |
|---|---|---|
| `metrics` | `[{id, label, value, unit?, direction, baseline?, target?, decimals?}]`。`id` 是指标名（可带单位后缀，`latency_ms`），`value` 是数，`direction` 是 `"max"` 或 `"min"`，`baseline`、`target` 是数，`decimals` 是小数位 | 方法；方法没给而基座能从节点的评测任务（完成的脚本任务的输出 JSON）读出数时由基座补，最多 8 个，这时没有方向（只说明是第几个的数不算：`number`、`index`、`id`、`attempt`、`run`、`seed`、`pid`、`port`） |
| `stage` | `{label, index, total}`，`index` 从 1 数：它在自己的流程里走到第几步 | 方法；没给时不显示 |
| `activity` | 一句话：它现在在做什么 | 方法可选；没给时基座按在跑的任务写（任务的标题、进度、最后输出的一行） |

读了面板以后基座再补两样。`metrics` 的每一项：没有单位时按键名的后缀补（`latency_us` → `us`），没有 `baseline` 而运行有这个指标的基线时补上，再算一个 `verdict`（`达标`、`未达标`：先看目标，没有目标看基线，都按方向比；没有方向的不写）。值和基线差五百倍以上的（时间、字节），节点的 `warnings` 里记一条「疑似单位不一致」，节点页和任务页在结果下面把它写出来（`/api/task` 也带 `warnings`）；不改数值。`summary`：节点有了读数，那一句就是基座拼的读数句（`accuracy 0.9899（基线 0.9914）未达标 · latency_ms 1.354 ms（目标 0.675 ms）未达标`，最多 120 个字）——发起人 2026-12-23 定的顺序是标题、评测结果、没有结果时它在做什么、状态；还没有读数时用方法自己写的 `summary`，没有才是它正在做什么（2026-12-24 改：原来写的是方法给的优先，在真实运行上读数反而被一句修复说明、一句指标字典的原样文字占着）。旧版方法把指标字典的原文记成 `summary` 的（旧版 `evoresearch` 的 `{'spectral_efficiency': 3.352…}`），其中的数就是这个节点的读数，那句原文不显示（2026-12-24）。方法显式给的 `metrics`、`activity` 优先。

这三样是公共能力：基座不认识方法，方法把数写进节点的指标，节点页、基线标记、趋势图和取舍图就都有了（[pages.md](pages.md) 第三、四节）。`steps` 的步带同样的三个键。

`lineage` 只画现状。下面的数字是示意，不是真实运行：

```json
{"lanes": [{"id": "c0001", "label": "谱系 1"}, {"id": "c0002", "label": "谱系 2"}],
 "best": "c0005", "focus": "c0007",
 "nodes": [
   {"id": "c0001", "label": "c0001", "gen": 0, "lane": "c0001", "parent": null, "order": 1, "quality": 0.2, "state": "done", "badges": [], "insp": []},
   {"id": "c0005", "label": "c0005", "gen": 0, "lane": "c0002", "parent": null, "order": 1, "quality": 1.0, "state": "done", "badges": [], "insp": []},
   {"id": "c0007", "label": "c0007", "gen": 1, "lane": "c0001", "parent": "c0001", "order": 1, "quality": null, "state": "running", "badges": [],
    "insp": ["c0005"], "ref": {"meta": {"cand": "c0007"}}}]}
```

### 对照实验（4 种）

数据形状现在定下来，用到再实现；没实现时按不认识的类型显示 JSON。

| 类型 | 一句话 | `data` 的形状 |
|---|---|---|
| `grouped` | 几组对象在几个条件下的表现 | `x`、`y`。`groups[]`：`{label, values, roles, caption}`；`series[]`：`{label, role}` |
| `tradeoff` | 一个参数的两面 | `x[]`；`bars`：`{label, values}`；`line`：`{label, values}`，画在右轴。可选 `select`、`knee`、`knee_label` |
| `deviation` | 相对参照的偏差和置信区间 | `rows[]`：`{label, value, ci, ref, role}`；`direction`；可选 `separators[]` |
| `slope` | 一个对象在两个条件下怎么移 | `rows[]`：`{label, from, to, role}`，`from`、`to` 各是一个 `[x, y]`；两个轴各自写范围。范围重叠时才画「没有变化」的对角线 |

### 流程页的（1 种）

| 类型 | 一句话 | `data` 的形状 |
|---|---|---|
| `steps` | 顺序型的步骤流，只画现状 | `{steps: [{id, title, status, next, ref, metrics, stage, activity}]}`（后三个键见上面「节点的三样事实」）。`next` 是出口：写一个 `id` 表示只有一条、往下走；或者一张出口的表 `[{to, kind, label?}]`，`kind` 取 `exit`（往下走）、`loop`（回边）、`on_error`（出错才走）；空数组是终点 |

〔事实：`next` 写成带 `kind` 的表，是 12-09 讨论稿 5.5 节为 Orca 决策门的条件出口提的，这里采纳〕〔拟议〕出错才走的出口统一写成 `kind: "on_error"`，不再单独设 `on_error` 键。

prof_opt 推出来的样子（节选。提案节点自报失败，所以是 `failed`；修复节点正在跑，它的回边指回提案）：

```json
{"steps": [
  {"id": "po_propose", "title": "提案", "status": "failed",
   "next": [{"to": "po_probe", "kind": "exit"}, {"to": "po_repair", "kind": "on_error"}]},
  {"id": "po_gate", "title": "决策", "status": "pending",
   "next": [{"to": "po_propose", "kind": "loop"}, {"to": "po_report", "kind": "exit"}]},
  {"id": "po_repair", "title": "修复", "status": "running",
   "next": [{"to": "po_propose", "kind": "loop"}, {"to": "po_report", "kind": "exit"}]}]}
```

## 五、组件

| 组件 | 归属 | 数据 |
|---|---|---|
| 图例 | 渲染器自动生成，只列这张图实际画出的东西；图例项可以点着开关 | 不需要 |
| 提示框与十字线 | 渲染器自动 | 不需要 |
| 分段切换、选择芯片 | 面板的 `tools` | `{kind, param, options, on, knee?, readout?}`，`kind` 取 `segment` 或 `select` |

〔拟议〕控件切换时要用的备用数据怎么带，做到控件时再定。

## 六、钉上来的数、进展与最佳，和指向任务的引用

〔拟议〕两样都是这次新加的，为的是基座不必懂方法，页面又能点得下去。2026-12-24 随节点页工单改了钉的规矩（下面「进展」「最佳」两段）和引用的去向。

**钉**。`stats` 的项可以标 `"pin": true`。钉上的项同时出现在三个地方：图表页的这张卡、总览的关键数字条（和基座的四项同一种卡片，最多四项）、主页的「进展」「当前最佳」两列。基座不知道什么是最优、什么算进展，这两列只能来自方法。

**进展**：项写 `"progress": true`，`value` 是已做多少，`total` 是计划多少（没有就省略），`unit` 是数的单位（「个方案」「个候选」「轮」），`caption` 说明它是什么。进展只报方法自己的单位，主页和总览的进展只用这样的项；方法没有钉时，基座按「带结果的节点数」报已做多少，不报总数；都不行时显示「尚无进展」。任务数不算进展：`caption` 里带「任务」、或 `id` 是 `task`、`tasks`、`job` 这类词的项，基座不把它当进展。各方法的计划数从哪来见工单 4.9（`nas_agent` 的 `max_architectures`、`genesis_nas` 的 `max_rounds`、`evoresearch` 的 `research.md` 里的 limits 等）。

**最佳**：项写 `"best": true`（或 `role: "best"`，或 `id` 里有 `best`、`top`、`opt` 这类词，或 `caption` 带「最优」「最佳」「最好」），就是「当前最佳」；没有这样的项时这一列空着，不拿别的数字顶替。值是数时主页写「指标 读数 · 比基线高/低 多少」，指标取项的 `metric`（指标名，如 `"accuracy"`），没有 `metric` 时取 `caption` 里的；`baseline.json` 里有这个指标的基线才算后半句。项写了 `metric` 又没写 `compare` 时，基座在卡片上补「基线 <值> <单位>」。

**引用**。`steps` 的步和 `lineage` 的节点可以带 `ref`，值是一个筛任务的条件 `{name?, meta?}`：任务表里任务名和 `meta` 里对应的键值都对得上的任务。在流程页里点了这一项，进它的页面（[pages.md](pages.md) 第四节「节点页和任务页」）：谱系的候选、流程的步进节点页，`ref` 指向的任务在节点页的「步骤」里按时间列出，从一步进任务页；任务带或一组任务进其中最要紧的那个任务的页面。`steps` 的步不写 `ref` 时，按「任务名等于这一步的 `id`」找。

形状检查（第七节）把关：`pin`、`progress`、`best` 是布尔值，`total` 是有限数，`metric` 是指标名。

## 七、校验

〔拟议〕推送的时候校验，逐张进行（第二节的规矩 2、3）。

| 查什么 | 规则 |
|---|---|
| 信封 | 键只能在第二节的表里；`id`、`type`、`data` 必须有；`id` 是字符串 |
| 点数 | 加起来不超过 2000 |
| `progress` | `x`、`y` 是轴的配置；`y` 写了方向；至少一个系列，每个系列有点数组 |
| `scatter` | 两个轴都写了方向；至少一个点，每个点有 `x`、`y`；写了 `baseline` 时它有 `x`、`y`，写了 `constraint` 时它有 `value` |
| `bars` | 至少一行，每行有 `label`（字符串）、`value`（数）；`direction` 是 `min` 或 `max`；写了 `baseline` 时它是数 |
| `stats` | 至少一项，每项有 `id`、`value`；`id` 不重复；`pin`、`progress`、`best` 是布尔值，`total` 是有限数，`metric` 是指标名（2026-12-24） |
| `table` | 有 `columns` 和 `rows`；每行的格数和列数一致；格子只能是标量 |
| `markdown` | `text` 是字符串 |
| `stems` | `rows` 是数组 |
| `lineage` | `nodes` 是数组；`id` 不重复；`state` 是四个词之一；`quality` 是空或 0 到 1；每个节点的 `metrics`、`stage`、`activity` 写了才查（下面三行，每个节点都查） |
| `steps` | `steps` 是非空数组；`id` 不重复；`status` 是四个词之一；每个出口的 `to` 是表里已有的 `id`，`kind` 是三个词之一；每一步的 `metrics`、`stage`、`activity` 同 `lineage` |
| 节点的 `metrics` | 数组；每项有非空的 `id` 和有限数 `value`；`direction` 写了要是 `min` 或 `max`；`baseline`、`target` 是有限数或空；`decimals` 是不负的整数；`unit` 是非空字符串 |
| 节点的 `stage` | `{label, index, total}`：`label` 是非空字符串，`index`、`total` 是整数，`1 ≤ index ≤ total` |
| 节点的 `activity` | 字符串 |
| `grouped`、`tradeoff`、`deviation`、`slope` | 形状校验已补齐（`_validate_comparative.py`），均支持可选 `node`/`id` 穿透锚点 |
| `heatmap` | `rows`、`columns` 非空字符串数组；`values` 二维数值或空值矩阵与行列对齐；可选 `row_nodes`、`annotate`、`direction`、`vrange`、`color_label` |
| `distribution` | `groups` 非空数组（每项含 `label` 及 `values` 或 `stats`）；`mode` 取 `box` / `hist` / `ecdf` / `strip` |
| `graph` | 可选 `groups`（`kind ∈ {phase, lane, cluster}`，`layout ∈ {flow, generations, lanes, grid}`，`parent` 无环，`collapsed`）；`nodes`（`id` 不重复、`kind`、`state`、`quality`、`metrics`/`stage`/`activity`）；可选 `edges`（`from`/`to` 合法、`kind ∈ {flow, parent, ref, loop, on_error, spawn, merge}`） |
| `image`、`gallery` | 仅允许 `{src: {task, path}}` 运行内受控引用（禁止任何外部 URL / `data:` / `javascript:` / `..` / 非白名单扩展名）；统一经 `<img src="/api/task-media?...">` 加载，SVG 强制 `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'` 与 `X-Content-Type-Options: nosniff`，单图 `<= 5 MB`、离线归档总量 `<= 20 MB`，卡片头部显式标示「附图」 |
| 信封扩展键 | `place ∈ {overview, charts, tables, attachments}`、`order`（整数）、`views`（2~6 个 `{label, data, type?, title?}` 子视图，递归校验） |
| 其余 | 不认识的类型只查信封 |

### 七点五、通用节点穿透与自适应可视化协议（2026-12-25）

- **全图型 `data-inspect-node`**：`progress`（支持 `series.nodes`、`attempt_nodes`、`milestones` 或三元组 `[x, y, node]`）、`scatter`（`node`/`id`，支持 `group`、`feasible: false` 独立 `out-pts` 层、`refs`、`size`）、`bars`、`stems`、`tradeoff`、`grouped`、`deviation`、`slope`、`heatmap`、`distribution` 均在命中区透出 `data-inspect-node="<node_id>"`；`table` 支持并行数组 `row_nodes`（单元格仍严禁塞对象），基座亦对未声明 `row_nodes` 的旧表自动按第 0~1 列匹配已知 `node.id`。
- **演进曲线里程碑与断轴**：主阶梯线跃升拐点绘制实心高亮锚点；增益最大的 Top-5 + 最新最优点通过 `CollisionMap.place_pill` 无碰撞放置摘要胶囊；早期极值偏离主体 `> 8×IQR` 且点数 `>= 4` 时自动启用 `y.tail` 断轴；连续 `>= 6` 次未刷新最优时自动标示 `stalls` 平台期。
- **目标维度自适应组套（`grove.web.adaptive`）**：基于纯通用数学特征自动派生（已评节点 `<= 2` 不额外打扰，方法自推同类型面板自动去重让位）：
  - `D == 1`（单目标）：仅绘制 `历史最优` 曲线，自动配套 `较前序节点变化`（`stems`）、`排名前列`（`bars`）、`各分组分布`（`distribution`），不画无意义 Pareto 散点；
  - `D >= 2`（双/多目标，含同向与反向冲突）：绘制 `取舍`（`scatter`，`D >= 3` 时附多指标对 `views` 切换）、`前沿权衡与拐点`（`tradeoff` 几何归一化自动标出 `knee`）及 `较前序节点变化`（`stems`）；
  - 无方法表格时自动生成 `节点结果总表`（`base-nodes-table`）。
- **节点作用域面板 `ctx.publish_node(node_id, panels)`**：独立原子写入 `<run_dir>/views/nodes/<node_id>.json`，通过 `GET /api/node-panels` 按需加载（离线归档打包进 `node_panels`），避免膨胀 `/api/run`。
- **带类型交付件与 `media.json`**：`Task.deliverables` 兼容纯字符串与 `{path, kind, label?, caption?}`（`kind ∈ {code, doc, image, data, table, json, markdown}`），自动合并任务目录可选 `media.json` 清单。

`table` 的格子不能塞对象：分组标题用 `sections`，行关联节点用 `row_nodes`，前两名的徽标由渲染器加。

## 八、两个示例方法推什么

〔拟议〕和 [methods.md](../spec/methods.md) 第四节的能力表一致。

| 方法 | 面板 `id` | 类型 | 内容 | 进哪个页面 |
|---|---|---|---|---|
| prof_opt | `po-flow` | `steps` | 八个节点和出口，现在的位置，每个节点最近的结果 | 流程页的画布 |
| evotrias | `evo-stats` | `stats` | 当前最优、候选进度（钉上来）；在飞、成功、全败的计数 | 图表页；钉上的项进总览和主页 |
| evotrias | `evo-progress` | `progress` | 历史最优的阶梯线，加每次评分的点 | 图表页 |
| evotrias | `evo-lineage` | `lineage` | 候选的现状：谱系、父子、参考、状态；人工插入的带 `user` 徽标 | 流程页的画布 |
| evotrias | `evo-guidance` | `table` | 元指导的结局 | 表格页 |
| evotrias | `evo-notes` | `markdown` | Notes 概况 | 总览的说明位 |
| evotrias | `evo-attempts` | `table` | 尝试表 | 表格页 |

所以第一批要实现的渲染器是六种：`steps`、`stats`、`progress`、`lineage`、`table`、`markdown`。其余七种形状已定，用到再实现。

## 九、作业输出的解析声明（`output:`，2026-12-24）

基座不知道任何领域的词。作业打出来的进度行、指标行长什么样，由方法或项目用模板声明，基座把模板编译成正则去读（`src/grove/runtime/patterns.py`、`progress.py`）；不声明就认的只有纯语法。本节里的例子都由 `tests/test_output_patterns.py` 读出来对过。

**不声明也认的（纯语法）**：`名字=数值`、`名字: 数值` 的读数——名字一两个词、可以带单位后缀（`latency_us` 是指标 `latency`、单位 `us`），数值后面可以跟 `%` 或单位；读数后面只能是行尾、分隔符号或另一个读数（`INFO: 7 files` 不是读数；带千位分隔逗号的数不算）。进度只有两种：单独一行的百分数（`42%`）、单独一行的「已完成/总数」（`450/1000`）。

**模板**。占位符固定这几个：

| 占位符 | 读的是什么 |
|---|---|
| `{done}`、`{total}` | 整数：已完成多少、一共多少（可以带千位逗号） |
| `{percent}` | 带 `%` 的数 |
| `{value}` | 一个数：一次读数 |
| `{step}` | 整数：这次读数在第几步，曲线的横轴 |
| `{name}` | 名字，一两个词 |
| `{unit}` | 数后面的单位（可以没有） |
| `{label}` | 作业自己对所处阶段的叫法 |
| `{*}` | 不关心的内容 |
| `{done-1}` | 同 `{done}`，只是打印的数是正在跑的那一个（`Epoch 2/5` 时完成的是 1 个） |

模板里的文字按原样匹配（自动转义），不分大小写，空白宽松，在一行里找，不要求整行一致；模板开头的词要是个整词（`substep 3/9` 不匹配 `step {done}/{total}`）。带 `{done}`、`{total}`、`{percent}`、`{label}` 的模板管进度条，带 `{value}` 的管曲线，一条模板可以两者都管。进度取最后一句，同一行里先声明的优先；一行里被声明读过的那一段，纯语法不再读。进度条上的话：条目写了 `label` 就用它（占位符换成读到的原文）；没写就是模板开头的词、`{label}` 读到的话和打印出来的数（`epoch 2/5`、`step 450/1000`、`1850/5000`）。

几条限制，都是为了让一条声明读一行的时间只和这一行的长度相当：占位符在一个模板里各写一次（模板在一行里读到几处就算几处，所以一条读数写一个模板；`{*}` 不限）；模板开头的 `{*}` 等于没写（匹配本来就从最左边能读的地方起）；通配符（`{*}`、`{label}`）旁边的空白不算，通配符自己就能匹配空白；声明只在每一行的前 2,048 个字符里找——进度行和读数行都短，更靠后的 `名字=数值` 仍由纯语法读。

**写在哪里**。三层，高的盖低的，`progress` 和 `metrics` 两个列表各自整个替换（上层只写了 `progress` 时，`metrics` 仍用下层的）：

1. 方法自带的默认值：`methods/<方法>/method.yml` 的 `output:`。内置的六个方法都带了下面 `progress` 的四行，所以它们的任务照常有进度条。
2. 项目的 `grove.yml` 的 `output:`（运行开始时记进这个运行的 `config.json`）。
3. prepare 阶段的输出：`research_spec.json` 可以带一个 `output`，基座的 prepare 把它带出来，事件提交之后记进运行目录的 `patterns.json`（做法同 `baseline.json`）。

任务自己的 `watch.metrics_regex`（正则）照旧可用，排在最后。

```yaml
output:
  progress:
    - 'Epoch {done-1}/{total}'
    - 'step {done}/{total}'
    - '{percent}|{*}| {done}/{total} [{*}'      # 一行里反复刷新的进度条
    - '{done}/{total} [{*}'                      # 以「450/1000 [====」开头的一行
  metrics:
    - '] {name} {value}'                         # 「[train] loss 0.5112」：方括号后面的读数，曲线 loss
    - '({name} {value}{unit})'                   # 「(acc 91.23%)」：括号里的读数和单位，曲线 acc（单位 %）
    - {regex: '(?P<step>\d+) .* score (?P<value>[0-9.]+)', name: 'score', metric: 'score'}
```

`{*}` 写在模板开头时要当心：这样的模板（`{*}{name} {value}`）会匹配任何一行里的「一个词后面一个数」，进度行（`Epoch 2/5`）也会被读成一条曲线。模板写得具体些——带上那一行里固定的符号，像上面的 `] {name} {value}`。

**条目还能写什么**：`name`（曲线的名字；没写就是 `{name}` 读到的，再没有就是「指标 N」）、`label`（进度条上的话）、`unit`（曲线的单位）、`metric`（这条曲线是运行基线里哪个指标的读数）。正则的命名组同占位符（`value`、`step`、`name`、`unit`、`done`、`total`，另有 `split` 和 `name` 一起写成「<split> <name>」）；一条正则必须有 `value` 组才算指标。

**曲线和基线**。曲线的名字就是基线里的指标名时（单位后缀不算：`latency_us` 对 `latency_ms`）带基线参考线，单位不同由基座换算；名字不一样（`val_acc` 对 `accuracy`）时要在条目里写 `metric: accuracy`，不写就没有基线记号，也不警告。曲线按单位分组画图（一个单位一张，最多三张）；名字按原样，`train loss` 和 `train_loss` 是两条曲线，要并成一条就用同一个 `name` 声明。
