# Grove 基座 UX / 节点穿透 / 自适应可视化 独立盲验报告（Round 1）

- **验收日期**：2026-12-25
- **验收角色**：`Accept-Base-UX-Viz`（只读独立盲验，未修改 `src/`、`methods/`、`examples/`、`tests/` 任何文件）
- **参考规范**：
  - `docs/status/2026-12-25-followup-node-ux-and-atlas-plan.md`
  - `docs/web/pages.md`
  - `docs/web/panel-contract.md`
- **探针目录**：`/tmp/grove-review/probe-base/probe_all.py`（使用 `/home/antigravity/.venv-grove/bin/python`）
- **总体结论**：**`退回`**（存在 1 项 `AC-N3` 软链越界泄漏阻塞缺陷、1 项 `AC-A3` 后端表格缺失 CSV 导出按钮重要缺陷，以及若干重要边界/一致性缺陷；其余基座边界、1D/2D/≥3D 自适应组套、两级穿透架构、18 图型渲染及 500 节点 `graph` 性能均表现扎实，修复后可快速复验通过。）

---

## 一、自动化测试基线输出

| 命令 | 结果 |
|---|---|
| `pytest tests/test_architecture_boundaries.py tests/test_architecture_layers.py -q` | `21 passed`（exit 0） |
| `pytest tests/test_deliverables_media.py tests/test_plot_panels.py tests/test_graph_canvas.py tests/test_adaptive_suite.py tests/test_web_front_end.py -q` | `93 passed`（exit 0） |

---

## 二、逐项验收矩阵（`AC-B1`、`AC-N1~N3`、`AC-A1~A4`、`AC-V1~V2`）

