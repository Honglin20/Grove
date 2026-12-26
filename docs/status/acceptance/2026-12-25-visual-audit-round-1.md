# Grove 仪表盘升级 独立 Playwright 视觉与 UX 审计报告（Round 1）

- **审计日期**：2026-12-25
- **审计角色**：只读独立 Playwright Visual & UX Auditor（未修改 `src/`、`methods/`、`examples/`、`tests/` 任何文件）
- **审计范围**：`AC-N1`、`AC-N2`、`AC-A1~A4`、`AC-V1~V2`、`Atlas` 可视化（含 `graph` 画布、`heatmap`、`distribution`、`image`、`gallery`、`ctx.publish_node`、离线 `file://.../run-page.html`）
- **执行环境**：`/home/antigravity/.venv-grove/bin/python` + Playwright + Google Chrome `158.0.8127.36`
- **脚本与数据目录**：`/tmp/grove-review/visual-audit/run_audit.py`、`results.json`
- **截图目录**：`/tmp/grove-review/visual-shots/`（共 42 张实测截图）
- **覆盖运行（均为真实 `RuntimeEngine` + `WebExporter` 构建）**：
  1. **1D 富运行**（`run-1d-rich` / `r-20261225-085438`）：12 个候选、2 谱系、早期离群极值（`18.40`）、断轴 `progress`、增量 `stems`、排序 `bars`、分组 `distribution`、12 行 `base-nodes-table`、Git worktree 代码改动、Claude 代理会话、2 个 0-stdout 纯 JSON 脚本任务（`output.json`）、`ctx.publish_node` 节点面板。
  2. **2D+3D 帕累托运行**（`run-2d-pareto` / `r-20261225-085444`）：10 个候选、3 项有向指标（`accuracy` max / `params` min / `latency_ms` min），触发 `ov-split` 并排视图、帕累托 `scatter`、多视图 `views` 切换（`精度 × 参数量` / `精度 × 延迟`）、`tradeoff` 几何拐点（`拐点`）。
  3. **Graph + 媒体运行**（`run-graph-media` / `r-20261225-085445`）：Atlas 风格 `graph` 组合画布（`phase`/`cluster`/`lane` 嵌套、`flow`/`generations`/`grid` 布局、折叠组 `ph_old`、`flow`/`spawn`/`parent`/`merge`/`on_error`/`ref` 边）、`heatmap`、`distribution`、3 张真实渲染彩色 PNG 的 `image` 与 `gallery`、`ctx.publish_node`（`stats` + `bars`）、Agent 代码改动 + 会话 + 0-stdout JSON 脚本任务。
  4. **离线归档**：`file://.../run-page.html`（`run-graph-media` 与 `run-2d-pareto`）。
- **总体结论**：**`退回`**

> 结论说明：整体信息架构与核心交互表现出色——`#node-drawer`、`/node/<id>` 原位四页签、`ov-split` 并排视图、`views` 静态切换、0-stdout `output_kv` 键值表、灯箱 `#lightbox`、离线 `file://` 内嵌图片与节点面板、字号下限（HTML `>= 12px`、SVG 有效字号 `>= 11.99px`）均已达标；且此前 `base-ux-viz-round-1` 中指出的 `I-1`（后端表格 CSV 导出）、`I-4`（多脚本任务 `silentJsonBlock` 懒加载）、`I-5`（重复「看全部」按钮）、`S-5`（抽屉自动聚焦支持方向键步进）**在当前代码库均已验证修复**。但本轮真实 Chrome 截图与 DOM 测量仍检出 **3 项阻塞级/高严重度视觉与正确性缺陷**（`image`/`gallery` 无 CSS 撑破半宽卡片、`heatmap` 深色模式数字被粗黑描边糊成黑块、`base-nodes-table` 对 `min` 指标把最差节点标绿为第一名且搜索漏掉折叠行），以及 **5 项重要体验缺陷** 与 **1 项偶发 HTTP 400 竞态**，修复并复拍通过后再予放行。

---

## 一、核心矩阵测量结果（视图 × 主题 × 视口）

共执行 **84 组** Live 矩阵测量（14 个视图 × 2 主题 × 3 视口），使用 `tests/test_ui_layout_dom.py` 中的 `CHECK_DOM_GEOMETRY_JS` 与扩展字体/滚动高度探针。

