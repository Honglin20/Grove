# Grove Web 可视化补齐需求文档

- 日期：2026-12-24
- 状态：**需求已确认，待开发**（交由开发 session 实现）
- 相关文档：[2026-12-24-atlas-method.md](2026-12-24-atlas-method.md)（第一个使用方，第 8、11 节）；现行契约 `docs/web/panel-contract.md`、`docs/web/pages.md`

### 决策记录（2026-12-24 与项目发起人确认）

| # | 决策 |
|---|---|
| V1 | 画布按“结构原子 + 语义封闭 + 布局自动”做新的 `graph` 类型；`steps` / `lineage` 自动转换为 `graph`，现有方法不改 |
| V2 | 布局自己实现四种受限布局（`flow` / `generations` / `lanes` / `grid`），**不引入布局库**，也不在前端做布局；网页和导出继续共用 Python 渲染 |
| V3 | Agent 图片走两层：带类型交付件自动预览为主；`image` / `gallery` 面板经 `ctx.publish` 提升为辅。**同意开 `image` 面板这个口子**，约束见 3.5 |
| V4 | 箱线图（`distribution`）、平行坐标、甘特图只进图表页，不进总览，符合 `pages.md` 原意 |
| V5 | 不给 Agent 开推面板的工具；图表仍由方法 `flow.py` 推送，保持“固定、按预期显示” |
| V6 | 实施顺序：第 1 批先于 Atlas；第 2 批与 Atlas 并行；第 3、4 批之后再做（第五节） |
| V7 | 图型目录列全（第二节），按 P0 / P1 / P2 分批，不一次做完 |


基于当前代码：`grove.plot`（Python 生成 SVG，自己实现排版，没有引入第三方图表 / 布局库）、`grove.web`（只读页面，面板按类型自动摆放）、`ctx.publish`（方法推送数据的唯一入口）。

三件事：**画布原子化**、**图型目录补全**、**图片 / 附件接口**，外加一项它们都会用到的基础改动：**面板的摆放位置与作用域**。

---

## 一、画布：应该更原子，但要“结构原子、语义封闭、布局自动”

### 1.1 现在的问题
| 现状 | 后果 |
|---|---|
| 画布只能是 `steps` 或 `lineage` 中的一个（`canvas.py::place_panels` 只取第一个） | “先走流程、再展开谱系、最后回到流程”这类方法（Atlas、prof_opt 加上搜索）画不出来 |
| 两种类型各有一套写死的排版（`_steps.py`、`_lineage.py`、`_lineage_cards.py`，合计约 1300 行） | 每出现一种新的方法形态，都要新增一种画布类型 |
| 没有分组 / 层级，节点没有种类之分 | 阶段节点和候选节点画得一模一样；节点多了只能抽样，不能折叠 |
| 边只有父子和参考两种（steps 中另有 exit / loop / on_error） | 跨谱系借鉴、产生新谱系、合并等关系表达不出来 |

### 1.2 原子化到什么程度
有三个层次可选：

| 层次 | 方法提供什么 | 评价 |
|---|---|---|
| 完全原子（坐标、颜色、形状都由方法给） | 一切 | **不推荐**。方法变成了 UI 设计者，各方法风格不一致、排版出错；也违背了“方法只推数据”的已定原则 |
| **结构原子 + 语义封闭 + 布局自动**（推荐） | 节点、边、分组三种原子，以及每个分组用哪种布局预设 | 能拼出任何“流程 + 树 + 泳道”的组合；颜色和形状由封闭的语义词表决定；坐标由基座计算 |
| 现状（整张图只有两种预设） | 选一种类型 | 太死 |

### 1.3 数据模型：新增 `graph` 画布类型
```json
{"type": "graph", "data": {
  "groups": [
    {"id": "prep",   "label": "准备",   "kind": "phase", "layout": "flow"},
    {"id": "search", "label": "搜索",   "kind": "phase", "layout": "lanes"},
    {"id": "L1", "parent": "search", "label": "谱系1·精度", "kind": "lane", "layout": "generations"},
    {"id": "L2", "parent": "search", "label": "谱系2·时延", "kind": "lane", "layout": "generations", "collapsed": true},
    {"id": "final",  "label": "收尾",   "kind": "phase", "layout": "flow"}
  ],
  "nodes": [
    {"id": "views", "group": "prep", "kind": "step", "name": "数据视图", "state": "done", "metrics": [], "ref": {"name": "views_build"}},
    {"id": "c0007", "group": "L1", "kind": "candidate", "gen": 2, "name": "...", "summary": "...",
     "state": "running", "outcome": null, "quality": 0.7, "badges": ["精度"], "metrics": [], "stage": {}, "activity": "...",
     "ref": {"meta": {"cand": "c0007"}}}
  ],
  "edges": [
    {"from": "calib", "to": "plan", "kind": "flow"},
    {"from": "c0003", "to": "c0007", "kind": "parent"},
    {"from": "c0005", "to": "c0007", "kind": "ref"}
  ],
  "best": "c0005", "focus": "c0007"
}}
```

