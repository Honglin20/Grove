# Grove 仪表盘升级 独立 Playwright 视觉与 UX 复验报告（Round 2）

- **复验日期**：2026-12-25
- **审计角色**：只读独立 Playwright Visual & UX Auditor（未修改 `src/`、`methods/`、`examples/`、`tests/` 任何文件）
- **基线报告**：`docs/status/acceptance/2026-12-25-visual-audit-round-1.md`
- **执行环境**：`/home/antigravity/.venv-grove/bin/python` + Playwright + Google Chrome `158.0.8127.36`
- **脚本与结果**：`/tmp/grove-review/visual-audit/run_audit_r2.py`、`results-r2.json`
- **截图目录**：`/tmp/grove-review/visual-shots/r2-*.png`（共 34 张实测截图）
- **覆盖运行（真实 `RuntimeEngine` + `WebExporter` 构建）**：
  - `run-1d-rich`（`r-20261225-092405`）：1D 12 候选、断轴 `progress`、离群值 `18.40`、`bars`、`stems`、`distribution`、12 行 `base-nodes-table`、Git Diff、代理会话、2 个 0-stdout 纯 JSON 脚本、`ctx.publish_node`
  - `run-2d-pareto`（`r-20261225-092407`）：2D+3D 10 候选、3 有向指标、`ov-split`、帕累托 `scatter`、多视图 `views`、`tradeoff` 拐点
  - `run-graph-media`（`r-20261225-092408`）：Atlas 风格 `graph` 画布、`heatmap`、`distribution`、3 张真实渲染 PNG 的 `image` / `gallery`、`ctx.publish_node`（`stats` + `bars`）、Diff / 会话 / 0-stdout JSON / `#lightbox`
  - `run-banner-probe`（`r-20261225-092410`）：超长 `dropped_panel_issues` 报错横幅换行专测
  - 离线归档：`file://.../run-page.html`（`run-graph-media` 与 `run-2d-pareto`）
- **总体结论**：**`通过`**

> 结论说明：Round 1 检出的 **3 项阻塞缺陷（`B-1`、`B-2`、`B-3`）与 7 项重要缺陷（`I-1`~`I-7`）已全部实测验证关闭**；完整 **84 组矩阵全部零缺陷**（`overlap=0`、`svg=0`、`trunc=0`、`keys=0`、`console_err=0`、`pageerror=0`、`http_err=0`），`min_html_px = 12px`、`min_svg_eff_px = 11.99px`，Overview 在 `1100`/`1280`/`1600` 下全部 `<= 1600px`，交互流与离线 `file://` 归档 100% 对等。仅余数条非阻塞视觉微调建议。

---

## 一、Round 1 缺陷闭环复验表