- **`overlap`（HTML 文本重叠）**：84/84 均为 `0`
- **`svg`（SVG 标签/小圆点碰撞）**：84/84 均为 `0`
- **`keys`（`data-key` 重复）**：84/84 均为 `0`
- **`pageerror`**：84/84 均为 `0`
- **`min_html_px`**：84/84 均为 **`12px`**（无 `< 12px` 的 HTML 正文）
- **`min_svg_eff_px`**：全部含 SVG 视图均为 **`11.99px ~ 12.01px`**（浮点舍入，等效 `12px`）
- **Overview 首屏高度（要求 `1280x800` 下 `<= 1600px`）**：
  - `1d-overview`：`1221px` ✅
  - `2d-overview`：`1278px`（light）/ `1221px`（dark）✅
  - `graph-overview`：`1221px` ✅
- **异常行汇总（其余 80 行四项几何缺陷均为 `0`）**：

| 视图 | 主题 | 视口 | `overlap` | `svg` | `trunc` | `keys` | `console_err` | `http_err` | `min_font_px` | `full_content_h` | 异常说明 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `1d-overview` | light/dark | 1100/1280/1600 | 0 | 0 | 0 | 0 | 0 | 0 | 12 / 12.01 | 1221–1227 | 通过（注：里程碑胶囊文案欠佳，见 `I-1`） |
| `1d-charts` | light/dark | 1100/1280/1600 | 0 | 0 | 0 | 0 | 0 | 0 | 12 / 12 | 1741–1747 | 通过（注：`bars` 整数舍入，见 `I-3`） |
| `1d-tables` | light/dark | 1100/1280/1600 | 0 | 0 | 0 | 0 | 0 | 0 | 12 | 800–1000 | DOM 无溢出，但**排序/高亮语义与搜索严重错误**（见 `B-3`） |
| `1d-records` | light/dark | 1100/1280/1600 | 0 | 0 | 0 | 0 | 0 | 0 | 12 | 1083–1089 | 通过（`tasks` 已独立迁入此处，含搜索/过滤/CSV） |
| `1d-node` | light/dark | 1100/1280/1600 | 0 | 0 | 0 | 0 | 0 | 0 | 12 | 1878–1884 | 通过（2 个 0-stdout 脚本均渲染 `output_kv`：`sjson=2, sjkv=10`） |
| `2d-overview` | light/dark | 1100/1280/1600 | 0 | 0 | 0 | 0 | 0 | 0 | 12 / 11.99 | 1221–1284 | `1280`/`1600` 启用 `ov-split` 并排（`482+482` / `638+638`）；`1100` 回退单列 |
| `2d-charts` | light/dark | 1100/1280/1600 | 0 | 0 | 0 | 0 | 0 | 0 | 12 / 12 | 2050–2056 | DOM 检出 0，但目检发现 `tradeoff` 横轴标签贴死（见 `I-2`） |
| `2d-tables` | light/dark | 1100/1280/1600 | 0 | 0 | 0 | 0 | 0 | 0 | 12 | 800–1000 | 通过（`gtCsv=1`，无任务表） |
| `graph-overview` | light/dark | 1100/1280/1600 | 0 | 0 | 0 | 0 | 0 | 0 | 12 / 12 | 1221–1227 | 通过 |
| `graph-process` | light/dark | 1100/1280/1600 | 0 | 0 | 0 | 0 | 0 | 0 | 12 / 12 | 1109–1115 | DOM 检出 0，但目检发现连线穿组、`G0` 压框、摘要文案异常（见 `I-4`） |
| **`graph-charts`** | **light** | **1100x800** | 0 | 0 | **1** | 0 | 0 | 0 | 12 / 12 | 2201 | **`main.main` 横向溢出 `1067 > 1027`**（见 `B-1`） |
| **`graph-charts`** | **dark** | **1100x800** | 0 | 0 | **1** | 0 | 0 | 0 | 12 / 12 | 2201 | **`main.main` 横向溢出 `1067 > 1027`**（见 `B-1`） |
| **`graph-charts`** | **light** | **1280x800** | 0 | 0 | **1** | 0 | 0 | 0 | 12 / 12 | 2201 | **`main.main` 横向溢出 `1062 > 1017`**（见 `B-1`） |
| **`graph-charts`** | **dark** | **1280x800** | 0 | 0 | **1** | 0 | 0 | 0 | 12 / 12 | 2201 | **`main.main` 横向溢出 `1062 > 1017`**（见 `B-1`）+ **热力图黑块文字**（见 `B-2`） |
| **`graph-charts`** | **light/dark** | **1600x1000** | 0 | 0 | 0 | 0 | 0 (首轮 **3**) | 0 (首轮 **3**) | 12 / 12 | 2695 | 宽屏未溢出；首轮探针 `task-77` 捕获 **`/api/task-media` 偶发 3 个 HTTP 400**（见 `I-5`） |
| `graph-tables` | light/dark | 1100/1280/1600 | 0 | 0 | 0 | 0 | 0 | 0 | 12 | 800–1000 | 通过（`gtCsv=1`） |
| `graph-drawer` | light/dark | 1100/1280/1600 | 0 | 0 | 0 | 0 | 0 | 0 | 12 / 12 | 1221–1227 | 通过（`is_inspected=4`、缩略图 3/3、`grove apply`、步进 `7/9`） |
| `graph-node` | light/dark | 1100/1280/1600 | 0 | 0 | 0 | 0 | 0 | 0 | 12 / 11.99 | 1850–1863 | 通过（`ctx.publish_node`、`output_kv`、3 张 PNG + 灯箱全通） |