| 编号 | 判定 | 关键证据与文件行号 | 探针/审计输出摘要 |
|---|---|---|---|
| `AC-B1` | **通过**（含 3 处建议） | `tests/test_architecture_boundaries.py:32-51`（`FORBIDDEN_METHOD_NAMES` 已含 `atlas`）、`tests/test_architecture_layers.py:42-55`（单向分层 + 仅允许 `_wiring` 例外）、`src/grove/api.py:781-816`（`NodePanelsContextProtocol(ContextProtocol, Protocol)` 保持向后兼容）、`src/grove/runtime/_engine_context.py:237,295-304`（`_DeliveryContext` 实现 `publish_node`） | AST 边界与分层测试 `21 passed`；`src/grove/**` Python 与前端 JS 中 `atlas`/`evotrias`/`nas_agent`/`evoresearch`/`genesis_nas`/`greedy`/`mcts`/`fitness`/`epoch`/`population`/`mutation`/`gpu` 零命中；`runtime`/`host`/`mcp`/`doctor` 中 `lineage`/`pareto` 零命中。注：JS `21-overview.js:219` 含 `"pareto"` badge 判断、2 处 docstring 含 `Pareto`、`PREPARE_SKILL.md`（非 Python）含既有方法名与 `GPU`/`epoch`（见 `S-1`）。 |
| `AC-N1` | **通过**（含 1 处建议） | `src/grove/plot/charts/_svg.py:55-57`、`_progress.py:608`、`_table.py:243`、`_graph.py:329`（全图型输出 `data-inspect-node` / `data-milestone`）；`src/grove/web/static/js/00-core.js:240-335`（富语义悬停 tooltip：星标、标题、`brief`、前 2 项指标较基线 `%`）；`src/grove/web/static/js/32-drawer.js:185-235`（`#node-drawer`、`?inspect=<id>`、上下文步进器 `x/y`、父子脉络微导航 `来自/派生`、单节点 `grove apply` 复制、图片缩略图与灯箱）；`32-drawer.js:262-272`（跨组件 `.is-inspected` 高亮）；`32-drawer.js:274-304`（`Ctrl/Cmd+Click` 或双击直达 `/node/<id>`）；`30-detail.js:389-399`（Esc 优先关灯箱 → 关抽屉 → 返回） | 所有核心交互链与状态同步已逐行确认。建议优化打开抽屉时自动聚焦以直接响应 `←/→` 键盘步进（见 `S-5`）。 |
| `AC-N2` | **有条件通过** | `src/grove/web/static/js/32-deliverables.js:319-357`（Agent 步骤卡原位切换 `[交付摘要 | 代理对话 | 派发工单 | 代码改动]` 与多 `dispatch` 切换胶囊，不修改 `location.hash`）；`32-deliverables.js:245-262` & `detail.py:512-518`（0-stdout 纯 JSON 脚本渲染命令 + 退出码/耗时 + `output_kv` 键值表）；`32-page.js:230-262`（页头 `← 返回`、单节点 `apply`、汇总指标表、节点自定义面板、附件区、全展开步骤）；`32-deliverables.js:179-185` + `node_panels.py:59-137` + `_engine_deliver.py:486-495`（`ctx.publish_node` 经 `write_json_atomic` 原子写入 `views/nodes/<id>.json` 并按需懒加载） | 存在 1 项重要缺陷：`30-detail.js:170,218` 的 `readAfterPaint` 仅拉取单个 `activeCurveTaskOf` 的 `api.task`，导致同一节点上非当前活跃曲线的 0-stdout 纯 JSON 脚本任务无法在 `/node/<id>` 原位渲染 `silentJsonBlock`（见 `I-4`）。 |
| `AC-N3` | **不通过（阻塞）** | `src/grove/web/media.py:21,118-160,317-347,362-406`、`src/grove/web/server.py:345-387,443-468`、`src/grove/web/node_panels.py:17-40`、`src/grove/web/archive.py:194-244`、`src/grove/plot/charts/_image.py:16-74` | 实测探针输出：<br>• 合法 PNG：`200`, `image/png`, `nosniff`<br>• 路径穿越（`../secret.png`, `%2e%2e%2fsecret.png`, `..\secret.png`, `/etc/passwd`, `a/../../secret.png`）：全部 **`403`**<br>• 文件级软链（`link.png`）：**`403`**<br>• 恶意 SVG（含 `<script>` 与 `onload`）：`200`, `image/svg+xml`, `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'`, `X-Content-Type-Options: nosniff`；JS 全库与 `_image.py` 无任何代理媒体内联 `<svg>` 注入<br>• 超大文件（`>5MB`）：**`413`**；归档 `media_data["t-0001|huge.png"] = {"omitted": "file_too_large", "size_bytes": 5242898}`<br>• `/api/node-panels` 非法 `node_id`（`../foo`, `..%2Ffoo`, `a/b`, `a%5Cb`, `..`）：全部安全返回 `200`, `found: false`, `panels: []`<br>• 归档 `</script>` 转义：`archive_unescaped_close: False`；已内嵌 `media_data` 与 `node_panels`<br>• **阻塞缺陷**：`run_dir/tasks` 目录为软链时，`/api/task-media` 返回 **`403`**，但 **`/api/task-preview` 返回 `200` 并泄漏目录外 `leak.json` 内容 `{"kind": "json", "path": "leak.json", "content": {"leak": 1}}`**（见 `B-1`）。 |
| `AC-A1` | **通过** | `src/grove/web/adaptive.py:470-522`、`src/grove/web/tradeoff.py:54-71,125-171,217-279`、`src/grove/web/payload.py:156-197` | 实测探针输出：<br>• **1D**（12 节点、2 组、父子边）：`['base-trend', 'base-deltas', 'base-ranking', 'base-distribution']`（`progress`/`stems`/`bars`/`distribution`），`has_scatter: False`<br>• **2D 反向**（`max`+`min`）：`['base-trend', 'base-tradeoff', 'base-front-compare', 'base-deltas']`，`has_scatter: True`, `knee: 2`, `knee_label: '拐点'`<br>• **2D 同向**（`min`+`min`）：`['base-trend', 'base-tradeoff', 'base-front-compare', 'base-deltas']`，`has_scatter: True`, `knee: 2`<br>• **≥3D**（`acc`/`lat`/`mem`）：`views_count: 2`（`['acc × lat', 'acc × mem']`），渲染结果含 `data-panel-view="0/1"` 与 `data-view-panel="0/1"` 静态预渲染 tab（实时与离线同源）<br>• **方法去重**：传入 `progress`/`stems`/`bars`/`distribution` 后，`dedup_1d: []`，无重复面板 |
| `AC-A2` | **通过** | `src/grove/web/trend.py:192-298,301-439`、`src/grove/plot/charts/_progress.py:562-679` | 实测探针输出（1D 含早期极值 `500.0` 及连续 8 次无改进）：`y_tail: [10.5375, 500.0]`、`stalls: [{'from': 4.0, 'to': 12.0, 'at': 9.5, 'label': '平台期 8 次'}]`、`milestones_count: 3`；渲染器使用 `CollisionMap.place_pill` + `_try_place_pill` 放置最多 Top-5 + 最新跃升胶囊，无碰撞越界则跳过。 |
| `AC-A3` | **有条件通过（重要缺陷）** | `src/grove/web/static/js/24-tables.js:129-146`（方案 A：`tables` 页签仅渲染候选/节点表，无底层任务表）、`src/grove/web/static/js/25-records.js:73-110,206`（`tasksCard` 已完整迁入 `records` 页签）、`src/grove/web/adaptive.py:52-84,132-188`、`src/grove/plot/charts/_table.py:243,261-310` | `auto_row_nodes: ['n0', 'n1']` 正常；`row` 锚定 `data-inspect-node` 正常；底层任务表已完全移出 `tables`。**但存在 2 处缺陷**：<br>1. 后端渲染的 `table`（含 `base-nodes-table` 及方法自推 `table`）**未渲染 `data-export-gt-csv` 导出 CSV 按钮**（`fallback_table_has_csv_btn: False`，见 `I-1`）；<br>2. 行数 `> 10` 时重复输出 **2 个** `data-toggle-rows="1"` 按钮（`fallback_table_toggle_btn_count: 2`，见 `I-5`）。 |
| `AC-A4` | **通过** | `src/grove/web/payload.py:233-244`（`overview_split` 半宽并排 `progress_html` + `scatter_html`）、`src/grove/web/static/js/21-overview.js:150-160`（`G.layout.width >= 1100` 启用 `.ov-split`）、`21-overview.js:215-268`（`已出结果` 默认 `best` 最优优先并支持 `latest` 切换，点击行触发 `[data-inspect-node]` 抽屉）、`21-overview.js:162-166`（`.pstrip-card` 独立置于双卡上方） | 代码契约完整；多视口 `1280x800` 屏数由视觉审计子代理另行截图核验。 |
| `AC-V1` | **通过** | `src/grove/spec.py`（18 个 `PANEL_TYPES`）、`src/grove/plot/charts/__init__.py:34-67,103-183`、`src/grove/plot/_validate_shapes.py` | 实测全部 18 种图型 `['bars', 'deviation', 'distribution', 'gallery', 'graph', 'grouped', 'heatmap', 'image', 'lineage', 'markdown', 'progress', 'scatter', 'slope', 'stats', 'stems', 'steps', 'table', 'tradeoff']` 全部零错误通过 `PanelValidator` 并成功渲染；`image`/`gallery` 输出纯 `<img>` 且无内联 `<svg>`。 |
| `AC-V2` | **有条件通过** | `src/grove/plot/charts/_graph.py`、`_graph_layout.py`、`src/grove/web/canvas.py:328-356,395,452-453`、`src/grove/web/archive.py:194-244` | 实测 500 节点 `graph` 面板校验零问题，渲染耗时 **`0.0840s`**（远低于 `1.0s` 阈值，HTML `572,702` bytes）。**重要缺陷**：`payload.py:135,417` 与 `views.py:321` 未纳入 `PanelType.GRAPH`，导致仅发布 `graph` 的运行在主页摘要显示 `progress_text: '尚无进展'` 且 `spark: {}`（见 `I-3`）。 |

