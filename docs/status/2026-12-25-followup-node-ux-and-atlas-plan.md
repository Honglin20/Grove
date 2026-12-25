# 后续工单与多子代理协作开发计划：两级节点检视体系 + Atlas 方法与 Web 可视化补齐

- **编制日期**：2026-12-25
- **当前基线分支**：`feat/base-resilience-and-ux`（已完成 `WP-A` ~ `WP-F` 与终审代码质量收口）
- **外部需求来源**：[`origin/docs/atlas-viz-requirements`](https://github.com/Honglin20/Grove/tree/docs/atlas-viz-requirements)（提交 `f495fb6`）
  - `docs/architecture/2026-12-24-atlas-method.md`（Atlas 方法需求与第 13.1 节验收标准）
  - `docs/architecture/2026-12-24-web-viz-gaps.md`（Web 可视化缺口、决策 V1–V7 与第五节分批验收）
  - `docs/status/2026-12-24-atlas-viz-work-order.md`（原工单顺序与边界约束）
- **核心约束**：严格遵守零领域词边界（`tests/test_architecture_boundaries.py`）、单向分层（`tests/test_architecture_layers.py`）、网页与离线导出共用 Python 渲染、只读 Web 层、Ruff/ESLint 规模上限与独立盲验机制。
- **跨 Session 自包含说明**：本文件已包含新 Session 冷启动所需的全部命令、线框图、路由/API/安全契约、量化验收红线、波次文件写权矩阵与标准 Subagent 派发模板，无需依赖旧会话上下文。

---

## 零、新 Session 冷启动起手式（Step 0）

在新的会话中接手本工单时，依次执行以下命令将环境与需求原件对齐到工作树：

```bash
# 1. 拉取远端并确认位于本分支（或从已合并后的 main 切新分支）
git fetch origin
git checkout feat/base-resilience-and-ux

# 2. 合入 Atlas 与 Web 可视化需求文档原件（提交 f495fb6，纯 docs 变更）
git merge --no-ff origin/docs/atlas-viz-requirements -m "docs: merge atlas-viz requirements baseline (f495fb6)"

# 3. 验证三份需求原件已就位
ls -l docs/architecture/2026-12-24-atlas-method.md \
      docs/architecture/2026-12-24-web-viz-gaps.md \
      docs/status/2026-12-24-atlas-viz-work-order.md

# 4. 跑一次基线门禁确认起点全绿
/home/antigravity/.venv-grove/bin/pytest tests/test_architecture_layers.py tests/test_architecture_boundaries.py -q
/home/antigravity/.venv-grove/bin/ruff check src tests tools methods
npm run lint
```

> **提示**：如当前机器的 Python 虚拟环境不在 `/home/antigravity/.venv-grove/bin/`，先激活本机对应的 venv（要求 Python ≥ 3.11 且已安装 `pytest`、`ruff`、可选 `playwright`）。合入需求后，先通读 `docs/status/2026-12-24-atlas-viz-work-order.md` 与 `docs/architecture/2026-12-24-web-viz-gaps.md` 第五节，再按本文第三节波次启动开发与盲验。

---

## 一、背景与需求总览（两条并行主线）

### 主线 1：两级节点检视体系与零跳转一页全展开详情（`WP-N1` ~ `WP-N3`）

用户明确更正了先前“直接打开整页替换滑出面板”的交互，确立更高效、信息密度更高的**两级节点检视架构**：

```text
一级（#/run/<run_id>/process?inspect=<node_id> 右侧滑出总览抽屉，不离开画布）
┌────────────────────────────────────────────┐
│ [状态] 通道减半深度可分离               [×] │
│ 高层摘要：替换 3x3 卷积为深度可分离，减半延迟 │
│ 指标对比：latency 0.65ms (-51.9%) · acc 99.1%│
│ 最终交付件直链：                            │
│   [code] model/__init__.py (+42 -15) [看改动]│
│   [doc]  report.md         (2.4 KB)  [预览] │
│ 步骤：●提出 → ●实现 → ●评估 → ●训练         │
│ [       查看完整步骤与交付明细 →          ] │
└────────────────────────────────────────────┘
                    │ 点击进入
                    ▼
二级（#/run/<run_id>/node/<node_id> 零跳转全展开详情页，左上角 ← 返回）
┌────────────────────────────────────────────────────────────────────┐
│ ← 返回  |  通道减半深度可分离                         [● 已完成]    │
│────────────────────────────────────────────────────────────────────│
│ 汇总与最终交付件：指标表（含较基线%） | 实时/最终训练折线图 | 交付链接 │
│────────────────────────────────────────────────────────────────────│
│ ▼ Step 1 · 提出方案（architect · 12s）                              │
│   交付件：[proposal.json]  [plots/axis_hist.png 内嵌缩略图·点开放大] │
│   [ 交付摘要 | 代理对话 | 派发工单 ]（原位切换，零跳转 URL）          │
│ ▼ Step 2 · 实现方案（coder · 48s）                                  │
│   交付件：[model/__init__.py +42 -15] [impl.json]                   │
│   [ 交付摘要 | 代理对话 | 派发工单 | 代码改动 ]（含 dispatch 切换）   │
│ ▼ Step 3 · 评估与训练（script · 1m15s）                             │
│   无 stdout 脚本 → 直接展示命令摘要 + 退出码/耗时 + output.json 键值表 │
│   有流式输出脚本 → 实时折线图 + 日志摘要/展开                         │
└────────────────────────────────────────────────────────────────────┘
```

#### 1.1 路由与历史栈契约
- **一级抽屉**：`#/run/<run_id>/process?inspect=<node_id>`
  - 停留在流程图画布（`process` 页），右侧滑出 `#inspector`（恢复并升级 `f4a9f1c^1:src/grove/web/static/js/32-inspector.js`）；
  - 画布保持平移/缩放位置；按 `Esc` 或点击关闭按钮仅移除 `inspect` 查询参数并收起抽屉。
- **二级详情**：`#/run/<run_id>/node/<node_id>`
  - 左上角保留 **`← 返回`**（返回流程图并保留此前滚屏/抽屉上下文）；
  - 页面内所有步骤卡片的 Tab 切换、文件预览、图片灯箱、`dispatch` 次序切换均在当前节点页原位完成，**绝不跳转** `#/run/<run_id>/task/<task_id>`（旧直达任务页链接仍保持兼容可用）。

#### 1.2 后端、媒体安全与 UI 契约
- **带类型交付件与 `media.json` 自动扫描**：
  - `Task.deliverables` 兼容既有纯字符串路径与带类型字典 `{"path": "<rel>", "kind": "code" | "doc" | "image" | "data", "label": "<可选展示名>"}`；
  - 后端自动扫描任务目录下的 `media.json`（及符合扩展名白名单 `.png` / `.jpg` / `.jpeg` / `.webp` / `.svg` 的受控交付图），与 `WP-V1` 共用同一份校验与清单结构。
- **只读受限媒体接口 `/api/task-media`**：
  - 路径：`GET /api/task-media?run_id=<id>&task_id=<id>&path=<rel_path>`（可选 `project=<pid>`）；
  - 安全校验：严格要求 `path` 位于该 `run_dir` 内、拒绝 `..` / 绝对路径 / 外部 URL / 符号链接越界、单图 `<= 5 MB`；
  - 响应头：SVG **一律**经 `<img src>` 加载（严禁内联 `<svg>` 注入 DOM），并强制返回：
    - `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'`
    - `X-Content-Type-Options: nosniff`
- **Agent 步骤卡原位分段阅读器**：
  - 固定四段（按实际拥有的数据动态显示）：**`[交付摘要 | 代理对话 | 派发工单 | 代码改动]`**；
  - 支持多 `dispatch` 切换胶囊（例如 `#1 / #2`）；
  - 惰性拉取 `/api/agent-transcript` 与 `/api/task`，前端按 `${runKey}|${taskId}|${dispatch}` 缓存避免重复请求；离线归档 HTML 内嵌全部文本与图片（总包上限 `<= 20 MB`）。
- **无文本流（0-stdout）脚本步骤直观化**：
  - 当脚本任务的 `job.log` 与 `execution.log` 均无有效业务文本输出，但存在非空 `output.json` 时，步骤卡片直接展示「执行命令摘要 + 退出码/耗时 + `output.json` 结构化键值表」，彻底消除点开空白日志框的无效交互；
  - 有流式输出的评测/训练脚本直接展示实时折线图 + 日志摘要/展开入口。
- **已在本轮 `WP-F` + 终审收口先行落地的三项前置修复**：
  1. Diff 页标题栏右上角 `完整文件` 按钮原位切换为 `← 返回差异`（并移除左侧冗余工具条与死 CSS，恢复 `.full-file` 内边距，跳过全文模式下无谓的 hunk 高亮）；
  2. `_experiment_runner.py` / `methods/evoresearch/experiment.py` 改为 `os.read(fd, 4096)` 实时字节块双写（兼容 `\r` 进度条，异常时 `kill()` 防子进程/管道泄漏）；
  3. Web 层统一导出并使用单次安全 `stat()` 的 `grove.web.joblog.execution_log_fallback`，在 `job.log` 为 0 字节时自动回退至最新的非空 `run-*/execution.log`。

### 主线 2：Atlas 方法与 Web 可视化补齐（合入 `origin/docs/atlas-viz-requirements`）

保留决策 **V1–V7** 与 Atlas 原文档所有硬约束，按批次推进：

| 工作包 | 内容概要 | 依赖 |
|---|---|---|
| **`WP-V1`**（第 1 批） | `heatmap`、`distribution` 完整四件套（schema/校验/渲染/测试/文档）；为已有渲染器的 `grouped` / `tradeoff` / `deviation` / `slope` 补齐形状校验、渲染测试与文档；`scatter` 分组着色；`scatter` / `bars` 参考线与区域；**带类型交付件 `deliverables` + `media.json` 自动预览**（与 `WP-N2` 共用底座） | 先于 Atlas |
| **`WP-V2`**（第 2 批） | 原子画布 `graph` 类型（Python 自研四种受限布局 `flow` / `generations` / `lanes` / `grid` + 分组折叠 `summary` 节点 + `steps`/`lineage` 自动等价转换）；面板 `place` / `order` 覆盖键；`ctx.publish_node(node_id, panels)` 写入 `views/nodes/<id>.json` 按需加载 | 与 Atlas 并行 |
| **`WP-AT1`**（Atlas 阶段 A+B） | `methods/atlas/` 目录骨架；阶段 A 工程适配（`surveyor` + `atlas_harness/adapter.py` + `contract_check` A1–A10，一致性对照相对差 ≤ 15%）；阶段 B 证据驱动数据视图（4 类候选轴、`group_ids` 全局哈希分桶防泄漏、`views_build` E1–E8 证据、不挂起兜底切分） | 依赖 `WP-V1` |
| **`WP-AT2`**（Atlas 阶段 C+D） | 阶段 C 标定与 Kendall τ 冗余视图剪枝；阶段 D 多谱系并行搜索（独立复制改写 evotrias 模块，不跨方法继承；方向得分、候选生命周期、预算终止） | 依赖 `WP-AT1` |
| **`WP-AT3`**（Atlas 阶段 E + 示例） | 阶段 E 筛选 Y 个结构完整训练 + `examples/atlas-synthetic/` 分钟级 CPU 合成回归示例（端到端跑完 A–E）；先用 `lineage` 过渡，`WP-V2` 合入后切换为 `graph` 画布与 `publish_node` | 依赖 `WP-AT2` |
| **`WP-V3`**（第 3 批） | `image` / `gallery` 面板（仅限运行目录内文件、CSP 头、`<img>` 加载、单图 ≤ 5MB、离线归档 ≤ 20MB、独立“附图”标识）；P1 图型（`calibration`、`bump`、`funnel`、`curves`）；误差棒/置信带、对数坐标、标注、分面、`tools` 控件、`table` 着色 | 依赖 `WP-AT3` |
| **`WP-V4`**（第 4 批） | P2 图型（`parallel`、`timeline`、`treemap`、`sankey`）按需推进 | 依赖 `WP-V3` |

---

## 二、量化验收标准（`AC-N*` / `AC-V*` / `AC-AT*`）

### 2.1 两级节点检视与零跳转详情页（`WP-N1` ~ `WP-N3`）

| 编号 | 验收条目 | 验证方式 | 通过红线 |
|---|---|---|---|
| `AC-N1` | 流程图点击节点滑出右侧总览抽屉 | Playwright 点击 `lineage` / `steps` 节点 | 抽屉平滑滑出且停留在 `/process?inspect=<id>`；含高层语义总结、指标对比表、最终交付文件直链（点开直接看 Diff/全文）、步骤胶囊条与 `查看完整步骤与交付明细 →` 按钮；Esc/关闭按钮恢复原位且不丢画布缩放 |
| `AC-N2` | 一页全展开节点详情页零跳转查阅步骤 | Playwright 打开 `#/run/<id>/node/<id>` | 左上角 `← 返回` 可用；每个步骤以展开卡片顺序排列；Agent 步骤卡内直接切读 `交付摘要 / 代理对话 / 派发工单 / 代码改动` 与不同 `dispatch`，全程 `location.hash` 不跳转到 `/task/<id>` |
| `AC-N3` | 图片交付件直接内嵌展示 + 无输出脚本直观化 | 单测 + 安全测试 + Playwright | `.png/.jpg/.webp/.svg` 与 `media.json` 直接内嵌展示且点开放大，SVG 经 `<img src>` + CSP 加载、越界路径/符号链接 100% 403/404；纯 JSON 无 stdout 脚本显示命令/耗时/`output.json` 键值表而非空白日志框 |
| `AC-N4` | 视觉几何与离线归档一致 | Playwright 三视口双主题 + 离线导出校验 | `1100/1280/1600` × 浅/深主题 0 重叠、0 漏提示截断、0 JS 异常；归档 HTML 可独立展示图片与文字交付件（≤ 20MB） |

### 2.2 Web 可视化补齐（`WP-V1` ~ `WP-V4`）

| 编号 | 验收条目 | 验证方式 | 通过红线 |
|---|---|---|---|
| `AC-V1` | 四件套齐全且现有方法零修改兼容 | 校验器/渲染器单测 + `examples/` 全回归 | `heatmap`、`distribution`、`grouped`、`tradeoff`、`deviation`、`slope` 全部具备 schema 校验、渲染器、正反例测试与文档；现有 6 个方法渲染无回归 |
| `AC-V2` | `graph` 原子画布与 `publish_node` 达标 | 合成多分组样例 + 500 节点压测 | 准备 `flow` → 4 条谱系 `lanes`（1 条折叠为 `summary`）→ 收尾 `flow` 正确绘制；500 节点渲染耗时 ≤ 原 240 节点 `lineage` 的 2 倍；`/api/run` 仍 ≤ 1.5MB gzip |
| `AC-V3` | 图片安全与 CSP 约束 | 安全渗透单测 + 归档体积测试 | 拒绝外部 URL 与 `../` 越界；单图 > 5MB 拒收或降级占位；SVG 响应带 `Content-Security-Policy` 与 `X-Content-Type-Options: nosniff` 且零内联 `<svg>` 注入 |

### 2.3 Atlas 方法（`WP-AT1` ~ `WP-AT3`）

| 编号 | 验收条目 | 验证方式 | 通过红线 |
|---|---|---|---|
| `AC-AT1` | 阶段 A–E 完整自治且符合纯插件边界 | AST 边界测试 + 单元/集成测试 | `methods/atlas/` 仅 import 标准库与 `grove.api`，零跨方法继承；`contract_check` A1–A10 全验且 loss 一致性相对差 ≤ 15% |
| `AC-AT2` | 全局分桶零泄漏与视图定稿不挂起 | 合成数据集泄漏测试 + 边界场景测试 | 同一 `group_id` 只落在唯一桶（train/val/test）；与原始测试集哈希交集为空；无合格切分时按 4.5 节自动兜底不挂起 |
| `AC-AT3` | CPU 合成回归端到端通过 | `examples/atlas-synthetic/` 实跑 | 数分钟内完成 A–E 全流程并输出全部结构化面板、最终报告与合规 `views.json` |

---

## 三、多子代理（Subagent）开发与独立盲验编排方案

### 3.1 四角色拓扑（严禁开发代理自验）

| 角色 | 权限 / 工具 | 职责边界 |
|---|---|---|
| **Orchestrator（总协调）** | 全权限，不直接写大段业务代码 | 维护分支/波次 DAG、分配**互不重叠的文件写权**、汇总验收报告、决定返工或合并 |
| **Dev Subagent（领域开发代理）** | 仅允许修改分配的文件清单 | 按 TDD 红→绿→重构实现目标工作包，遵守文件 ≤500 行 / 函数 ≤60 行 / 参数 ≤6 与零领域词红线，提交前自跑本包定向单测与静态检查 |
| **Independent Acceptance Subagent（独立盲验代理）** | 只读仓库 + `/tmp` 独立探针脚本 | **绝不信任开发自述**：逐条核查 `AC-*` 源码断言、单独运行测试、编写独立边界/越界探针，产出 `docs/status/acceptance/YYYY-MM-DD-<wp>-round-N.md` |
| **Playwright Visual Auditor（浏览器视觉验收代理）** | 仅运行 Playwright 截图与 DOM 几何脚本 | 对浅/深双主题 × `1100/1280/1600` 视口做全页面扫描与截图复核 |

### 3.2 并行波次 DAG 与无冲突文件所有权表

```mermaid
flowchart LR
  W1A["Wave 1A: Dev-Media<br/>WP-V1 带类型交付件 + media.json + /api/task-media"] --> W2A["Wave 2A: Dev-NodeUX<br/>WP-N1 滑出抽屉 + WP-N2 一页全展开详情"]
  W1B["Wave 1B: Dev-Plot-V1<br/>WP-V1 heatmap/distribution + 4比较图校验 + scatter着色/参考线"] --> W2B["Wave 2B: Dev-Atlas-AB<br/>WP-AT1 阶段A/B + 合成数据"]
  W1B --> W2C["Wave 2C: Dev-Graph-V2<br/>WP-V2 graph四布局 + publish_node + place/order"]
  W2A --> W3A["Wave 3A: Visual Auditor + Accept-1<br/>WP-N1/N2/N3 + WP-V1 独立盲验"]
  W2B --> W3B["Wave 3B: Dev-Atlas-CDE<br/>WP-AT2/AT3 阶段C-E + examples/atlas-synthetic"]
  W2C --> W3B
  W3B --> W4["Wave 4: Accept-2 + Dev-Viz-V3<br/>WP-V2/Atlas 独立盲验 -> WP-V3 image面板与P1图型"]
```

| 波次 | 子代理 | 独占写入目录 / 文件（零重叠） | 并行安全性 |
|---|---|---|---|
| Wave 1A | `Dev-Media` | `src/grove/api.py`（仅 deliverables 类型）、`src/grove/web/files.py`、`src/grove/web/server.py`（`/api/task-media` 安全接口）、`tests/test_deliverables_media.py` | 与 1B 无重叠 |
| Wave 1B | `Dev-Plot-V1` | `src/grove/plot/**`、`tests/test_plot_panels.py`、`docs/web/panel-contract.md` | 与 1A 无重叠 |
| Wave 2A | `Dev-NodeUX` | `src/grove/web/static/js/{22-process,30-detail,32-inspector,32-page,33-reading,35-diff}.js`、`src/grove/web/static/styles.css`、`tests/front_end/page.test.js` | 依赖 1A 完成后独占前端 |
| Wave 2B | `Dev-Atlas-AB` | `methods/atlas/**`、`examples/atlas-synthetic/**`、`tests/methods/test_atlas.py` | 与 2A/2C 零重叠 |
| Wave 2C | `Dev-Graph-V2` | `src/grove/plot/charts/_graph*.py`、`src/grove/web/canvas.py`、`src/grove/web/node_panels.py`、`tests/test_graph_canvas.py` | 与 2A/2B 零重叠 |
| Wave 3/4 | `Accept-*` / `Visual Auditor` | 仅写 `docs/status/acceptance/*.md` 与 `/tmp` 探针 | 全只读验证，无源码竞争 |

### 3.3 三步独立验收闭环协议（每包必执行）
1. **读断言**：验收代理逐条定位该 `AC-*` 对应的测试文件与行号，核查断言是否真实覆盖边界条件而非“只测 happy path”。
2. **独跑测试 + 独立探针**：串行重跑对应 `pytest` / `node --test` / `ruff` / `eslint`，并在 `/tmp/grove-review/probe-<wp>/` 编写至少 1 个反例/越界探针（如图片 `../` 与符号链接越界、坏 schema 推送、同一 `group_id` 跨桶检查、0 字节日志回退、SVG 碰撞检查）。
3. **落盘裁决**：生成 `docs/status/acceptance/YYYY-MM-DD-<wp>-round-N.md`（每条结论必须为 `通过` / `退回` / `阻塞` 并附命令行证据）；存在任意 `退回` 时仅回派原 `Dev Subagent` 定点修复并进入 `round-(N+1)`，直至 100% 清零方可由 `Orchestrator` 合并。

---

## 四、可直接复制派发的 Subagent Prompt 模板

### 4.1 `Dev Subagent` 标准派发模板
```text
你是 Grove 仓库的 <角色名，如 Dev-Media / Dev-NodeUX / Dev-Plot-V1 / Dev-Atlas-AB>。
任务：按 docs/status/2026-12-25-followup-node-ux-and-atlas-plan.md 完成工作包 <WP-XX>。

严格约束：
1. 仅允许修改以下文件/目录：<从 3.2 节表复制独占写权清单>，严禁触碰清单外文件。
2. 遵循零领域词边界（src/grove 禁出现方法名与 ML/硬件词）、单向分层（spec -> api -> runtime -> {host,plot} -> web），方法仅 import 标准库与 grove.api。
3. 软件设计红线：Python Ruff C901≤15/PLR0911≤8/PLR0912≤15/PLR0915≤60，JS ESLint 文件≤500 行/函数≤60 行/复杂度≤15；新助手参数≤6。
4. TDD 流程：先补边界失败测试 → 实现最小干净代码 → 跑定向 pytest / node --test / ruff / npm run lint 全绿。
5. 交付汇报：列出改动文件、关键符号、对应 AC-* 覆盖测试行号与命令实测输出；不要自行宣称最终验收通过。
```

### 4.2 `Independent Acceptance Subagent` 盲验模板
```text
你是 Grove 的独立盲验代理（禁止修改任何业务源码与已有测试）。
目标：对工作包 <WP-XX> 的第 <N> 轮交付逐条核验验收标准 <AC-列表>。

必做三步：
1. 读断言：逐条读取相关实现与测试行号，核查是否真覆盖失败路径、越界路径与契约边界（而非仅 happy path）。
2. 独跑测试 + 反例探针：亲自执行 pytest / node --test / ruff / npm run lint；在 /tmp/grove-review/probe-<wp>/ 编写至少 1 个独立反例探针脚本并运行取证。
3. 落盘裁决：写入 docs/status/acceptance/YYYY-MM-DD-<wp>-round-<N>.md，每条 AC 明确给出「通过 / 退回 / 阻塞」+ 源码行号 + 命令行原始输出摘要。有任何「退回」项时给出可复现最小步骤，供 Orchestrator 定点回派。
```

### 4.3 `Playwright Visual Auditor` 视觉与几何审计模板
```text
你是 Grove 的 Playwright 视觉验收代理（禁止修改业务源码）。
目标：对工作包 <WP-N1/N2/N3 或相关页面> 在 Light/Dark 双主题 × 1100 / 1280 / 1600 三视口下进行端到端截图与 DOM 几何审计。

检查清单：
1. 一级右侧滑出抽屉（/process?inspect=<id>）与二级一页全展开详情页（/node/<id>）的开关、返回、Tab 原位切换（确保 URL 不跳 /task/<id>）、Esc 恢复。
2. 0 控制台错误、0 未捕获异常、0 横向溢出、0 文本重叠、0 漏提示截断、控件最小热区 ≥24px。
3. 0-stdout 纯 JSON 脚本卡片不出现空白日志框，而是显示命令摘要 + 耗时 + output.json 键值表。
4. 图片交付件通过 <img src> 加载，无内联 <svg> 注入。
5. 产出裁决记录 docs/status/acceptance/YYYY-MM-DD-<wp>-visual-round-<N>.md 及关键视口截图路径。
```