**原子与封闭词表**：

| 原子 | 关键字段 | 封闭词表（决定样式） |
|---|---|---|
| 分组 `group` | `id, label, kind, parent?, layout, collapsed?` | `kind`：`phase` / `lane` / `cluster`。`layout`：`flow`（按边从左到右排成流程）/ `generations`（按 `gen` 分列）/ `lanes`（子分组上下排成泳道）/ `grid`（无边的卡片网格） |
| 节点 `node` | 沿用现有 lineage 节点的全部字段（`name, summary, state, outcome, quality, badges, metrics, stage, activity, ref`），另加 `group, kind` | `kind`：`step` / `candidate` / `gate`（决策门）/ `start` / `end` / `summary`（折叠后的汇总节点，由基座生成） |
| 边 `edge` | `from, to, kind, label?` | `kind`：`flow` / `parent` / `ref` / `loop` / `on_error` / `spawn`（产生新谱系）/ `merge` |

**规则**：
- 顶层分组按数组顺序排列；分组可以嵌套，每个分组用自己的布局；允许跨分组的边。
- `collapsed: true` 或节点超过上限时，基座把这个分组折叠成一个 `summary` 节点，显示各状态的计数。点击就地展开，展开状态记在地址栏里。这样就不必再对节点抽样（现在超过 240 个节点就不显示卡片）。
- 方法不提供坐标、颜色、形状。

**向后兼容**：基座把 `steps` 和 `lineage` 自动转换为等价的 `graph`（steps 转成一个 `flow` 分组；lineage 转成一个 `lanes` 分组，下面每条谱系一个 `generations` 子分组）。现有 6 个方法一行不改。

### 1.4 布局怎么实现
- 现在的约束：渲染在 Python 端完成，网页和导出共用一套；没有引入布局库。
- **已定：自己实现四个受限布局**：`flow` 用分层布局（DAG 的简化版 Sugiyama，回边单独画）；`generations` 复用现有 lineage 的排版；`lanes` 和 `grid` 是简单的堆叠。不支持任意图的通用布局，复杂度可控。
- 不采用：Python 布局库（如 grandalf）或前端 elkjs / dagre（后者会打破“网页和导出共用一套 Python 渲染”这条已定原则）。

### 1.5 节点页（随画布一起改）
节点页现在是固定版式。增加两样：
- **节点作用域的面板**（见第四节）：方法可以给某个节点推几张小图，例如“这个候选在各视图上的 z 分数”。
- **附件区**（见第三节）：节点下所有任务交付的图片和表格，自动汇总显示。

---

## 二、图型目录（现有 + 通用能力 + 扩展 + 新增）

### 2.1 现有的 13 种
| 类型 | 状态 |
|---|---|
| `progress` `scatter` `bars` `stats` `table` `markdown` `stems` `lineage` `steps` | 已实现并有形状校验 |
| `grouped` `tradeoff` `deviation` `slope` | **渲染器已有，但校验只查外层信封，文档写的却是“没有渲染器”**。需要补形状校验和渲染测试，并更新文档 |

### 2.2 先补的通用能力（对所有图生效，比新增图型更划算）
| 能力 | 说明 | 用在哪 |
|---|---|---|
| 分组着色 `series/group` | `scatter`、`bars` 支持按类别分组着色和图例 | 按谱系、方向、改动类别给散点着色 |
| 参考线和区域 | 任意 `y = a·x + b`（如 y=x）、水平 / 竖直阈值线、阴影区间 | 预测器的“预测值 vs 真实值”、判定线 |
| 误差棒 / 置信带 | 点和柱上的误差棒；折线的置信带 | seed 的波动、σ |
| 对数坐标 | `kind: log` | 时延、参数量、损失 |
| 标注 | 给某个点或区间加文字 | 标出拐点、最优点 |
| **分面（小多图）** | 同一张图按某个字段拆成多张小图并排，共用坐标轴 | 每个视图一张学习曲线；每个任务一张散点图 |
| 控件切换 `tools` | 契约里已经定义了，但还没实现。用于切换指标 / 视图 / 系列 | 用一张图切换看不同视图 |

### 2.3 现有类型的扩展
| 类型 | 扩展 |
|---|---|
| `scatter` | 分组着色、参考线、点的大小编码第三个指标、误差棒 |
| `progress` | 多系列置信带、对数纵轴、分面 |
| `table` | 单元格按数值着色（简易热力图）、迷你折线、条件格式 |
| `bars` | 堆叠、误差棒 |