---

## 三、缺陷清单与修复建议

### 阻塞（Blocker）

- **`B-1` `/api/task-preview` 未拦截父目录 `<run_dir>/tasks` 软链逃逸（安全缺陷，违反 `AC-N3`）**
  - **位置**：`src/grove/web/server.py:381-386`、`src/grove/web/media.py:469-480`
  - **复现输出**：当 `<run_dir>/tasks` 是指向运行目录外部的软链时：
    - `GET /api/task-media?run_id=r-probe-sym&task_id=t-0001&path=leak.png` → **`403`**（正确，因 `resolve_run_media_bytes` 从 `run_dir` 起逐段检查 `("tasks", safe_tid, *parts)`）
    - `GET /api/task-preview?run_id=r-probe-sym&task_id=t-0001&path=leak.json` → **`200`**，正文 `{"kind": "json", "path": "leak.json", "content": {"leak": 1}}`（泄漏！）
  - **修复建议**：在 `_api_structured_preview`（或 `read_structured_preview` 新增 `run_dir` 入口）中复用 `_resolve_without_symlinks(run_dir, ("tasks", task_id))` 检查 `tasks/` 与 `task_id` 两层均非软链且解析路径位于 `run_dir` 内，越界统一抛 `MediaForbiddenError`（HTTP 403）。

### 重要（Important）

- **`I-1` 后端渲染的 `table` 面板（含 `base-nodes-table`）缺少导出 CSV 按钮（违反 `AC-A3`）**
  - **位置**：`src/grove/plot/charts/__init__.py:113-122`、`src/grove/plot/charts/_table.py:261-310`、`src/grove/web/static/js/24-tables.js:124,129-132`
  - **实测输出**：`fallback_table_has_csv_btn: False`。由于 `payload.py:219-223` 已在后端生成 `base-nodes-table`，前端 `24-tables.js:132`（`!methodTables`）跳过前端兜底 `baseNodesTableHTML`，导致无论方法是否推送 `table`，`表格` 页签均**没有任何 `data-export-gt-csv` 按钮**。
  - **修复建议**：在 `charts/__init__.py:_render_panel_body` 的 `PanelType.TABLE` 分支将 `<button type="button" class="btn-ctl" data-export-gt-csv="{esc(panel_id)}">导出 CSV</button>` 注入 `extra`（`tools_html`），确保方法表与基座兜底表统一具备导出 CSV 能力（同时在 `24-tables.js:165` 对 `pid` 使用 `CSS.escape`）。