> 补充说明：在初轮构造 `graph` 夹具时误用 `"kind": "round"` 触发了降级横幅，同时意外暴露了 `.warn-banner` 横向溢出缺陷（`main.main` `1067 > 1027`、`1062 > 1017`），已一并记录为 **`I-6`**。

---

## 二、交互流与离线归档对等性实测

| 校验项 | 实测结果 | 判定 |
|---|---|---|
| Overview 排序切换（`最优优先` / `最新`） | `ApexHybrid-20` → `BaselineMLP`，URL 同步 `ovsort=latest` | **通过** |
| 静态 `views` 视图切换（`2d-charts`） | 2 个 tab（`精度 × 参数量` / `精度 × 延迟`），切换前后显隐互斥 `[true,false]` → `[false,true]` | **通过** |
| `progress` 里程碑点击（注意命中层） | `circle.hit[data-milestone="1"][data-inspect-node]` 4 个，点击直接打开 `#node-drawer` 并更新 `?inspect=c02` | **通过** |
| `#node-drawer` 聚焦 / 键盘步进 / 按钮步进 / 高亮 / 脉络 / Esc | `focus_in_drawer=true`；按 `ArrowRight` 从 `1/4` → `2/4`；点按钮 → `3/4`；`.is-inspected` 计数 `10`（1D）/ `4`（graph）；脉络胶囊 `5`；按 `Esc` 正常关闭 | **通过** |
| `tables` 方案 A 隔离 + CSV + 折叠按钮 | `has_tasks_table_in_tables=false`、`has_tasks_table_in_records=true`；`gt_csv_btns=1`；`toggle_rows_btns=1` | **通过** |
| **`tables` 搜索（12 行折叠表搜索 `c12`）** | **`visible_after_search_c12 = 0`**（未展开被 `hidden` 隐藏的第 11/12 行） | **不通过（见 `B-3`）** |
| `/node/c12` 原位四页签（不改 `location.hash`） | `hash_unchanged=true`；`交付摘要`、`代理对话`（加载真实 Claude JSONL）、`派发工单`（完整 `order.md`）、`代码改动`（`model.py +5 −4`）均原位切换正常 | **通过** |
| `/node/<id>` 0-stdout 纯 JSON `output_kv` | `1d-node`：`silent_json_rendered=2, sj_kv_rows=10`（多脚本任务全展开）；`graph-node`：`silent_json_blocks=1, sj_kv_rows=4` | **通过** |
| `/node/c12` 图片与 `#lightbox` | 3/3 PNG 加载成功（`naturalWidth=480`）；点击打开 `#lightbox` 正常；`Esc` 关闭正常 | **通过** |
| 离线 `file://.../run-page.html`（`graph` + `2d`） | 3/3 `<img>` 均为内嵌 `data:image/png;base64,...`（`480×260`）；几何缺陷全 `0`；`#node-drawer` 打开正常；`/node/c12` 节点面板与 0-stdout JSON 正常；`2d` 离线 `views` 切换 `true` | **通过** |

---

## 三、关键截图目检记录