### 2.4 新增图型（按优先级）
| 优先级 | 类型 | 一句话 | 用途举例 |
|---|---|---|---|
| **P0（Atlas 需要）** | `heatmap` | 矩阵着色：行 × 列 → 数值，可按聚类或数值排序，可标数字 | 结构 × 视图矩阵、视图两两相似度、排名一致性矩阵、混淆矩阵 |
| **P0** | `distribution` | 一个或多个分组的分布，`mode` 取 `hist` / `box` / `violin` / `ecdf` | 各视图上的轴分布、seed 噪声分布、误差分布 |
| P1（第 3 批） | `image` / `gallery` | 显示一张或多张图片附件（第三节） | 未进入封闭集合的特殊图 |
| P1（预测器 / proxy 路线） | `calibration` | 预测值 vs 真实值，带 y=x 线，并自动标注 Kendall τ / Spearman ρ | 预测器和 proxy 的评估（核心） |
| P1 | `bump` | 多个对象在多个条件下的排名变化（`slope` 的多列版本） | 结构排名随视图、随保真度的变化 |
| P1 | `funnel` | 逐级筛选的漏斗 | 提案 → 通过检查 → 初筛 → 全评 → 前沿 → 完整训练 |
| P1 | `curves` | 多条学习曲线叠加，带置信带，可分面 | 同一结构在各视图上的曲线；不同保真度的曲线 |
| P2 | `parallel` | 平行坐标 | 多指标、多视图同时比较（pages.md 规定不进默认页，可以放在图表页） |
| P2 | `timeline` | 资源占用的时间线（甘特图） | GPU 利用率、作业排队情况（pages.md 规定不进默认页） |
| P2 | `treemap` | 层级占比 | 算力花在了哪些谱系、哪些阶段 |
| P2 | `embedding` | 二维投影散点（就是带分组着色的 `scatter`，可以不单独建类型） | 结构表示的聚类 |
| P2 | `sankey` | 流向 | 候选在谱系之间的迁移与借鉴 |

**每新增一种图型都必须同时交付四样东西**：形状 schema 与校验、Python 渲染器、渲染测试（含故意造错的样例）、文档（`panel-contract.md` 第四节）。`grouped` 等 4 种现在的状况，就是缺了后三样中的两样。

---

## 三、Agent 交付的图片：做成接口，但分两层

### 3.1 先区分两类东西
| | 结构化图表 | 图片 / 附件 |
|---|---|---|
| 谁画的 | 基座按数据画 | Agent 或脚本自己画（matplotlib 等） |
| 样式 | 统一、封闭 | 各不相同 |
| 能否作为判断依据 | 能（数据可以核算） | **不能**，只能作为证据和工作痕迹 |
| 放在哪 | 图表页、总览、画布 | 任务页、节点页的附件区；被方法“提升”后才进图表页 |

这样，“图表固定、按预期显示”的原则可以保持不变，同时 Agent 的工作痕迹也都能看到。

### 3.2 第一层：带类型的交付件，自动预览（不经过 publish）
`Task.deliverables` 从字符串列表扩展为可以带类型（旧写法照样有效）：
```python
deliverables=["hypothesis.json",
              {"path": "plots/axis_hist.png", "kind": "image", "caption": "各候选轴的分布"},
              {"path": "evidence.csv", "kind": "table"}]
```
另外，Agent 也可以在任务目录写一份 `media.json`，列出额外的图片和说明，不需要方法事先声明。

基座按 `kind` 自动预览：
| kind | 预览方式 |
|---|---|
| `image`（png / jpg / webp / svg） | 缩略图，点开看大图 |
| `table`（csv / parquet / jsonl） | 前 200 行，可以排序 |
| `json` | 折叠树 + 原文 |
| `markdown` | 排版显示（沿用现有的 markdown-it 和 DOMPurify） |
| 其他 | 现在的文本 / 下载方式 |

显示位置：任务页的“交付件”；节点页的附件区（汇总该节点下所有任务的附件）。**完全不需要方法写面板代码**，Agent 只要交付文件，就能看到它的工作痕迹。

### 3.3 第二层：`image` 面板，经由 publish 提升
方法认为某张图值得放进图表页时，在 `ctx.publish` 中推一个 `image` 面板：
```json
{"id": "views-hist", "type": "image", "title": "候选轴分布（data_analyst 绘制）",
 "data": {"src": {"task": "t-0012", "path": "plots/axis_hist.png"}, "alt": "..."}}
```
- 只允许引用任务目录或运行目录内的文件，不能写 URL，也不能是任意路径。
- 也可以组成 `gallery`（多张图片）。
- 图表页上加“附图”标识，与基座画的图表在视觉上区分开。

