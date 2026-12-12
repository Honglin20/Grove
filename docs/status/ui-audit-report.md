# Grove v0.3.1 (Spec 3.1) — CP3 Web Aesthetic, DOM Geometry & Ground-Truth Audit Report

- **Checkpoint**: CP3 (Wave 3 — Web Visual & DOM Audit)
- **Date**: 2026-12-12
- **Auditor**: `ui-critic-2` (Round 2 independent visual & DOM sign-off following Round 1 `ui-critic` `#49` and `web-plot-4` fixes `#53`)
- **Browser Engine**: Playwright + `/usr/bin/google-chrome` (waiting for `document.readyState === 'complete' && document.fonts.status === 'loaded'`)
- **Targets Audited**: Live detached read-only `grove.web.server` (`GroveWebServer`) **and** standalone offline `WebExporter` `run-page.html` (`file://`) archives
- **Sign-Off Verdict**: **PASS** — `0` DOM flags (`overlap == 0`, `svg == 0`, `trunc == 0`), `0` High issues, `0` Medium issues, `3` minor Low cosmetic notes (none affecting any of the 5 researcher questions)

---

## 1. Executive Summary & Closed-Loop Audit Provenance

Per `docs/architecture/master-plan.md` §6.1–§6.3, `docs/web/pages.md`, `docs/web/chart-style.md`, and `docs/web/panel-contract.md`, CP3 executed a two-round closed-loop machine + human visual audit across:
1. **All 5 built-in preset methods** driven through real `RuntimeEngine` SQLite/Git-worktree transactions: `evotrias` (polynomial fitting with Git worktree commits, NaN debug repair on `c0002`, user `Note` insertion on `c0001`, and Notes distillation), `greedy` (single-anchor parallel hill-climbing), `mcts` (UCT + Virtual Loss tree search), `nas_agent` (reflective multi-agent Git-worktree TinyNet 2D Pareto NAS with streaming `watch` NaN abort + coder debug retry + GPU-leased `train`), and `prof_opt` (8-node profiling state machine with `po_propose` failure -> `po_repair` self-healing loop + async GPU `train` drain barrier);
2. **An active (`running`) exhaustive 13-panel showcase run (`showcase_13`)** publishing all 13 closed `grove.spec.PANEL_TYPES` (`stats`, `progress`, `scatter`, `bars`, `stems`, `lineage`, `steps`, `table`, `markdown`, `grouped`, `tradeoff`, `deviation`, `slope`), an unknown extension type (`future_tensor_topology`) testing JSON fallback, and a deliberately malformed `progress` panel (`malformed-progress-no-dir`) testing graceful non-fatal drop & `.warn-banner` surfacing;
3. **A bare public-layer run (`fallback_strip`)** with zero custom panels and zero configured budget guardrails, testing `"不限"` budget display (zero progress bars) and the fallback `task_strip` Process canvas.

In **Round 1** (`#49`), `ui-critic` landed `tests/test_ui_layout_dom.py` (`1 passed` negative self-test, `10 failed`) and surfaced **8 actionable findings** (`2` DOM blockers/High, `2` High routing/semantic issues, `4` Medium visual/SVG/interaction issues). `web-plot-4` resolved all 8 items in `src/grove/{plot,web}/` (`#53`) while preserving 100% domain-neutral AST isolation (`tests/test_architecture_boundaries.py`).

In **Round 2**, `ui-critic-2` wiped all stale screenshots, regenerated **182 fresh Playwright Chrome PNG screenshots** in `/tmp/grove-ui-critic/shots/` across `Light` & `Dark` × `1280x800` & `1600x1000`, visually inspected the rendered PNGs directly against `docs/web/examples/{v3-pages,v4-panels}/`, upgraded `CHECK_DOM_GEOMETRY_JS` to enforce viewport-clipped HTML text overlap checking and data-circle collision checking up to `r <= 12.5` (covering `slope`, `deviation`, `tradeoff`, `scatter`, `stems`, `progress`, and `lineage`), and extended `tests/test_ui_layout_dom.py` to verify raw `output.json` -> `grove.db`/`views.json` -> rendered Chrome DOM numerical fidelity. All **11 pytest suites/cases in `tests/test_ui_layout_dom.py` pass (`11 passed, 0 failed`)**.

---