| 截图路径 | 关键视觉观察 |
|---|---|
| `/tmp/grove-review/visual-shots/1d-overview-light-1280x800-full.png` | 布局清爽，断轴 `//`（`1.00` ↔ `18.40`）清晰，高度 `1221px` 符合两屏预算；但 4 个里程碑胶囊全部显示相同的 `组 L1 · val_loss=...`（见 `I-1`）。 |
| `/tmp/grove-review/visual-shots/1d-charts-light-1280x800-full.png` | `stems` 清晰但受 `18.40` 极值拉伸；`bars`（`排名前列：验证损失`）除 `c01=18` 外其余 11 行全部被压成小圆药丸，且数值全部舍入为整数 `1` 或 `2`（见 `I-3`）。 |
| `/tmp/grove-review/visual-shots/1d-tables-light-1280x800.png` | **`验证损失 ↓`（越小越好）但最差行 `c01 = 18.40` 被绿色高亮为第一名、`c02 = 2.45` 被金框标为第二名，最优 `c12 = 0.94` 被折叠隐藏**；`状态` 列直接显示英文 `done`（见 `B-3`）。 |
| `/tmp/grove-review/visual-shots/1d-records-dark-1280x800.png` | 深色对比度极佳，任务表、筛选胶囊、CSV 按钮整齐。小瑕疵：0-stdout 脚本任务在 `结果` 列显示 `—`（见 `S-3`）。 |
| `/tmp/grove-review/visual-shots/1d-node-light-1280x800-full.png` | 视觉完成度很高，`结果`/`节点视图`/`主要交付件`/`步骤与执行记录`（含 2 张 0-stdout `output_kv` 表）层次分明。 |
| `/tmp/grove-review/visual-shots/2d-overview-dark-1600x1000-full.png` | **`ov-split` 并排效果出色**，帕累托散点连线与 `精度 × 参数量 / 精度 × 延迟` 切换器清晰无碰撞。仅左侧 `progress` 胶囊显示 `acc=0.868 · param...` 而非 `Balanced-16`（见 `I-1`），且右侧 `未完成` 空卡在已结束运行下略显空旷（见 `S-2`）。 |
| `/tmp/grove-review/visual-shots/2d-overview-light-1100x800-full.png` | 侧栏正确折叠为窄轨，但 `G.layout.width < 1100` 使 `ov-split` 退回单列 `progress`，信息密度偏低（见 `S-1`）。 |
| `/tmp/grove-review/visual-shots/2d-charts-light-1600x1000-full.png` | `tradeoff` 双轴拐点图整体优雅，但**横轴标签 `Balanced-16` 与 `ApexHybrid-20` 紧贴粘连为 `Balanced-16ApexHybrid-20`**（见 `I-2`）。 |
| `/tmp/grove-review/visual-shots/graph-charts-dark-1280x800.png` & `/tmp/grove-review/visual-shots/graph-charts-dark-1280x800-full.png` | **严重缺陷集中区**：① 右下角 `image` 与下方 `gallery` 的 480px PNG 直接冲破半宽卡片右边界被视口裁切；② **`heatmap` 数字在深色模式下被 `2.5px` 黑色描边糊成难辨认的黑块**；③ 1280px 视口从 1100px 缩放后半宽 SVG 未重排，`heatmap` 的 `高噪声` 列与 `distribution` 的 `融合收口` 分组被裁切（见 `B-1`、`B-2`、`I-7`）。 |
| `/tmp/grove-review/visual-shots/graph-charts-light-1600x1000-full.png` | 浅色宽屏下未溢出，但仍可见 `heatmap` 数字带白/灰粗描边模糊感（`B-2`），且 `gallery` 忽略 `columns: 2` 竖向堆叠（`I-7`）。 |
| `/tmp/grove-review/visual-shots/graph-process-light-1280x800.png` & `/tmp/grove-review/visual-shots/graph-process-dark-1600x1000.png` | 组合图配色与层次质感优秀，折叠组 `已归档探针（折叠）` 样式清楚；但存在：① 灰色斜边直接穿过 `阶段 1` 卡片；② `G0` 标签压在节点底框上且被绿色虚线穿过；③ `最终推荐`（`kind: "summary"`）显示 `完成 0 · 进行 0 · 失败 0` 而非 `推荐部署 c12`；④ 默认 100% 缩放左上大面积留白导致 `阶段 3` 在 1280px 下掉出首屏（见 `I-4`）。 |
| `/tmp/grove-review/visual-shots/graph-drawer-light-1280x800.png` | 抽屉排版精致，步进器 `7/9`、`来自 c02`、核心指标、3 张 PNG 缩略图、`复制 grove apply` 与主按钮完整清晰。 |
| `/tmp/grove-review/visual-shots/graph-node-dark-1280x800-full.png` & `/tmp/grove-review/visual-shots/graph-node-diff-dark-1280x800.png` & `/tmp/grove-review/visual-shots/graph-lightbox-dark-1280x800.png` | **本轮最佳视觉页面**：`节点视图`（`0.142`/`0.018`/`0.25 ms` + `bars`）、图片交付件、代码改动原位 Tab、0-stdout `output_kv` 表与 `#lightbox` 灯箱均表现干净克制。 |
| `/tmp/grove-review/visual-shots/offline-graph-charts-light-1600x1000.png` | 离线归档视觉与实时端完全一致，媒体均已 base64 内嵌。 |