### 3.4 安全与体积
- 格式白名单；单个文件 ≤ 5 MB（可配置）；路径必须在运行目录内（防止路径穿越）。
- **SVG 一律通过 `<img src>` 加载**（这种方式不会执行其中的脚本），并加上 `Content-Security-Policy` 响应头；不要把 SVG 内联进页面。现在禁止 `<img>` 的是 markdown 排版器（防止加载外部资源），这里的图片来自自己的接口，两者不冲突。
- 离线归档时把图片以 base64 内嵌，总量上限 20 MB；超过的用占位图并注明。

### 3.5 和已定原则的关系
发起人 2026-12-09 定过：“图型集合封闭、方法只推数据”。`image` 面板是一个**有意开的口子**，可能被用来绕开封闭集合（用 matplotlib 画一张本该由基座画的图）。约束办法：附图有单独的标识和位置；Atlas 等内置方法的关键结论只用结构化图表表达。**已定：开这个口子**（决策 V3），上述约束写进 `panel-contract.md`。

---

## 四、底层：面板的位置与作用域

现在面板去哪一页是**按类型写死的**（`pages.md` 第三节）。建议在信封里增加两个可选键，不写就保持现在的行为：

| 键 | 取值 | 作用 |
|---|---|---|
| `place` | `overview` / `charts` / `tables` / `attachments` | 覆盖按类型的默认摆放位置 |
| `order` | 整数 | 同一位置内的先后顺序 |

**节点作用域的面板**单独提供一个接口，避免整张 `views.json` 膨胀（几百个节点每个几张小图，会超出 `/api/run` 的 1.5 MB 上限）：
```python
ctx.publish_node(node_id, panels)   # 只替换这个节点的面板，写到 views/nodes/<id>.json；节点页打开时再加载
```
这个接口与领域无关，符合 Grove 基座的边界。

---

## 五、实施批次与验收

| 批次 | 内容 | 解锁什么 | 与 Atlas 的关系 |
|---|---|---|---|
| 第 1 批 | `heatmap`、`distribution`；`grouped / tradeoff / deviation / slope` 补形状校验、渲染测试、文档；`scatter` 分组着色；`scatter` / `bars` 参考线；带类型的交付件自动预览（3.2，含 `media.json`） | Atlas 的数据切分证据、结构 × 视图矩阵；Agent 的工作痕迹可见 | **先于 Atlas** |
| 第 2 批 | `graph` 画布（四种受限布局 + 折叠 + steps/lineage 兼容转换）；`ctx.publish_node` 与节点页附件区；`place` / `order` | Atlas 的“流程 + 谱系”画布；每个候选的节点页有自己的小图 | **与 Atlas 并行**（Atlas 先用过渡写法） |
| 第 3 批 | `image` / `gallery` 面板；P1 图型（`calibration`、`bump`、`funnel`、`curves`）；误差棒 / 置信带、对数坐标、标注、分面；`tools` 控件切换；`table` 单元格着色 | 预测器和 proxy 研究阶段需要的图 | Atlas 之后 |
| 第 4 批 | P2 图型 | 按需 | — |

### 5.1 每一批的通用验收标准
1. **四件套**：每个新图型 / 新能力都有形状 schema 与校验（推送时拦下坏数据并给出可读错误）、Python 渲染器、渲染测试（含正常样例和故意造错的样例）、文档（`panel-contract.md` 第四节；涉及摆放的更新 `pages.md`）。
2. **向后兼容**：现有方法（`examples/` 下全部示例）一行不改，页面显示与改动前一致（`steps` / `lineage` 经 `graph` 转换后视觉等价，可用快照对比）。
3. **边界**：`tests/test_architecture_boundaries.py` 通过；基座中不出现领域或算法词汇（新图型、新字段的命名要通用，例如用 `candidate` 而不是 `arch`）。
4. **性能**：`/api/run` 仍 ≤ 1.5 MB gzip；单面板点数上限沿用 2000；节点面板走 `views/nodes/<id>.json` 按需加载；500 个节点的 `graph` 渲染时间不超过现在 240 节点 lineage 的 2 倍。
5. **安全**（涉及图片的批次）：格式白名单、≤ 5 MB、路径限定在运行目录内（含路径穿越测试）、SVG 只经 `<img src>` 加载并带 CSP 头；离线归档内嵌总量 ≤ 20 MB。
6. **导出一致**：网页与离线导出用同一套 Python 渲染，新图型在导出中同样可见。

### 5.2 各批次的完成判据
- 第 1 批：用 Atlas 第 4.6 节和第 5 节列出的面板写一个合成样例 run，所有面板在图表页正确显示；任务页能预览 PNG / SVG / CSV / JSON 交付件。
- 第 2 批：用 Atlas 第 8.1 节的分组结构写一个合成样例（准备 flow → 4 条谱系 lanes，其中 1 条折叠 → 收尾 flow，含 `ref` / `loop` / `spawn` 边），画布正确；节点页显示 `publish_node` 推送的小图和附件区。
- 第 3、4 批：每个图型有示例和渲染测试，文档更新。