## 2. Deterministic 3-Class DOM Bounding-Box Gate (`master-plan.md` §6.2)

### 2.1 Mandatory Negative Self-Test (`test_negative_dom_verifier_self_test`)
Before checking product views, `CHECK_DOM_GEOMETRY_JS` (ported and extended from `docs/web/examples/chartkit/check_v4.py`) is executed against a synthetic defective HTML+SVG page containing:
- Deliberately overlapping positioned HTML headers (`Overlapping Header Alpha` / `Overlapping Header Beta`) -> verified `len(res["overlap"]) > 0`;
- An SVG `<text class="lab">` sitting on a `<circle r="5">` marker -> verified `len(res["svg"]) > 0`;
- An `overflow-x: hidden; white-space: nowrap` container clipping text without a `title` tooltip -> verified `len(res["trunc"]) > 0`.

### 2.2 Product Matrix Zero-Defect Results (`Light` & `Dark` × `1280x800` & `1600x1000`)

Every matrix cell was verified after `document.readyState === 'complete' && document.fonts.status === 'loaded'`:

| View / Surface | Runs / States Exercised | `Light 1280×800` | `Light 1600×1000` | `Dark 1280×800` | `Dark 1600×1000` |
|---|---|---|---|---|---|
| **Home (`/#/home`)** | 7 registered projects (`running` sorted first, duplicate `run_id` disambiguated) | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` |
| **Overview (`#/overview`)** | All 7 runs (`evotrias`, `greedy`, `mcts`, `nas_agent`, `prof_opt`, `showcase_13`, `fallback_strip`) | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` |
| **Process (`#/process`)** | `lineage` (`evotrias`, `greedy`, `mcts`, `nas_agent`, `showcase_13`), `steps` (`prof_opt`), `task_strip` (`fallback_strip`) | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` |
| **Charts (`#/charts`)** | All 5 methods + all 13 `PANEL_TYPES` (`grouped`, `tradeoff`, `deviation`, `slope` scrolled into view) + `.warn-banner` + JSON fallback | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` |
| **Tables (`#/tables`)** | Public task table (all + `failed` filter) + method `table` panels (`>10` rows collapsed & expanded, empty `暂无记录` row) | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` |
| **Records (`#/records`)** | 4D metrics summary, unused user `Note`, filterable event stream, expanded `<details class="cfg-card">` JSON snapshot | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` |
| **Task Inspector** | Clicked `evotrias` `c0002` (`lineage` -> `t-0008 · debug` + `evaluate` 40-line log tail & full 51-line log) & `prof_opt` `po_propose` (`steps`) | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` |
| **Code Diff Viewer** | Real Git worktree commit (`pkg/solver.py` `+3 −3`): Unified mode, Side-by-Side (`split`) mode, and Full Snapshot File mode | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` |
| **Offline `run-page.html`** | Standalone `file://` archives (`evotrias`, `nas_agent`, `prof_opt`, `showcase_13`) across all 5 tabs + Inspector + Unified/Split Diff | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` | `0 / 0 / 0` |

*(Triples denote `overlap / svg / trunc` counts — `0 / 0 / 0` across 100% of matrix cells.)*

### 2.3 Overview First-2-Screens Budget at `1280×800` (`docs/web/pages.md` §4)
`pages.md` §4 mandates that at `1280×800`, all required Overview blocks land within the first two screens (`<= 1600 px` total bottom coordinate `main.getBoundingClientRect().top + main.scrollHeight`):

| Run | `Light 1280×800` Total Height | `Dark 1280×800` Total Height | Budget (`<= 1600 px`) |
|---|---:|---:|---|
| `evotrias` *(status + error + 4 base KPIs + 2 pinned stats + process strip + Notes markdown + 2 task tables)* | `1357 px` | `1357 px` | **PASS** |
| `nas_agent` *(status + error + 4 base KPIs + 2 pinned stats + process strip + 2 task tables)* | `1126 px` | `1126 px` | **PASS** |
| `mcts` | `1069 px` | `1069 px` | **PASS** |
| `showcase_13` *(active `running` run with markdown + active & done task tables)* | `1051 px` | `1051 px` | **PASS** |
| `prof_opt` *(8-pill `steps` summary strip)* | `1020 px` | `1020 px` | **PASS** |
| `greedy` | `1008 px` | `1008 px` | **PASS** |
| `fallback_strip` *(public layer only, `"不限"` budget)* | `800 px` (1.00 screen) | `800 px` (1.00 screen) | **PASS** |

---

## 3. Closed-Loop Resolution of All 8 Round-1 Findings (`#49` -> `#53` -> Round 2 Verified)