---

## 四、可执行缺陷清单与修复建议

### 阻塞（Blocker）

- **`B-1` `image` / `gallery` 缺少 CSS 样式导致 480px PNG 直接冲破半宽 `.gcard` 边界并忽略 `columns`**
  - **证据**：`graph-charts` 在 `1100x800` 与 `1280x800`（浅/深共 4 组）全部报告 `trunc=1`（`main.main` `1067 > 1027`、`1062 > 1017`）；实拍见 `graph-charts-dark-1280x800-full.png`。
  - **根因**：`src/grove/plot/charts/_image.py:56,63,74` 输出 `.gimg-wrap` / `.gimg-fig` / `.gimg-gallery`，但 `src/grove/plot/tokens.py` 与 `src/grove/web/static/styles.css` 中**没有任何对应 CSS 规则**（浏览器默认 `<figure>` 携带左右各 `40px` margin，`<img>` 按原始 `480px` 溢出卡片）。
  - **修复建议**：在 `src/grove/plot/tokens.py` 的 `CHART_RULES_CSS` 中补充：
    - `.gimg-wrap{max-width:100%;overflow:hidden}`
    - `.gimg-fig{margin:0;display:flex;flex-direction:column;gap:6px;min-width:0}`
    - `.gimg-fig img{display:block;width:100%;max-width:100%;height:auto;border-radius:8px;border:1px solid var(--line);cursor:zoom-in}`
    - `.gimg-fig figcaption{font-size:12px;color:var(--dim);line-height:1.4}`
    - `.gimg-gallery{display:grid;grid-template-columns:repeat(var(--cols,2),minmax(0,1fr));gap:12px}`
    - 并在 `_image.py:66-74` 将 `data.get("columns")` 写入 `style="--cols:{cols}"`。

- **`B-2` `heatmap` 单元格数值继承 `svg text.mini` 粗描边光环，深色模式下糊成难辨认的黑块**
  - **证据**：`graph-charts-dark-1280x800.png` 中 `0.13/0.14/0.15/0.16/0.24/0.31` 等白字外裹 `2.5px` 黑色描边，笔画被严重吞噬；`graph-charts-light-1600x1000-full.png` 浅色模式下同样呈现白/灰模糊双轮廓。
  - **根因**：`src/grove/plot/charts/_heatmap.py:207` 对单元格数值使用 `class="mini"`，而 `src/grove/plot/tokens.py:194` 定义了 `svg text.mini{...;paint-order:stroke;stroke:var(--surface);stroke-width:2.5px;stroke-linejoin:round}`。
  - **修复建议**：在 `src/grove/plot/charts/_heatmap.py:206-207` 使用无描边样式（例如 `style="fill:{fg};stroke:none"` 或新增 `.hm-val` 类：`font-family:var(--font-mono);font-size:11px;stroke:none;font-variant-numeric:tabular-nums`），并确认深色模式下 `t >= 0.5` 与 `t < 0.5` 两种底色的对比度均 `>= 4.5:1`。

