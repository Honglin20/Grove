# 后续工单与多子代理协作开发计划：全页签节点穿透 + 目标自适应可视化 + Atlas 方法

- **更新日期**：2026-12-25
- **开发分支**：`feat/universal-node-ux-adaptive-viz-atlas`（已合入 `origin/docs/atlas-viz-requirements` 提交）
- **需求来源**：
  - `docs/architecture/2026-12-24-atlas-method.md`（Atlas 方法 A–E 与 13.1 验收标准）
  - `docs/architecture/2026-12-24-web-viz-gaps.md`（Web 可视化缺口、决策 V1–V7 与第五节分批验收）
  - `docs/status/2026-12-24-atlas-viz-work-order.md`（原工单顺序与边界约束）
  - 用户 2026-12-25 拍板追加需求：
    1. **严格能力基座原则**：Grove 不得为任何单一方法或领域特化设计（`atlas` 已加入 `FORBIDDEN_METHOD_NAMES`）；
    2. **目标维度自适应可视化（1D / 2D / ≥3D）**：单指标隐藏 Pareto 散点图，配套父子增益 `stems` / Top-K `bars` / 分组分布 `distribution`；双指标及以上自动激活 Pareto 前沿 `scatter` + 前沿权衡拐点 `tradeoff`（支持同向与反向冲突指标）；≥3 指标支持 `tools`/`views` 多指标对切换；
    3. **全图表与榜单「点 → 节点 → 交付件」一等公民穿透**：演进曲线阶梯跃升拐点实心高亮 + Top-5 增益无碰撞摘要胶囊 + 自动断轴 `y.tail` + 平台期标注 `stalls`；悬停富语义摘要（名称/`brief`/较基线%）；点击任意图点/表格行先在右侧滑出 `#node-drawer`（`?inspect=<node_id>`），支持上下文前后步进、父子脉络微导航、单节点 `grove apply` 复制、跨图表选中态高亮，双击或 `Ctrl/Cmd+Click` 或底部按钮进零跳转 `/node/<node_id>` 详情页；
    4. **表格页重构（方案 A）**：`表格` 页签 100% 聚焦候选/节点级活表（可点击滑出抽屉、客户端列头升降序排序、页内过滤、导出 CSV、基座兜底 `base-nodes-table`）；底层琐碎 `任务` 表完整迁入 `记录` 页签。

---

## 一、架构与波次编排

### 1.1 Wave 1（基座底座并发，零文件重叠）
| 子代理 | 独占写权 | 核心交付 |
|---|---|---|
| `Dev-Runtime-Media-NodeAPI` | `api.py`, `_api_checks.py`, `runtime/{_contracts,_engine_context,_engine_deliver,orders,_schedule_done,dataset,_engine_apply}.py`, `web/{media,node_panels}.py`, `tests/test_deliverables_media.py` | 带类型 `Task.deliverables` 端到端兼容、`media.json` 安全解析与 5MB/20MB/CSP 校验、`ctx.publish_node(node_id, panels)` 原子写入 `views/nodes/<id>.json` |
| `Dev-Plot-V1-And-Anchors` | `plot/{validator,_validate_shapes,_validate_comparative}.py`, `plot/charts/{__init__,_svg,_targets,_card,_progress,_scatter,_bars,_stems,_table,_grouped,_tradeoff,_deviation,_slope,_heatmap,_distribution,_image}.py`, `tests/test_plot_panels.py` | 全图型 `data-inspect-node` 锚点、`progress` 里程碑与无碰撞摘要胶囊、`scatter` 分组着色/参考线/违约点保留/第三指标大小、`table` `row_nodes`/热力着色/排序属性、`heatmap`/`distribution`/`image`/`gallery` 四件套、4 比较图校验、`tools`/`views` 静态切换器 |
| `Dev-Plot-Graph` | `plot/charts/{_graph,_graph_layout}.py`, `plot/_validate_graph.py`, `tests/test_graph_canvas.py` | `graph` 原子画布（`flow`/`generations`/`lanes`/`grid` 四受限布局）、分组折叠 `summary` 节点、`steps`/`lineage` 等价转换、500 节点压测 |