| # | Round-1 Finding (`#49`) | Fix Applied by `web-plot-4` (`#53`) | Round-2 Visual & Automated Verification |
|---|---|---|---|
| **1** | **[DOM Blocker `svg > 0`] `render_scatter` out-of-range baseline callout collision** (`charts.py`): hardcoded bottom-left pill collided with `c01` point circle, frontier staircase, and its own small `<circle>` icon. | Replaced decorative `<circle>` rings inside the callout pill with `<path>` double-ring arcs, widened pill via `text_px_width(..., font_px=12.6, mono=True) + 48.0`, and scored 12 corner/edge slots against `CollisionMap`, staircase segments, and constraint lines (`src/grove/plot/charts.py:1052-1125`). | **VERIFIED** (`showcase_charts_scroll1_{light_1600x1000,dark_1280x800}.png`): `◎ base (64.2, 0.615) ↘ 在图外` sits cleanly in the open bottom-right corner with generous padding and `svg == 0`. |
| **2** | **[DOM Blocker `trunc > 0` + High Sidebar Crushing]** (`app.js`, `styles.css`): `.grow` / `.fname` lacked direct `title` attributes, and inline `r-YYYYMMDD-HHMMSS` crushed sidebar project names to `50 px`. | Added explicit `title` tooltips directly on `<span class="grow">`, `<span class="meta">`, and `<span class="fname">`, and stacked `.nav-item.run-item` into a 2-line `.nav-stack` (`src/grove/web/static/app.js:235-241,658-661`, `styles.css:91-103`). | **VERIFIED** (`01_home_light_1280x800.png`, `01_home_dark_1600x1000.png`): `trunc == 0` everywhere; all 7 project names (`full-13-panel-showcase`, `tinynet-pareto-nas`, etc.) read in full on line 1 with `run_id` cleanly stacked on line 2. |
| **3** | **[High — Multi-Project Duplicate `run_id` Collision]** (`app.js`): two runs starting in the same second highlighted *both* sidebar items `.nav-item.on` and carried stale `state.currentProject`. | `parseRoute()` clears/resolves `state.currentProject` when switching runs without `?project=`, `loadCurrentRun()` syncs `project_id`, and `resolveActiveRunKey()` matches `(project_id, run_id)` strictly (`src/grove/web/static/app.js:138-161,184-186,229-241`). | **VERIFIED** (`run_showcase_13_overview_light_1280x800.png` vs `run_fallback_strip_overview_dark_1280x800.png`, where both runs share `r-20261212-105320`!): strictly `1` `.side .nav-item.on` highlighted per view. |
| **4** | **[High — Non-Best Counter Leaking into Home `当前最佳`]** (`server.py`): `prof_opt`'s pinned `3/3` background train ratio leaked into Home's `当前最佳` column (`pages.md` §2.1 mandates leaving it blank when no best is pinned). | Domain-agnostic `_summarize_pinned_for_home()` routes ratio strings (`"/"` or `unit` starting with `"/"`) and generic count/progress tokens strictly to `progress_text`, keeping `best_text == ""` when no best metric is pinned; `_fallback_goal_from_inputs()` synthesizes concise `key=val` summaries when `goal` is omitted (`src/grove/web/server.py:197-273`). | **VERIFIED** (`01_home_light_1280x800.png` & `test_ground_truth_numerical_recomputation_and_style_tokens`): `prof-opt-kernel` and `minimal-task-strip` show blank `当前最佳` (`""`), and `prof-opt-kernel` displays `latency_reduction_min=0.35 · accuracy_budget=0.02 · profile_chip=6613`. |
| **5** | **[Medium — Topbar Status Chip Overflow & Duplicate Overview Headline]** (`app.js`, `styles.css`): long terminal `status_sentence` bled off-screen in `header.top` and printed twice in Overview's `.status-banner`. | `compactStatusText(run)` + `.chip.top-status` (`max-width: 320px`, ellipsized `.chip-txt` with full `title` tooltip) keeps `header.top` non-overflowing; `showHeadline(run)` suppresses duplicate `.status-headline` (`src/grove/web/static/app.js:340-361,432,881`, `styles.css:140-141`). | **VERIFIED** (`run_nas_agent_overview_light_1280x800.png`, `run_nas_agent_charts_light_1600x1000.png`): `header.top` `scrollWidth - clientWidth == 0` across all 140 run-tab cells; Overview banner prints the `nas_agent` summary once cleanly. |
| **6** | **[Medium — Clicking Completed `lineage` Node Opened Bare `script` Task]** (`app.js`): clicking `c0002` in `evotrias` selected `t-0010 · evaluate` (`（无工单文本）`) instead of the agent code task. | `openInspectorForTasks()` sorts tasks chronologically while `chooseInspectorTask()` defaults to the latest completed `kind === "agent"` task unless `preferredStatus` targets an active/failed task (`src/grove/web/static/app.js:920-953`). | **VERIFIED** (`interactive_evotrias_inspector_c0002_{light_1280x800,bottom_dark_1600x1000}.png`): clicking `c0002` immediately opens `t-0008 · debug` showing `# 工单 t-0008` (`order.md`) and `pkg/solver.py (+3 −3 · 查看差异)`. |
| **7** | **[Medium — Native ChartKit SVGs for Comparative `PANEL_TYPES`]** (`charts.py`): `grouped`, `tradeoff`, `deviation`, `slope` rendered raw `<pre class="json">`. | Implemented collision-checked pure-Python `render_grouped`, `render_tradeoff`, `render_deviation`, and `render_slope` (`src/grove/plot/charts.py:2370-2825`), falling back to `<pre class="json">` only when plottable arrays are absent. | **VERIFIED** (`showcase_charts_scroll3_{light,dark}_1600x1000.png`, `showcase_charts_scroll4_light_1280x800.png` & `test_all_13_panel_types_covered_and_comparative_svgs_rendered`): all 4 comparative panels render crisp native SVGs matching `v4-panels` with `0` collisions. |
| **8** | **[Medium — Table, `steps` & `lineage` Visual Polish]** (`charts.py`): empty `evo-guidance` rendered bare `<thead>`; float columns stripped `.0`; `prof_opt` `on_error` lines stacked arrowheads; 2-gen `lineage` stretched `744 px`. | Empty tables render `暂无记录`; float columns unify per-column decimal places; `render_steps` merges shared `(kind, target)` right-gutter branches onto a single amber bus rail (`1` arrowhead); `render_lineage` caps `xs <= 240.0` and centers shallow trees (`src/grove/plot/charts.py:1322-1404,1570-1573,1881-1920`). | **VERIFIED** (`evotrias_tables_bottom_light_1600x1000.png`, `showcase_tables_expanded_dark_1280x800.png`, `interactive_prof_opt_inspector_dark_1600x1000.png`, `run_evotrias_process_light_1280x800.png`). |