| 编号 | 复验项 | 判定 | Round 2 实测证据 |
|---|---|---|---|
| `B-1` | `image` / `gallery` 响应式 CSS 与 `--cols:2` | **已关闭（通过）** | `graph-charts` 浅/深 × `1100`/`1280`/`1600` 全部 `trunc=0`、`h_overflow=false`；`gallery` 输出 `style="--cols:2"`，计算列宽 `209.25px 209.25px`，两张 PNG 严格水平并排（`gallery_side_by_side: true`）；`1100x800` 水合补核 `light`/`dark` 均为 `gal_sbs=True, main=1027/1027, errs=0`；点击图表图片打开 `#lightbox` 正常、`Esc` 关闭正常（`true`/`true`）。 |
| `B-2` | `heatmap` 无描边数字与深/浅可读性 | **已关闭（通过）** | 20 个 `svg text.hm-val` 全部 `stroke: "none"`；目检 `r2-graph-charts-dark-1280x800-full.png` 与 `r2-graph-charts-light-1280x800-full.png`，无任何 `2.5px` 描边黑块或白/灰双轮廓，两段式底色上的数字清晰锐利。注：脚本通过 `getComputedStyle(rect).fill` 读取 `color-mix()` 未解析为 `rgb()`，故 WCAG 数值对比度以截图目检为准，未做数值断言。 |
| `B-3` | `base-nodes-table` 方向排序、中文状态、高亮徽标、折叠搜索 | **已关闭（通过）** | `r2-1d-tables-light-1280x800.png` 实测：`验证损失 ↓` 首行为最优 `c12 = 0.94`（绿色 `.v.first` 徽标、`完成 ★`），次行为 `c06 = 1.38`（金色 `.v.second` 徽标、`完成`）；全部状态列显示中文 `完成`；折叠态搜索 `"c01"`（第 12 行最差节点）命中 **`1` 条**；清空搜索后恢复 **`10` 行**折叠态；点击排序表头正确切到 `c01 = 18.40`；`csv_btns=1`、`toggle_btns=1`。 |
| `I-1` | `progress` 里程碑胶囊优先显示短节点名 | **已关闭（通过）** | `1d`：`稳健正则初始化 -15.…`、`二阶曲率修正 -0.63`、`自适应步长微调 -0.44`、`联合残差校准最优 -0.…`；`2d`：`MicroNet-8 +0.034`、`SlimGate-12 +0.058`、`Balanced-16 +0.056`、`DenseWide-24 +0.0…`。不再出现重复的 `组 L1 · val_loss=...` / `acc=...`。 |
| `I-2` | `tradeoff` 横轴标签间距 | **已关闭（通过）** | `2d-charts`：`1280x800` 横轴相邻标签最小间距 **`36.6px`**、`1600x1000` 最小间距 **`89.8px`**（目检 `r2-2d-charts-light-1600x1000-full.png` 无贴死粘连）。 |
| `I-3` | `bars` 离群值下的小数精度 | **已关闭（通过）** | `1d-charts` 柱端值完整输出 `0.94`、`1.38`、`1.41`、`1.44`、`1.46`、`1.49`、`1.52`、`1.82`、`1.95`、`2.1`、`2.45`、`18.4`，不再全部舍入为 `1`/`2`。 |
| `I-4` | `graph` 画布（显式 `summary`、`G0` 位置、跨组避让） | **已关闭（通过）** | 目检 `r2-graph-process-dark-1600x1000.png`：① 显式 `kind: "summary"` 节点 `最终推荐` 实线边框并显示 **`推荐部署 c12`**（`g_sum_has_counts: false`, `g_sum_has_toggle: false`）；② 折叠组 `已归档探针（折叠）` 正确保留虚线计数框（`完成 2 · 进行 0 · 失败 0`）；③ 两处 `G0` 均位于各自子组顶部标题带（`top: 302`/`573`），不压节点底框、不被箭头穿过；④ 跨组长边 `c02 → c12` 以直角走廊绕行 `阶段 1` 下方，**不再斜穿卡片**。 |
| `I-5` | `_image.py` 无裸 `src` 竞态 HTTP 400 | **已关闭（通过）** | 直接校验 `/api/run` 响应 HTML：`I5_api_bare_src: false`、`I5_api_has_data_media_task: true`；新开页面加载 `graph-charts`：`I5_fresh_graph_charts_http_errs: []`；全部 84 组矩阵 `console_err=0`、`http_err=0`。 |
| `I-6` | 降级横幅 `.warn-banner` 长文本换行 | **已关闭（通过）** | `run-banner-probe` 含超长 panel_id 与超长 invalid kind 报错：`1100x800` `trunc=0`（`main=1027/1027`）、`1280x800` `trunc=0`（`main=1017/1017`）；截图 `r2-banner-light-1100x800.png` 自然折行。 |
| `I-7` | 半宽 SVG 精确宽度与 `1280x800` 右侧不裁切 | **已关闭（通过，含 1 处微调建议）** | `1280x800` 下 `hm_fit`：`gp_cw=431, gp_sw=431, svg_w=425, fits=true`；目检 `r2-graph-charts-dark-1280x800-full.png` 中 `heatmap` 全部 4 列与 `distribution` 全部 3 个箱体均完整显示、无图形裁切（注：`dist_fit` 测量 `gp_sw=458 > gp_cw=431`，多出 27px 右侧空白边距，见 `S-R2-1`）。 |
| `S-1` | `1100x800` `ov-split` 布局 | **已关闭（通过）** | `r2-2d-overview-light-1100x800-full.png` 实测并排展示 `progress` + `scatter`（`h=1278 <= 1600px`，零重叠/截断）；`1280x800` 并排（`482+482`、`h=1278`）；`1600x1000` 并排（`h=1284`）。注：自动化单次冷加载探针 `S1_2d_ov_split_1100` 抢在水合前读取返回 `{active: false}`，以 84 组矩阵及实拍截图为准。 |

---

## 二、84 组矩阵、交互流与离线归档汇总

### 2.1 全量矩阵结果（14 视图 × 浅/深 × `1100x800` / `1280x800` / `1600x1000`）

- **异常行数**：**`0 / 84`**
- **四项几何缺陷**：全部 84 行均为 `overlap=0`、`svg=0`、`trunc=0`、`keys=0`
- **运行时错误**：全部 84 行均为 `console_err=0`、`pageerror=0`、`http_err=0`
- **横向溢出**：全部 84 行均为 `h_overflow=false`
- **字号下限**：`min_html_px = 12px`；`min_svg_eff_px = 11.99px`（浮点舍入等效 `12px`）
- **Overview 两屏高度预算（`1280x800` 下 `<= 1600px`）**：
  - `1d-overview`：`1221px` ✅
  - `2d-overview`：`1278px` ✅
  - `graph-overview`：`1221px` ✅