### 1.2 Wave 2（自适应 Web + 两级穿透前端 + Atlas 方法并发）
| 子代理 | 独占写权 | 核心交付 |
|---|---|---|
| `Dev-Web-Adaptive-Backend` | `plot/charts/__init__.py`, `plot/_validate_shapes.py`（仅接入 `graph`）, `web/{adaptive,trend,tradeoff,nodes,canvas,payload,detail,server,archive}.py`, `tests/test_adaptive_suite.py` | 1D/2D/≥3D 自适应组套、自动 `y.tail` 断轴与 `stalls`、拐点 `tradeoff`、表格 `row_nodes` 自动匹配与 `base-nodes-table` 兜底、`/api/task-media` 与 `/api/node-panels`、离线归档内嵌媒体与节点面板 |
| `Dev-Frontend-UX` | `web/static/{index.html,styles.css}`, `web/static/js/{00-core,02-route,03-data,10-shell,20-run,21-overview,22-process,23-charts,24-tables,25-records,30-detail,32-drawer,32-deliverables,32-page,33-reading}.js`, `tests/front_end/page.test.js`, `tests/test_web_front_end.py` | 全页签 `#node-drawer` 抽屉与步进器、零跳转 `/node/<id>` 步骤四分段阅读与 0-stdout 脚本直观化、候选活表置顶 & 任务表迁入 `记录` 页、总览双目标双图与最优优先排序、静态 `views` 与折叠分组切换 |
| `Dev-Methods-Atlas-And-Alignment` | `methods/atlas/**`, `examples/atlas-synthetic/**`, `methods/{evotrias,nas_agent,evoresearch,genesis_nas,greedy,mcts}/panels.py`, `tests/methods/test_atlas.py` | Atlas 阶段 A–E 全闭环（单/双目标弹性模式）、纯 CPU 合成回归示例、6 个既有方法补齐显式 `attempt_nodes`/`row_nodes` 与违约点保留 |

### 1.3 Wave 3（联调、独立盲验与多视口视觉审计）
- `Accept-Base-UX-Viz` → `docs/status/acceptance/2026-12-25-base-ux-viz-round-1.md`
- `Accept-Atlas` → `docs/status/acceptance/2026-12-25-atlas-round-1.md`
- `Visual-Auditor` → `docs/status/acceptance/2026-12-25-visual-audit-round-1.md`

---

## 二、量化验收标准

| 编号 | 验收条目 | 通过红线 |
|---|---|---|
| `AC-B1` | 架构边界与单向分层 | `test_architecture_boundaries.py`（含禁用 `atlas`）与 `test_architecture_layers.py` 全绿；`methods/atlas/` 仅 import 标准库与 `grove.api` |
| `AC-N1` | 全页签滑出总览抽屉 | `overview`/`charts`/`tables`/`process` 任一点 `data-inspect-node` 原位滑出 `#node-drawer`（`?inspect=<id>`），含摘要、指标表、交付直链、单节点 `grove apply`、前后步进器与父子导航，Esc 关闭不丢滚屏 |
| `AC-N2` | 零跳转全展开节点页 | `#/run/<id>/node/<id>` 内步骤卡原位切换 `交付摘要 / 代理对话 / 派发工单 / 代码改动` 与 `dispatch`，全程 `location.hash` 不跳 `/task/<id>`；0-stdout 纯 JSON 脚本直接展示命令 + 耗时 + `output.json` 键值表 |
| `AC-N3` | 媒体安全与离线归档一致 | `.png/.jpg/.webp/.svg` 与 `media.json` 经 `<img src>` 加载，SVG 返回 CSP `default-src 'none'; style-src 'unsafe-inline'` + `nosniff`，越界/软链 100% 拒绝，`>5MB` 受控拒收，归档 HTML 内嵌总量 `<= 20MB` |
| `AC-A1` | 目标维度自适应组套 | 1D 单目标无 Pareto 图并自动补 `stems`/`bars`/`distribution`；2D 双目标（含同向/反向冲突）自动补 `scatter` + `tradeoff` 拐点图；≥3D 支持 `views` 切换 |
| `AC-A2` | 演进曲线里程碑与自动断轴 | 跃升拐点实心高亮 + Top-5 无碰撞摘要胶囊 + 悬停富语义 + 极值偏离 `>8×IQR` 自动 `y.tail` 断轴 |
| `AC-A3` | 表格页候选活表与任务表迁出 | `表格` 页无底层任务表，仅展示候选/节点级活表（可排序、过滤、CSV 导出、点击滑出抽屉）；底层任务表完整迁入 `记录` 页 |
| `AC-A4` | 总览双目标与最优排序 | `已出结果` 默认按最优优先排序（可切最新）；双目标宽屏并排 `历史最优` + `取舍前沿` 且 `1280x800` ≤ 2 屏 |
| `AC-V1` | 图型四件套齐全 | `heatmap`、`distribution`、`image`、`gallery`、`grouped`、`tradeoff`、`deviation`、`slope` 全部具备校验、渲染器、正反例测试 |
| `AC-V2` | `graph` 画布与性能 | 四布局 + 折叠 `summary` 正确绘制；500 节点渲染耗时可控；`/api/run` gzip `<= 1.5MB` |
| `AC-V3` | 视觉几何零缺陷 | Light/Dark × `1100/1280/1600` 实时与离线归档 `overlap == 0`, `svg == 0`, `trunc == 0`, `keys == 0`, 0 JS 报错 |
| `AC-AT1` | Atlas 阶段 A–E 完整自治 | `contract_check` A1–A10（A5 相对差 ≤ 15%），`group_ids` 零跨桶泄漏、与测试集哈希零交集 |
| `AC-AT2` | Atlas 故障降级与弹性模式 | 7 种故障自动降级（仅适配层 R 次失败挂起），幂等续跑，支持单目标与双目标弹性切换 |
| `AC-AT3` | Atlas CPU 合成回归端到端 | `examples/atlas-synthetic/` 分钟级跑完 A–E 并产出结构化面板、节点小图与最终报告 |
