# Grove 基座 UX / 节点穿透 / 自适应可视化 独立盲验复验报告（Round 2）

- **复验日期**：2026-12-25
- **验收角色**：`Accept-Base-UX-Viz`（只读独立盲验，未修改 `src/`、`methods/`、`examples/`、`tests/` 任何文件）
- **复验范围**：Round 1 缺陷 `B-1`、`I-1`、`I-2`、`I-3`、`I-4`、`I-5`、`S-3`、`S-5` 回归与修复验证
- **总体结论**：**`通过`**（Round 1 全部阻塞与重要缺陷均已实测闭环，无新引入回归；仅余若干已延期非阻塞建议项。）

---

## 一、自动化测试基线输出

| 命令 | 结果 |
|---|---|
| `pytest tests/test_adaptive_suite.py tests/test_plot_panels.py tests/test_web_front_end.py tests/test_architecture_boundaries.py tests/test_architecture_layers.py -q` | `68 passed`（exit 0） |
| `/home/antigravity/.venv-grove/bin/python /tmp/grove-review/probe-base/probe_all.py` | 全部断言通过（exit 0） |
| Round 2 专项探针（`TaskLookup` / `graph` summary / 三层软链 / `table` 按钮） | `ALL ROUND-2 CHECKS PASSED`（exit 0） |

---

## 二、Round 1 缺陷闭环核验表

| 编号 | 级别 | Round 2 状态 | 验证证据与实测输出 |
|---|---|---|---|
| `B-1` | 阻塞 | **已修复闭环** | `src/grove/web/server.py:381-386` 已改调 `read_run_structured_preview`；`src/grove/web/media.py:499-509` 复用 `_validate_task_id` + `_resolve_without_symlinks(Path(run_dir), ("tasks", safe_tid))`。<br>实测：`tasks/` 软链 → `/api/task-media` **`403`**、`/api/task-preview` **`403`**（`{"error": "Symlink forbidden in path segment: 'tasks'"}`）；`task_id/` 软链与文件软链均抛 `MediaForbiddenError`；合法文件正常返回 `{"kind": "json", "path": "ok.json", "content": {"ok": True}}`。 |
| `I-1` | 重要 | **已修复闭环** | `src/grove/plot/charts/__init__.py:113-120` 在 `PanelType.TABLE` 分支注入 `<button type="button" class="btn-ctl" data-export-gt-csv="{esc(pid)}">导出 CSV</button>`。<br>实测：`probe_all.py` 中 `fallback_table_has_csv_btn: True`；15 行表格 `csv_cnt == 1`。 |
| `I-2` | 重要 | **已修复闭环** | `src/grove/web/views.py:414-417` 已判空 `candidates`。<br>实测：`TaskLookup.matching({"meta": {}})` 返回 `[]`（不再抛 `ValueError`）；`TaskLookup.matching({"name": "eval", "meta": {}})` 正确返回匹配的 1 条任务。 |
| `I-3` | 重要 | **已修复闭环** | `src/grove/web/payload.py:135-145,425-430` 与 `src/grove/web/views.py:321` 均已纳入 `PanelType.GRAPH`。<br>实测：纯 `graph` 运行 `build_run_summary` 返回 `{'progress_text': '已出结果 2 个候选', 'spark': {'points': [[1.0, 0.8], [2.0, 0.9]], 'label': 'acc', 'last': 0.9}}`；含 `kind == "summary"` 节点时被正确跳过（`['gn1']`, `count: 1`）。 |
| `I-4` | 重要 | **已修复闭环** | `src/grove/web/static/js/30-detail.js:222-225` 在 `readAfterPaint` 中对节点下已完成的其他 `kind === "script"` 任务（`.slice(0, 8)`）并行调用 `ensureTask(t.task_id, seq)`，确保非活跃 0-stdout 纯 JSON 脚本也能在 `/node/<id>` 原位展示 `silentJsonBlock`。 |
| `I-5` | 重要 | **已修复闭环** | `src/grove/plot/charts/__init__.py:113-120` 已移除重复的 `data-toggle-rows="1"` 按钮，仅保留 `_table.py` 内的一处。<br>实测：`probe_all.py` 中 `fallback_table_toggle_btn_count: 1`；15 行表格 `tog_cnt == 1`。 |
| `S-3` | 建议 | **基本修复** | `src/grove/web/static/js/24-tables.js:36` 已过滤 `<tr class="grp">` 分组行；`24-tables.js:165-166` 已使用 `CSS.escape`。遗留小细节：`24-tables.js:123` 前端兜底 `baseNodesTableHTML` 中仍保留 `<p class="gsub">` 副标题（不影响功能，可后续按 `pages.md` 清理）。 |
| `S-5` | 建议 | **已修复** | `src/grove/web/static/js/32-drawer.js:87-94` 打开抽屉后在 `requestAnimationFrame` 内主动调用 `nodeEl.focus({ preventScroll: true })`，支持直接按 `←/→` 键盘步进。 |

---

## 三、性能与回归速览

- **18 种 `PANEL_TYPES`**：全部通过 `PanelValidator` 并成功渲染。
- **500 节点 `graph` 画布**：渲染耗时 **`0.0655s`**（`< 1.0s`，HTML `572,702` bytes）。
- **自适应可视化与去重**：1D / 2D 反向 / 2D 同向 / ≥3D `views` / 方法面板去重 / 自动 `y.tail` 与 `stalls` 全部通过。
- **安全与离线归档**：路径穿越 `403`、三层软链 `403`、恶意 SVG 强制 CSP `default-src 'none'; style-src 'unsafe-inline'` + `nosniff`、超 5MB `413`、非法 `node_id` 安全返回空 JSON、离线归档 `media_data` + `node_panels` + `</script>` 转义全部通过。

---

## 四、遗留非阻塞风险与延期项（记录备查）

1. **`S-1`（延期）**：`21-overview.js:219` 含 `"pareto"` 徽标判断、`payload.py`/`adaptive.py` docstring 含 `Pareto`、`PREPARE_SKILL.md`（非 Python）含既有方法名与 `epoch`/`GPU`。
2. **`S-2`（延期）**：`_image.py:50` 占位 `src` 缺 `run_id`（因 `test_plot_panels.py:1343` 断言该格式，运行时由 `03-data.js:resolveMediaImages()` 改写）。
3. **`S-4`（延期）**：离线归档 `03-data.js:176-182` 对 CSV/TSV/JSONL 返回文本预览而非可排序表格。
4. **微细节（非阻塞）**：`24-tables.js:123` 前端兜底表仍含 `<p class="gsub">`；`30-detail.js:224` 单节点脚本任务懒加载上限为 8 个（超出时仍可点击「独立页」查看）。