- **`I-2` `TaskLookup.matching` 在空 `ref.meta` 下抛出 `ValueError` 崩溃**
  - **位置**：`src/grove/web/views.py:398-415`
  - **复现输出**：节点携带 `"ref": {"meta": {}}`（无 `name`）时，`build_run_payload` 调用 `name_nodes_after_their_plans` 触发 `ValueError: min() iterable argument is empty`。
  - **修复建议**：在 `views.py:412` 增加 `if not listed or not all(listed): return []`（当 `meta` 为空字典且无 `name` 时返回 `[]`）。

- **`I-3` `build_run_summary` 与 `name_nodes_after_their_plans` 未兼容 `PanelType.GRAPH`**
  - **位置**：`src/grove/web/payload.py:135,417`、`src/grove/web/views.py:321`
  - **复现输出**：仅发布 `graph` 面板（含 2 个带 `metrics` 节点）的运行，经 `build_run_summary(run_dir)` 返回 `{'progress_text': '尚无进展', 'spark': {}}`。
  - **修复建议**：将 `payload.py:135,417` 判断条件扩展为 `(PanelType.LINEAGE, PanelType.STEPS, PanelType.GRAPH)`（跳过 `kind == "summary"`）；`views.py:321` 扩展为 `not in (PanelType.LINEAGE, PanelType.GRAPH)`。

- **`I-4` `/node/<id>` 页对非活跃曲线脚本任务未触发 `silentJsonBlock` 懒加载**
  - **位置**：`src/grove/web/static/js/30-detail.js:170,212-225`、`src/grove/web/static/js/32-deliverables.js:342`
  - **说明**：`readAfterPaint` 仅调用 `loadTask(activeCurveTaskOf(...))`。若节点同时包含多个脚本任务，非活跃的 0-stdout 纯 JSON 脚本任务 `detail.taskOf(tid)` 为 `undefined`，不会展示 `command_text` 与 `output_kv` 键值表，仅回退显示 `t.summary || "—"`。
  - **修复建议**：在 `readAfterPaint` 中对节点下已完成的 `kind === "script"` 任务并行调用 `ensureTask(t.task_id, seq)`（或限制最多前 N 个）。

- **`I-5` `table` 面板行数 `> 10` 时重复输出两个「看全部」按钮**
  - **位置**：`src/grove/plot/charts/_table.py:300-304` 与 `src/grove/plot/charts/__init__.py:117-121`
  - **实测输出**：`fallback_table_toggle_btn_count: 2`（卡片头 `tools_html` 与 `.twrap` 底部各渲染了一个完全相同的 `data-toggle-rows="1"` 按钮）。
  - **修复建议**：保留其中一处（建议仅保留 `.twrap` 底部按钮，或仅保留卡片头操作区）。

### 建议（Suggestions）

- **`S-1` 基座纯化词表细节**：`src/grove/web/static/js/21-overview.js:219` 含 `badges.includes("pareto")`，建议改为纯领域中立徽标或由后端布尔标记（如 `node.front`）驱动；`payload.py:168,170` 与 `adaptive.py:436` docstring 可改用「前沿/非支配」表述；`src/grove/host/templates/PREPARE_SKILL.md`（markdown，不在 AST 扫描范围）仍列举具体预设方法名及 `epoch`/`GPU`，后续可同步脱敏。
- **`S-2` `_image.py` 初始 `src` 缺 `run_id`**：`src/grove/plot/charts/_image.py:50` 输出的占位 `src="/api/task-media?task_id=...&path=..."` 未携带 `run_id`，在 `03-data.js:resolveMediaImages()` 改写前可能产生一次瞬时 400 请求；建议留空或由 `data-media-task`/`data-media-path` 统一挂载，避免竞态请求。
- **`S-3` `24-tables.js` 排序/样式细节**：`24-tables.js:36` `sortInteractiveTable` 会把 `<tr class="grp">` 分组行一起参与排序；`24-tables.js:123` 仍包含 `<p class="gsub">` 副标题（`pages.md` 规定不设小字备注）；`24-tables.js:165` 查询 `[data-panel-id="${pid}"]` 未使用 `CSS.escape`。
- **`S-4` 离线归档结构化预览对齐**：`src/grove/web/static/js/03-data.js:176-182` 离线模式下 `taskPreview` 对 CSV/TSV/JSONL 返回 `{ kind: "text" }`，无法像实时模式一样渲染可排序表格预览。
- **`S-5` 抽屉键盘焦点**：`src/grove/web/static/js/32-drawer.js:318` 仅在焦点位于 `#node-drawer` 内部时响应 `ArrowLeft`/`ArrowRight` 步进，但打开抽屉时未主动 `focus()`，用户点击图点后直接按方向键无反应。