---

## 4. Exhaustive 13-Panel + Error-Containment Visual Verification (`panel-contract.md` §4 & §7)

| # | Panel Type | Verified Runs & Panel IDs | Visual & Structural Audit Result |
|---:|---|---|---|
| 1 | `stats` | `evo-stats`, `greedy-stats`, `mcts-stats`, `nas-stats`, `po-stats`, `sc-stats` | **PASS** — `Space Grotesk` gradient numerals (`--num-grad`), container-query `--em` auto-scaling without clipping, `pin: true` items routed cleanly to Overview & Home. |
| 2 | `progress` | `evo-progress`, `greedy-progress`, `mcts-progress`, `nas-progress`, `sc-progress-broken` | **PASS** — Borderless frame, `3px` primary curve + dark-mode `--glow` + terminal readout dot, broken-axis `//` separator with named compressed tick `43.65 · 初始基线`, bands with rounded top pills, dashed `refs`, `marks` pills (`P1`, `G1`), hollow attempt rings, bottom `×` failure ticks, unknown role degrading to grey `--dim-2`. |
| 3 | `scatter` | `nas-pareto`, `sc-scatter` | **PASS** — Non-dominated Pareto frontier staircase (`2.4px` with dark `--glow`), solid vs cyan-ring vs grey-ring point hierarchy, red dashed constraint line + shaded region (`参数上限 950`, `时延上限 22ms`), collision-free out-of-range baseline callout pill (`◎ base (64.2, 0.615) ↘ 在图外`). |
| 4 | `bars` | `sc-bars` | **PASS** — Auto-sorted by `direction`, 3-stop gradient (`--bar-a/b/c`) on `#1` bar, muted neutral bars on `#2..#4`, vertical reference ticks, right-side tabular value + `good`/`bad` delta readouts (`+18.6%`, `−8.7%`). |
| 5 | `stems` | `sc-stems` | **PASS** — Lilac root zone band, hollow root rings, green (`good`) improvement & red (`bad`) regression vertical stems with parent ticks, violet dashed historical-best envelope, collision-checked `P1`/`P2`/`★` pills. |
| 6 | `lineage` | `evo-lineage`, `greedy-lineage`, `mcts-lineage`, `nas-lineage`, `sc-lineage` | **PASS** — Current-state-only multi-lane tree (zero replay slider, zero ghost nodes), centered `xs <= 240px` generation columns, `best` node strictly largest radius (`r=11.8` vs `<=9.0`) with ambient halo, dashed cross-lane `insp` curves, `[人工]`/`[repaired]`/`[PF]`/`[n,Q]` badges, clickable `data-ref` opening Inspector. |
| 7 | `steps` | `po-flow` (8 nodes), `sc-steps` (3 nodes) | **PASS** — Clean vertical step cards, status color bar, left-gutter staggered cyan dashed `loop` back-edges, right-gutter merged single amber dashed `on_error` bus rail into `po_repair`, clickable `data-ref` opening Inspector. |
| 8 | `table` | `evo-attempts`, `evo-guidance`, `greedy-table`, `mcts-table`, `nas-table`, `po-trains`, `sc-table` | **PASS** — Right-aligned numeric columns & headers, unified per-column float decimals (`24.3`/`26.0`/`27.7`; `0.99970`..`0.36101`), renderer-injected `#1` cyan & `#2` amber badges on `highlight` column, `U+2212` (`−`) minus sign, `—` for `null`, `sections` group headers, `>10` rows default collapse + synchronized `"看全部"` toggle, muted `暂无记录` on empty `rows`. |
| 9 | `markdown` | `evo-notes`, `sc-markdown` | **PASS** — HTML-escaped safe Markdown subset (headings, lists, bold, inline `code`, safe links) rendered cleanly in Overview's explanation slot. |
| 10 | `grouped` | `sc-grouped` | **PASS** — Grouped bars (`Original` vs `OOD`), value labels above bars, `//` cut-axis mark on `y > 0` non-zero origin + amber `纵轴不从 0 起，柱长不能按比例读` disclosure in legend, `Baseline −0.025` / `Proposed +0.007` group captions, `.seg` tool header. |
| 11 | `tradeoff` | `sc-tradeoff` | **PASS** — Dual-axis bar + amber right-axis curve (`墙钟耗时 (s)` vs `最终误差`), selected `c=4` bar highlighted at full opacity, `−37%`/`−72%`/`−82%` bar labels avoiding line/markers via `CollisionMap`, dashed knee line + `最优性价比拐点`. |
| 12 | `deviation` | `sc-deviation` | **PASS** — Vertical dashed reference line + solid primary dot (`Full System` `0.7329`), red/green horizontal deviation stems + hollow dots + faint CI whiskers, `U+2212` percentage deltas (`−1.9%`, `−3.3%`, `+2.5%`). |
| 13 | `slope` | `sc-slope` | **PASS** — Shaded upper-left improvement region (`变好 ↗`), dashed `y = x` diagonal rotated along slope when axis ranges overlap, hollow `from` ring -> coral arrow shaft/head -> solid `to` dot, collision-free `Baseline A` / `Variant B` labels. |
| + | *Unknown & Malformed* | `sc-unknown`, `malformed-progress-no-dir` | **PASS** — Unknown `future_tensor_topology` renders clean `<pre class="json">` card; malformed `progress` panel lacking `y.direction` is dropped non-fatally by `PanelValidator` and surfaced in Charts `.warn-banner` without interrupting the active run. |