- **`B-3` `base-nodes-table` 对 `min` 指标错误高亮最差节点为第一名，且折叠态搜索漏掉第 11+ 行（含最优节点）**
  - **证据**：
    1. `1d-tables-light-1280x800.png` 显示 `验证损失 ↓`，但 `c01 = 18.40`（最差）获得绿色 `.first` 徽标、`c02 = 2.45`（次差）获得金框 `.second` 徽标，而真正的最优节点 `c12 = 0.94` 被折叠隐藏。
    2. `tables_flow` 实测：在筛选框输入 `"c12"` 后 **`visible_after_search_c12 = 0`**。
    3. `状态` 列直接显示英文 `"done"` 而非 `"完成"`。
  - **根因**：
    - `src/grove/web/adaptive.py:153-175` 未按主指标方向预排 `measured_nodes`，且 `state` 未做中文映射。
    - `src/grove/plot/charts/_table.py:216-217` 无条件把 `r_idx in (0, 1)` 标为 `.first` / `.second`（未校验数值优劣或 `direction`）。
    - `src/grove/web/static/js/24-tables.js:54-68` 的 `filterInteractiveTables` 仅切换 `.is-filtered-out`，未临时移除匹配 `[data-extra-row="1"]` 行的 `hidden` 属性。
  - **修复建议**：
    - 在 `adaptive.py:153` 生成行前按 `primary_dir`（`min` 升序 / `max` 降序）排序，并映射 `state` 中文标签（如 `"done" -> "完成"`）；
    - 在 `24-tables.js:54-68` 当 `q` 非空时对命中行移除 `hidden`（清空搜索时恢复 `[data-extra-row="1"]` 的折叠态，除非用户已点击展开）；
    - 可进一步在 `24-tables.js` 的 `sortInteractiveTable` 中同步刷新 `.first` / `.second` 排名徽标位置。

### 重要（Important）

- **`I-1` `progress` 里程碑胶囊优先读取 `summary` 而非节点名称，导致多枚胶囊文案重复且截断**
  - **证据**：`1d-overview-light-1280x800-full.png` 全部 4 枚胶囊均显示 `组 L1 · val_loss=...`；`2d-overview-dark-1600x1000-full.png` 显示 `acc=0.868 · param...`。作为对照，无 `summary` 字段的 `graph` 节点正确显示了 `切分探针 -0.03`。
  - **根因**：`src/grove/web/trend.py:210`：`raw = reading.brief or reading.label or reading.node_id`。
  - **修复建议**：改为优先 `reading.label`（即短标题/节点名），仅在无 `label` 时回退 `reading.brief` 或 `reading.node_id`。

- **`I-2` `tradeoff` 双轴图横轴节点标签无间距保护，长名称粘连**
  - **证据**：`2d-charts-light-1600x1000-full.png` 的 `前沿权衡与拐点：参数量 与 精度` 中，`Balanced-16` 与 `ApexHybrid-20` 紧贴显示为 `Balanced-16ApexHybrid-20`。
  - **根因**：`src/grove/plot/charts/_tradeoff.py:125-143` 直接按 `size=13.0` 绘制全部横轴标签，未做宽度 `fit_text` 截断、字号降级或斜排/错行。
  - **修复建议**：根据相邻槽位宽度 `slot_w = (frame.x1 - frame.x0) / max(1, drw.n)` 对 `lbl` 调用 `fit_text(lbl, max(36.0, slot_w - 10.0), font_px=12.0)`，或在超宽时旋转 `-28°` / 交替下移。

- **`I-3` `bars` 图表受坐标轴总跨度影响将 0.94–2.45 全舍入为整数 `1` / `2`**
  - **证据**：`1d-charts-light-1280x800-full.png` 的 `排名前列：验证损失` 中，除 `c01=18` 外其余 11 个不同候选仅显示 `1` 或 `2`，失去排序辨识度。
  - **根因**：`src/grove/plot/charts/_bars.py:293` 使用 `dec = decimals(0.0, hi)`（当 `hi=20` 时返回 `0`）。
  - **修复建议**：柱端数值标签改用 `fmt_sig(val, 3)` / `fmt_sig(val, 4)`（与 `_bars.py:85` 基线标签策略一致），刻度标签仍保留 `decimals(0.0, hi)`。