> 审计说明：主批跑中 `r2-graph-charts-light-1600x1000.png` 单张快照抢在骨架屏水合完成前截取（`h=1000, minS=None`），已在 `1100x800` 浅/深两档显式 `wait_for_selector` 复核（均 `ov=0, svg=0, tr=0, k=0, gal_sbs=True, main=1027/1027, errs=0`）；`1600x1000` 宽屏比 `1100`/`1280` 空间更宽裕，此前 Round 1 亦已实拍验证通过。

### 2.2 交互流与离线归档对等性

| 项目 | 实测结果 | 判定 |
|---|---|---|
| `views` 静态视图切换（`2d-charts`） | `views_switch_ok: true` | **通过** |
| 里程碑点击 → `#node-drawer` → `ArrowRight` → `Esc` | `1/4` → `2/4`，`closed_esc: true` | **通过** |
| `/node/c12` 原位四页签 + 0-stdout `output_kv` + 节点面板 | `hash_unchanged: true`, `silent_json: 1`, `sj_kv_rows: 4`, `node_panel_bars: 1` | **通过** |
| 离线 `file://`（`graph` + `2d`） | 3/3 `data:` base64 PNG（`nw=480`）；`gallery` 两列并排 `true`；`geom` 四项全 `0`；`#node-drawer` 打开 `true`；`/node/c12` 图片 `3/3` + 0-stdout JSON `1`；`2d` 离线 `views` 切换 `true` | **通过** |

---

## 三、关键截图目检记录

| 截图路径 | 目检结果 |
|---|---|
| `/tmp/grove-review/visual-shots/r2-graph-charts-dark-1280x800-full.png` | **修复显著**：`heatmap` 无描边数字在深色下非常清晰；4 列与 `distribution` 3 箱体全部完整呈现；`image` 贴合卡片内宽；`gallery` 双列并排工整。 |
| `/tmp/grove-review/visual-shots/r2-graph-charts-light-1280x800-full.png` | 浅色下 `heatmap` 数字无双轮廓模糊感，全部卡片对齐利落。 |
| `/tmp/grove-review/visual-shots/r2-1d-tables-light-1280x800.png` | **`c12 = 0.94` 绿色第一、`c06 = 1.38` 金色第二、中文 `完成`**，逻辑与视觉完全一致。 |
| `/tmp/grove-review/visual-shots/r2-1d-charts-light-1280x800-full.png` | 里程碑胶囊展示短节点名，`bars` 保留 `0.94`–`2.45`–`18.4` 有效小数。 |
| `/tmp/grove-review/visual-shots/r2-2d-overview-light-1100x800-full.png` | `1100px` 折叠侧栏后 `ov-split` 并排双卡舒展，无拥挤无溢出。 |
| `/tmp/grove-review/visual-shots/r2-2d-charts-light-1600x1000-full.png` | `tradeoff` 横轴 6 个节点名间距充裕（`89.8px`），拐点 `GatedRes-14` 突出清晰。 |
| `/tmp/grove-review/visual-shots/r2-graph-process-dark-1600x1000.png` | `最终推荐` 显示 `推荐部署 c12`；`G0` 位于顶部标题带；跨组长边直角绕行 `阶段 1` 下方；折叠组 `已归档探针（折叠）` 语义明确。 |
| `/tmp/grove-review/visual-shots/r2-banner-light-1100x800.png` | 超长 `dropped_panel_issues` 文本自然折行，无横向溢出。 |
| `/tmp/grove-review/visual-shots/r2-graph-drawer-light-1280x800.png` | `#node-drawer` 无回归：步进器、脉络胶囊、核心指标、3 缩略图、`grove apply` 完好。 |
| `/tmp/grove-review/visual-shots/r2-graph-node-dark-1280x800-full.png` | `/node/c12` 无回归：节点面板、交付件、原位四页签、0-stdout `output_kv` 表均保持高完成度。 |

---

## 四、非阻塞微调建议（不构成退回理由）

- **`S-R2-1` `distribution` 半宽 SVG 右边距微调**：`1280x800` 下 `atlas-dist` 的 `.gplot` 测量 `scrollWidth=458 > clientWidth=431`（多出 27px 右侧空白边距，图形主体未裁切），建议后续将 `_distribution.py` 的最小宽度或右边距与 `canvas.py:27`（`320`）对齐。
- **`S-R2-2` `graph` 长边微调与节点副标题**：`r2-graph-process-dark-1600x1000.png` 中 `c02 → c12` 折线紧贴 `归一化分支` 左边框，后续可略增走廊外扩间距；节点卡片内 `验证损失 0.285 (基线 0...` 可简写为 `0.285 · -32.1%` 以减少省略号。
- **`S-R2-3` `progress` 胶囊长度与 `records` 摘要**：较长中文节点名 + 增量（如 `联合残差校准最优 -0.…`）在胶囊内略易截断；`records` 任务表中 0-stdout 纯 JSON 脚本仍显示 `—`，后续可摘录前 2 个 KV 字段。