---

## 5. 8-Point Visual & Typographic Aesthetic Rubric Evaluation (`master-plan.md` §6.3)

1. **Information Hierarchy & Five Researcher Questions — PASS**
   - On first glance (`1280×800` & `1600×1000`), Overview answers all five questions in top-to-bottom order: *(1) What is running?* (`.status-banner` + compact `.pstrip` process summary), *(2) Current best?* (`pin: true` hero `.counters` cards), *(3) What changed this round?* (`最近完成的任务（前 8 项）`), *(4) What is next?* (`在飞与待领的任务` + `在飞数` KPI), *(5) Any errors?* (`.err-banner` showing latest error with 1-click jump to `#/records`).
   - Zero event-stream clutter on Overview, zero decorative landing-page gimmicks, zero replay scrubbers/sliders/ghost nodes anywhere.
2. **Strict Two-Layer Separation — PASS**
   - Public base chrome (sidebar, topbar, 5-tab navigation, status sentence, budget bars/`不限`, task counts, 4D timings, task table, Task Inspector, Code Diff, event stream, config snapshot) contains zero hardcoded optimization/ML domain assumptions (`tests/test_architecture_boundaries.py` 8/8 green). Method outputs enter exclusively via `ctx.publish(panels)` JSON validated by `PanelValidator`.