- **`I-4` `graph` 画布排版、边路由与 `summary` 节点文案瑕疵**
  - **证据**：`graph-process-light-1280x800.png`、`graph-process-dark-1600x1000.png`：
    1. `c02 → c12` 的灰色连线斜穿 `阶段 1 · 准备与探针` 组内卡片；
    2. 竖向 `G0` 文本压在 `多尺度卷积 A2` 与 `残差门控 B2` 底边框上，且绿色虚线 `merge` 边直接穿过 `G0`；
    3. 手工声明的 `kind: "summary"` 节点（`最终推荐`）在 `src/grove/plot/charts/_graph.py:258-281` 中一律渲染为折叠占位符 `完成 0 · 进行 0 · 失败 0`，丢失了节点自带的 `summary`（`"推荐部署 c12"`）；
    4. 初次进入 `流程` 页默认 `100%` 缩放且靠左上留白，`阶段 3` 在 `1280x800` 下位于首屏下方。
  - **修复建议**：
    - 在 `_graph.py:265` 区分自动折叠生成的 `__summary__*` 节点与方法显式传入的 `kind: "summary"` 节点：后者展示 `node.get("summary")`，无点击折叠交互；
    - 调整 `generations` 层标签偏移量（避开节点底边框与垂直连线通道）；
    - 为跨组长边增加组外走廊绕行（orthogonal routing around sibling group bboxes）；
    - 初始加载画布时若图总宽高超出视口，自动应用一次 `fit`（适应宽度）。

- **`I-5` `_image.py` 初始 `src` 缺失 `run_id`，偶发触发 3 个瞬时 HTTP 400**
  - **证据**：首轮完整跑批（`task-77`）中 `graph-charts-light-1600x1000.png` 记录 `ce=3, http=3`（后续跑批 `0`，确认为与 `resolveMediaImages()` 改写时机的竞态）。
  - **根因**：`src/grove/plot/charts/_image.py:50` 硬编码 `src="/api/task-media?task_id=...&path=..."`（无 `run_id`）。
  - **修复建议**：输出时不填无 `run_id` 的 `src`（改为 `data-media-task`/`data-media-path` 由前端挂载），或在服务端渲染 HTML 时直接拼入 `run_id`。

- **`I-6` 降级警告横幅 `.warn-banner` 长报错文本触发横向溢出**
  - **证据**：当存在 dropped panel 时，`graph-charts` 在 `1100x800` / `1280x800` 下 `main.main` 溢出（`1067 > 1027`、`1062 > 1017`）。
  - **根因**：`src/grove/web/static/styles.css:175-176` 中 `.banner-list` 缺少 `min-width: 0; overflow-wrap: anywhere;`。
  - **修复建议**：为 `.banner-list` 与 `.banner-list li` 增加 `min-width: 0; overflow-wrap: anywhere; word-break: break-word;`。

- **`I-7` 半宽 SVG 图表在视口缩放及 `_heatmap` `420` 下限下右侧裁切**
  - **证据**：`graph-charts-dark-1280x800-full.png` 中 `heatmap` 的第 4 列 `高噪声` 与 `distribution` 的第 3 组 `融合收口` 均在卡片右缘被截断（`1100` → `1280` resize 未触发重绘，且 `src/grove/plot/charts/_heatmap.py:156` 强制 `w = max(420, int(width))`，按 `12/11` 缩放后为 `458px`，超过 1280px 视口下的半宽卡片内宽）。
  - **修复建议**：① 将 `_heatmap.py:156` 下限降至 `max(320, int(width))`（对齐 `canvas.py:27` 的 `_HALF_MIN_UNITS = 320`）；② 为 `.gplot svg` 增加响应式缩放兜底或 `ResizeObserver` 去抖重取/自适应 `viewBox`。

### 建议（Suggestions）

- **`S-1` `1100px` 视口下 `ov-split` 断点与侧栏折叠联动**：`10-shell.js:83` 在 `window.innerWidth <= 1100` 时已折叠侧栏（主区域宽约 `1040px`），而 `21-overview.js:152` 判断的是 `G.layout.width >= 1100`，导致 `1100px` 退回单列。可适当放宽 `ov-split` 阈值（如 `>= 980`）以利用折叠后的宽度。
- **`S-2` 运行已结束时 `未完成` 空卡占位优化**：`2d-overview-dark-1600x1000-full.png` 右侧 `未完成` 在终态无未完成节点时占据 50% 宽度显示单行空态，可改为紧凑收起或合并为「运行总结/关键结论」卡。
- **`S-3` `records` 任务表对 0-stdout 纯 JSON 脚本的摘要回退**：`1d-records-dark-1280x800.png` 中 `eval_c12_silent` 与 `verify_c12_silent` 的 `结果` 列显示 `—`，可自动摘录前 2 个 KV 字段（如 `val_loss=0.94 · converged=true`）。
- **`S-4` `bars` 存在极端离群值时的可视化增强**：`1d-charts-light-1280x800-full.png` 中 `c01=18.40` 将其余 11 个候选压成极窄胶囊，可考虑在 `stems` / `bars` 支持断轴或对数刻度提示。