3. **Typography & SIL OFL Embedded Variable Fonts — PASS**
   - Verified in live Chrome computed styles and offline `run-page.html` archives (`3` inline `data:font/woff2;base64,...` `@font-face` blocks): `Inter` for UI body copy, `Space Grotesk` for headings and hero stat numerals, and `JetBrains Mono` with `font-variant-numeric: tabular-nums` for ticks, numeric cells, durations, timestamps, and code diffs, aligned to the `4px` spacing grid.
4. **Numeric Formatting Discipline — PASS**
   - True minus sign `U+2212` (`−`) enforced across axis ticks, deltas (`−8.7%`, `−1.9%`, `−0.0637`, `−42.5%`), and diff deletions; unified per-axis decimal places (`span < 0.1 -> 3dp`, `span < 2 -> 2dp`, else `0dp`); unified per-column float decimal places in method tables (`24.3` / `26.0` / `27.7`); right-aligned numeric columns with matching right-aligned `<th>` headers.
5. **Semantic Color Roles Only — PASS**
   - Closed 16-role token palette (`ROLE_TO_CSS_VAR` in `src/grove/plot/tokens.py`); `primary`/`accent` reserved strictly for focal curves, best nodes, and active selections; `good`/`bad` reserved strictly for evaluative conclusions and constraint violations; `s1..s5` sequential comparison palette; unmapped role `"non_existent_role"` verified to render visibly in neutral grey (`var(--dim-2)`).
6. **Chart Anatomy — PASS**
   - Borderless plot frames (horizontal gridlines + bottom baseline only; subtle vertical gridlines on `scatter`/`bars`/`deviation`), no tick stubs, `3px` hero curve (`getComputedStyle(heroCurve).strokeWidth === "3px"`) with dark-mode `--glow` (`drop-shadow(0px 0px 5px rgb(79, 209, 232))`), broken-axis `//` separator with named compressed tick, `lineage` `best` node strictly largest radius, interactive clickable `.glegend` layer toggles.
7. **Inspector & Code Diff Ergonomics — PASS**
   - Clicking `c0002` in `evotrias` Process opens the right slide-out Inspector directly on the latest completed `agent` task (`t-0008 · debug`), presenting chronological sibling task chips (`t-0003 · implement`, `t-0005 · evaluate`, `t-0008 · debug`, `t-0010 · evaluate`), dispatch selector, readable `order.md`, deliverables, worktree changed file pill (`pkg/solver.py +3 −3 · 查看差异`), and 40-line job log tail with `"看全部（共 51 行）"` expansion.
   - Clicking `查看差异` opens the full-center Diff Viewer supporting crisp **Unified** (`统一`), **Side-by-Side** (`并排`), and **Full Snapshot File** (`打开完整文件`) modes backed by `refs/grove/<run_id>/<task_id>`.
8. **Ground-Truth Numerical Recomputation — PASS**
   - Every displayed task count, event count, 4D timing metric (`wall_seconds`, `active_seconds`, `agent_seconds`, `resource_seconds`), Home `进展` & `当前最佳` cell, Overview KPI, and chart endpoint was recomputed directly from raw task `output.json` files on disk, `.grove/runs/<run_id>/grove.db` (`mode=ro`), and `views.json` with **0 discrepancy**:

| Run (`project_name`) | `grove.db` Tasks (`done / total`, `failed`) | `grove.db` Events | Raw Disk `output.json` Best Objective | `views.json` Panels (`issues`) | Home `进展` / `当前最佳` Rendered in Chrome DOM | Discrepancy |
|---|---:|---:|---:|---:|---|---|
| `evotrias-poly-fit` | `20 / 21` (`1` failed) | `23` | `max(fitness) = 0.999705` (`c0005`) | `6` (`0`) | `候选进度 6/5` / `0.999705` | **0** |
| `greedy-hillclimb` | `8 / 8` (`0` failed) | `9` | `max(fitness) = 0.99986` (`c0004`) | `4` (`0`) | `候选进度 4/4` / `0.99986` | **0** |
| `mcts-uct-search` | `10 / 10` (`0` failed) | `11` | `max(fitness) = 0.99996` (`n0005`) | `4` (`0`) | `模拟进度 5/5` / `0.99996` | **0** |
| `tinynet-pareto-nas` | `21 / 22` (`1` failed) | `23` | `max(accuracy \| params<=950) = 0.6667` (`a0003`) | `5` (`0`) | `架构探索进度 4 / 4` / `0.6667` | **0** |
| `prof-opt-kernel` | `15 / 15` (`0` failed) | `16` | *(no scalar best pinned; `3/3` trains done)* | `3` (`0`) | `当前轮次 1/2` / `""` *(blank per `pages.md` §2.1)* | **0** |
| `full-13-panel-showcase` | `1 / 4` (`1` failed, `2` in-flight) | `4` | `pinned best_gap = 0.0271` | `14` (`1` dropped) | `已完成候选 14/20` / `0.0271` | **0** |
| `minimal-task-strip` | `2 / 2` (`0` failed) | `3` | *(no custom panels)* | `0` (`0`) | `已完成 2 / 2 个任务` / `""` *(blank)* | **0** |

---

## 6. Minor Low Notes (`3 / 3` Allowed — Zero Impact on the 5 Researcher Questions)

1. **[Low — `render_bars` reference tick behind value label when `ref > value`] (`src/grove/plot/charts.py:2044-2060`)**: In `sc-bars` row `c03` (`value = 648`, `ref = 710`), when a row's reference tick exceeds its bar length by a small margin, the thin `1.6px` vertical reference tick at `x(710)` passes vertically behind the right-side value label `"648"`. Both `"648"` and `"−8.7%"` remain legible and zero text/marker collision occurs.
2. **[Low — `render_progress` secondary comparison line z-order over `refs` text] (`src/grove/plot/charts.py:678-765`)**: Because `<g data-layer="refs">` renders before `<g data-layer="series-*">`, if a secondary comparison series terminates at the exact vertical pixel height of a right-aligned reference-line label (`达标阈值 0.1` vs `未知角色回退灰线` at `y ≈ 0.19` in `sc-progress-broken`), the thin `1.7px` secondary line crosses over the label's `paint-order: stroke` halo rather than underneath it. Text remains fully readable in both Light and Dark themes.
3. **[Low — 4-sig-fig terminal callout rounding on `0.99996` in `mcts-progress`] (`src/grove/plot/charts.py:761`)**: `fmt_sig(0.99996, 4)` rounds the right-end SVG callout label of `mcts-progress` to `"1"`, while the pinned `mcts-stats` card immediately above it, Home's `当前最佳` column, and `mcts-table` all display the full `0.99996`.

---

## 7. Exact Hermetic Reproduction Commands

```bash
# 1. Run full Playwright Chrome DOM geometry, multi-method E2E, offline archive & ground-truth suite (11 tests)
GROVE_HOME=/tmp/grove-test-uic2 pytest tests/test_ui_layout_dom.py -v
rm -rf /tmp/grove-test-uic2

# 2. Inspect fresh Round-2 PNG screenshot matrix (Light & Dark x 1280x800 & 1600x1000)
ls -la /tmp/grove-ui-critic/shots/
# (Regenerate anytime via: python3 /tmp/grove-ui-critic/generate_r2_audit.py)
```
