# Grove `Atlas` 方法独立盲验报告（Round 1）

- **验收日期**：2026-12-25
- **验收对象**：`methods/atlas/`、`examples/atlas-synthetic/`、6 个既有内置方法 `panels.py` 对齐改动
- **验收标准**：`AC-AT1`、`AC-AT2`、`AC-AT3`（参照 [2026-12-24-atlas-method.md](../../architecture/2026-12-24-atlas-method.md) 与 [2026-12-25-followup-node-ux-and-atlas-plan.md](../2026-12-25-followup-node-ux-and-atlas-plan.md)）
- **验收环境**：纯只读审查 + `/tmp/grove-review/probe-atlas/` 临时探针与 `RuntimeEngine` + `WebExporter` 端到端实跑（未修改 `{src,methods,examples,tests}/` 任何文件）
- **总体结论**：**退回**（`AC-AT1` 通过；`AC-AT2` 存在 **2 项阻塞缺陷 + 3 项重要缺陷**；`AC-AT3` 存在 **2 项重要缺陷**，修复后复验）

---

## 一、分项验收总表

| 编号 | 验收范围 | 结论 | 核心证据与关键结果 |
|---|---|---|---|
| `AC-AT1` | SDK 纯净度、Prompt 纪律、目录与 manifest 规范、`src/grove` 零硬编码 | **通过** | AST 扫描 `methods/atlas/**/*.py`：0 个越界 import（仅 stdlib、内部相对模块及 `grove.api`：`collect.py:8`, `flow.py:11`, `panels.py:13`）；`agents/*.md` 共 6 个文件，行数 25–42（≤80，合计 203 行）；`method.yml`（`spec: "3.2"`）加载校验通过；`src/grove/**` 搜索 `\batlas\b` 零命中；`tests/test_architecture_boundaries.py` 与 `tests/test_architecture_layers.py` **21/21 通过**（`atlas` 位于 `FORBIDDEN_METHOD_NAMES` 第 49 行）。 |
| `AC-AT2` | 阶段 A–E 状态机、防泄漏、冗余剪枝、回放幂等性、`RuntimeEngine` 端到端实跑 | **退回** | 状态机在正常路径下可通过 `RuntimeEngine` 从阶段 A 跑完到 `finished`（`dual` 与 `single` 均为 `39` tasks，`run-page.html` 与 `views.json` 均生成），回放幂等性与 `prune_redundant_views`（`≥4` 与 `<4` 探针）通过。但存在 **阻塞级缺陷**：① 阶段 A `Attention` 挂起后 `Resumed(after=1.0)` 返回 `[]` 永久卡死（`flow.py:100-104`）；② `contract_check.py` 对缺失 `sample_hashes` / `parity_curve` / `save_checkpoint` / `measure_latency` / `trivial_evaluate` 的极简适配器返回 `passed: True (10/10)`，且 `latency_cmd` 全程从未执行。另有 `cand_check.py` 未校验 `manifest_hash`/`fidelity_hash`、`run_view.py` 不校验哈希锁、并发去重竞态、`validate_directions` 忽略 `evidence_text`、`n_groups==2` 泄漏绕过等重要缺陷。 |
| `AC-AT3` | 单目标/双目标弹性可视化适配、节点小图与表格穿透、6 方法对齐、单元测试 | **有条件通过**（含重要缺陷） | 单目标模式（`enable_latency: false`, `latency_cmd: []`）实测**无虚假时延数值**且隐藏 `atlas-pareto` / `atlas-final-scatter`（共 26 张面板，校验 0 issue）；双目标模式正确发出 `atlas-pareto` + `atlas-pareto-tradeoff` + `atlas-progress`（含 `milestones` 与 `attempt_nodes`）+ `atlas-graph`（6 分组 12 节点）+ `atlas-matrix` + `atlas-attempts`/`atlas-final-table`（含 `row_nodes`）+ 节点面板（`c0001.json`, `c0002.json`, `prep_survey.json`, `prep_views.json`），共 29 张面板、校验 0 issue。但存在 2 项重要问题：① `atlas-final-scatter` 纵轴方向硬编码为 `"max"`，与 `val_loss` 的 `min` 相反；② `atlas-final-slope` 将 z 分数 `low_a` 与原始 MSE `full_primary` 混画于同一斜率轴。`pytest tests/methods/test_atlas.py -v` **12/12 通过（9.85s）**。 |

---

## 二、`AC-AT1` 详细核查记录

### 2.1 AST 导入纯净度（`methods/atlas/**/*.py`）
- 静态 AST 检查结果：**0 违规**。所有外部非标准库 import 仅为：
  - `methods/atlas/collect.py:8`: `from grove.api import ContextProtocol, collect_records`
  - `methods/atlas/flow.py:11`: `from grove.api import Action, Attention, ContextProtocol, Event, Finish, Method, Note, Resumed, Started, Task, TaskDone, TaskFailed`
  - `methods/atlas/panels.py:13`: `from grove.api import ContextProtocol, metric_entry`
- 动态导入核查（`importlib.util.spec_from_file_location`）：仅存在于 `methods/atlas/scripts/*.py`，用于加载同目录纯模块（`scoring.py`、`views.py`）与项目侧用户模块（`atlas_harness/adapter.py`、`compute_axes.py`），无任何 `grove.runtime` / `grove.web` / `grove.plot` 越界引用。

### 2.2 Agent 角色文档（`methods/atlas/agents/`）
| 文件 | 行数 | 上限 | 结论 |
|---|---:|---:|---|
| `architect.md` | 32 | ≤80 | 通过 |
| `data_analyst.md` | 40 | ≤80 | 通过 |
| `meta_writer.md` | 25 | ≤80 | 通过 |
| `notes_writer.md` | 30 | ≤80 | 通过 |
| `planner.md` | 34 | ≤80 | 通过 |
| `surveyor.md` | 42 | ≤80 | 通过 |
| **合计（6 个）** | **203** | — | **通过** |

### 2.3 清单与架构边界
- `methods/atlas/method.yml`：共 154 行，`name: atlas`、`spec: "3.2"`、`entry: flow.py:AtlasMethod`、`notes: accept`，参数默认值及 `output.progress` / `output.metrics` 模板完整。
- `examples/atlas-synthetic/grove.yml`：共 16 行，字段与 `method.yml` schema 一致。
- `src/grove/**` 全文检索 `\batlas\b`（忽略大小写）：`NO HITS`。
- `tests/test_architecture_boundaries.py:49` 已收录 `"atlas"` 于 `FORBIDDEN_METHOD_NAMES`；边界与分层测试 **21 passed**。

---

## 三、`AC-AT2` 探针与端到端实跑证据

### 3.1 `RuntimeEngine` + `WebExporter` 端到端实跑（`/tmp/grove-review/probe-atlas/`）
将 `examples/atlas-synthetic/` 复制为独立 git 仓库（双目标 `e2e_dual` 与单目标 `e2e_single`），驱动真实 `RuntimeEngine` 完成阶段 A–E 并执行 `WebExporter().export_run_archive(...)`：

| 检查项 | 双目标 (`e2e_dual`) | 单目标 (`e2e_single`) |
|---|---|---|
| `run_id` / 终态 | `r-20261225-084311` / `finished` | `r-20261225-084328` / `finished` |
| `grove.db` 任务统计 | `agent done=9, script done=26, script failed=4` | `agent done=9, script done=26, script failed=4` |
| `grove.db` 关键表 | `runs=1, events=40, tasks=39, dispatches=9, jobs=30` | `runs=1, events=40, tasks=39, dispatches=9, jobs=30` |
| `views.json` / `run-page.html` | 均存在（`1,305,948` bytes） | 均存在（`1,285,944` bytes） |
| `atlas/atlas_report.md` | 存在，指纹 `9611d697b2ff94fd` | 存在，指纹 `9611d697b2ff94fd` |
| `views/nodes/*.json` | `c0001.json`, `c0002.json`, `prep_survey.json`, `prep_views.json` | 同左 |
| `PanelValidator` 校验 | `[]`（0 告警） | `[]`（0 告警） |
| 离线归档关键字核查 | `Atlas 全流程拓扑画布`, `atlas-matrix`, `atlas-attempts`, `atlas-progress`, `atlas-pareto`, `node-views-z`, `node-curves`, `prep_survey` 全部为 `True` | `atlas-pareto` 为 `False`，其余同左 |
| 失败任务原因 | `cand_check-c0003..c0006` 因结构哈希重复返回 `duplicate` | 同左 |
| 自动降级记录 | `auc_untrusted`（`R0 AUC=0.5947`）+ 4 条 `candidate_duplicate` | 同左 |

> 注：在双目标与单目标运行中，`c0001` 与 `c0002` 虽然 `graph_hash` 同为 `4ecaaf426ce6316b`，但因并发派发同时通过了 `cand_check`；后续 `c0003–c0006` 被拦截。另注意到 `examples/atlas-synthetic/grove.yml` 未开启 dataset pool 配置，故本次实跑 `rdir` 下无 dataset 文件生成（`test_atlas.py:655-657` 在内存替身中验证了 `arch:*` / `eval:*` / `full:*` 记录发射）。

### 3.2 对抗性探针输出摘要
| 探针 | 实际输出 | 结论 |
|---|---|---|
| `leak_clean`（分组分桶） | `(True, [])` | 通过 |
| `leak_val_test_same_group` | `(False, ['val 与 test 共享 group_id: 1 个'])` | 通过 |
| `leak_raw_test_hash` | `(False, ['训练池与原始测试集存在 1 个相同样本哈希'])` | 通过 |
| `bucket_2groups` + `leak_2groups_check` | `{'train': [2, 3], 'val': [0, 1], 'test': [0, 1]}` → `(True, [])` | **缺陷（重要-3）** |
| `sample_index_leak_e8`（按序号轴） | `r0_auc=0.5714, auc_trusted=False, qualified_non_r0=3, preselected_ids=['R0','V01','V02']` | **缺陷（重要-3）** |
| `minimal_adapter_contract_check`（缺失 A3/A5/A7/A8/A10） | `returncode=0, passed=True (10/10)` | **缺陷（阻塞-2）** |
| `cand_check_tampered_manifest_fidelity` | `returncode=0, status="ok", onnx_ok=True` | **缺陷（重要-1）** |
| `cand_check_violation_reported`（自报越权） | `returncode=1, status="violation"` | 通过 |
| `cand_check_tampered_adapter`（篡改 `adapter.py`） | `returncode=1, status="violation"` | 通过 |
| `validate_directions_ignores_evidence_text` | 传入 `"fake_number=999999"` 返回 `errors=[]` | **缺陷（重要-4）** |
| `prune_lt4_probes`（3 探针） | 跳过剪枝并返回原因 `'存活探针 3 < 4，跳过冗余剪枝'` | 通过 |
| `prune_4_probes`（4 探针） | 剪掉 `V_dup`（τ=1.0≥0.95），保留 `R0` 与 `V_flip`（τ=-1.0） | 通过 |
| `stage_a_attention_then_resumed` | `phase_after_attention='A', attention_type='Attention', resumed_actions=[]` | **缺陷（阻塞-1）** |
| `replay_idempotency`（逐事件 JSON 往返序列化） | `traces_equal=True, state_equal=True, panels_equal=True` | 通过 |

---

## 四、`AC-AT3` 可视化与对齐核查

### 4.1 单目标 vs 双目标面板对比（实测）
- **单目标 (`e2e_single`)**：`26` 张面板。不含 `atlas-pareto`、`atlas-pareto-tradeoff`、`atlas-final-scatter`；`atlas-attempts` 中时延列全部为 `[None, None, None, None, None, None]`（无虚假时延值）。保留 `atlas-progress`（含 `milestones` 与 `attempt_nodes`）、`atlas-graph`、`atlas-matrix`（含 `row_nodes`）、`atlas-view-tau`、`atlas-view-sens`、`atlas-cat-rate`、`atlas-attempts`（含 `row_nodes`）及 `atlas-final-table`（含 `row_nodes`）。
- **双目标 (`e2e_dual`)**：`29` 张面板。在上述基础上正确增加 `atlas-pareto`（含 `node`/`group`/`feasible`/`front`）、`atlas-pareto-tradeoff` 与 `atlas-final-scatter`。
- **异常发现**：
  - `e2e_dual` 中 `atlas-final-scatter` 的 `data.y.direction` 为 `"max"`，与 `primary_direction: min`（`val_loss`）冲突；
  - `e2e_dual` 中 `atlas-final-slope` 样本为 `[{'label': 'c0001', 'from': [0.0, -0.14193], 'to': [1.0, 2.205721]}, ...]`，左端是 z 分数、右端是原始 `val_loss`，方向与量纲均不一致；
  - `e2e_single` 中 `atlas-attempts` 仍保留 `"时延"` 与 `"前沿"` 空列。

### 4.2 6 个既有内置方法 `panels.py` 对齐检查
通过 `rg` 与 `test_atlas.py::test_six_builtin_methods_panel_alignment` 核查：
- `methods/evotrias/panels.py`：已含 `milestones`、`attempt_nodes`、`nodes`、`row_nodes`。
- `methods/nas_agent/panels.py`：已含 `milestones`、`attempt_nodes`、`nodes`、`row_nodes`、`feasible`（保留不可行点且 `front=False`）。
- `methods/greedy/panels.py`：已含 `milestones`、`attempt_nodes`、`nodes`、`row_nodes`。
- `methods/mcts/panels.py`：已含 `milestones`、`attempt_nodes`、`nodes`、`row_nodes`。
- `methods/evoresearch/panels.py`：已含 `nodes`、`row_nodes`。
- `methods/genesis_nas/panels.py`：已含 `nodes`、`row_nodes`。

### 4.3 测试执行记录
- `/home/antigravity/.venv-grove/bin/pytest tests/methods/test_atlas.py -v`：**12 passed in 9.85s**。
- `/home/antigravity/.venv-grove/bin/pytest tests/test_architecture_boundaries.py tests/test_architecture_layers.py -q`：**21 passed**。
- `/home/antigravity/.venv-grove/bin/pytest tests/methods/ -q`：**183 passed**（exit code 0）。

---

## 五、缺陷清单与修复建议

### 阻塞（必须修复后复验）

1. **[阻塞-1] 阶段 A `Attention` 挂起后 `Resumed` 返回空列表，导致永久卡死**
   - **位置**：[flow.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/flow.py#L100-L104)
   - **现象**：`_resume()` 仅处理 `phase == "D"`。实测阶段 A 触发 `Attention` 后发送 `Resumed(after=1.0)`，返回 `[]`，状态停留在 `phase="A"`。
   - **修复建议**：在 `_resume()` 中增加 `if phase == "A":` 分支——重置 `survey_attempts = 0`（或保留上限说明），并重派 `_make_contract_check_task(ctx)` 或 `_make_survey_task(ctx, feedback=...)` 以验证人工修复后的适配层。同步补充对应单测。

2. **[阻塞-2] `contract_check.py` 多项契约校验静默放行，且 `latency_cmd` 从未被执行**
   - **位置**：[contract_check.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/scripts/contract_check.py#L29-L35)、[L76-L89](file:///home/antigravity/Honglin20/Grove/methods/atlas/scripts/contract_check.py#L76-L89)、[L118-L127](file:///home/antigravity/Honglin20/Grove/methods/atlas/scripts/contract_check.py#L118-L127)、[L138-L145](file:///home/antigravity/Honglin20/Grove/methods/atlas/scripts/contract_check.py#L138-L145)、[L155-L165](file:///home/antigravity/Honglin20/Grove/methods/atlas/scripts/contract_check.py#L155-L165)；[state.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/state.py#L39-L48)
   - **现象**：缺失 `sample_hashes`、`parity_curve`、`save_checkpoint`/`load_checkpoint`、`measure_latency`（双目标下）、`trivial_evaluate` 的极简适配器仍以退出码 `0` 通过 `10/10` 项校验；`grove.yml` 中的 `latency_cmd` 仅在 `state.py:43` 检查非空，从未在 `contract_check.py` / `cand_check.py` 中实际执行。
   - **修复建议**：
     - 将 A3（`sample_hashes`）、A5（`parity_curve` 或真实运行 `parity_cmd`）、A7（实际保存/加载并校验输出一致性）、A10（`trivial_evaluate`）改为**缺失即失败**（或仅在显式声明降级标志时跳过并写入 `degradations`）；
     - 双目标模式下，A8 与 `cand_check.py` 应实际调用 `latency_cmd` 或强制要求 `measure_latency` 存在且返回正有限数，否则判失败。

### 重要（建议同轮一并修复）

3. **[重要-1] 哈希锁校验（P4）不完整、越权修改仅信自报、`onnx_ok` 硬编码与并发去重竞态**
   - **位置**：[cand_check.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/scripts/cand_check.py#L69-L78)、[L129](file:///home/antigravity/Honglin20/Grove/methods/atlas/scripts/cand_check.py#L129)；[run_view.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/scripts/run_view.py#L24-L55)；[flow.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/flow.py#L760-L763)
   - **现象**：`cand_check.py` 忽略 `manifest_hash` 和 `fidelity_hash`（探针篡改后仍返回 `status="ok"`），且 `--modified-files` 取自 `hypothesis.json` 自报；`run_view.py` 无 `--lock` 校验；`onnx_ok` 硬编码 `True`；并发 `cand_check` 完成后未二次去重（实测 `c0001` 与 `c0002` 同哈希双双进入评估）。
   - **修复建议**：给 `cand_check.py` 与 `run_view.py` 传入 `--lock`、`--manifest`、`--fidelity` 并完整校验三份哈希；在 `flow.py:_handle_cand_check_result` 写入 `graph_hashes` 前检查是否已被并发候选占用，如已存在则转 `duplicate`；通过 `git status --porcelain` 或工作树文件快照核验实际修改路径；若未运行真实 ONNX 导出，应将字段改为实测布尔值或标注 `onnx_checked=False`。

4. **[重要-2] 阶段 E `atlas-final-scatter` 方向硬编码与 `atlas-final-slope` 跨量纲混画**
   - **位置**：[panels.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/panels.py#L998)、[L1045-L1046](file:///home/antigravity/Honglin20/Grove/methods/atlas/panels.py#L1045-L1046)
   - **现象**：`atlas-final-scatter` 的 `y.direction` 硬编码 `"max"`（`val_loss` 应为 `"min"`）；`atlas-final-slope` 直接连接低保真 z 分数（越大越好）与原始完整训练指标（越小越好，单位不同）。
   - **修复建议**：从 `ctx.inputs["primary_direction"]` 透传 `y.direction` 到 `_stage_e_panels`；`atlas-final-slope` 改为绘制“低保真排名 vs 完整训练排名”或将两者统一归一化/同向化后再画斜率图。

5. **[重要-3] 反泄漏校验漏洞：缺少 `compute_axes.py` AST 静态检查、`n_groups==2` 重叠漏报、序号兜底切分**
   - **位置**：[views.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/views.py#L52-L56)、[L72-L88](file:///home/antigravity/Honglin20/Grove/methods/atlas/views.py#L72-L88)；[views_build.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/scripts/views_build.py#L102-L105)
   - **现象**：`axes_compute.py`/`views_build.py` 未对 `compute_axes.py` 做 AST 检查（随机源、`raw_test` 引用）；`views.py:52-56` 在 `n_groups==2` 时将 `test` 复制为 `val` 且 `check_no_leakage` 返回 `(True, [])`；`views_build.py:105` 缺失 `residual_errors` 时按 `i % 7` 样本序号切分。此外 `examples/atlas-synthetic`（60 组）在 E2E 中默认 `r0_auc=0.5947 > 0.56` 触发了 `auc_untrusted`。
   - **修复建议**：增加对 `compute_axes.py` 的轻量 AST 检查（禁止 `random`/`raw_test`/`RAW_TEST_DATA` 等）；`check_no_leakage` 显式检查 `val & test` 索引交集，对 `n_groups < 3` 明确降级为单桶/警告而非静默通过；移除 `i % 7` 兜底，改为直接降级 `single_view_mode`。

6. **[重要-4] `validate_directions` 忽略 `evidence_text` 数值核验**
   - **位置**：[scoring.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/scoring.py#L279)、[L305](file:///home/antigravity/Honglin20/Grove/methods/atlas/scoring.py#L305)
   - **现象**：`_ = evidence_text`，实测虚构数字 `"fake_number=999999"` 返回 `errors=[]`。
   - **修复建议**：若传入非空 `evidence_text`，提取 `evidence` 中的数值 token 并核验是否在证据文本或允许误差范围内出现；同时在 `flow.py:_done_plan_lineages` 传入序列化的视图/标定证据摘要。

7. **[重要-5] `examples/atlas-synthetic/eval.py` 跨进程非确定性**
   - **位置**：[eval.py](file:///home/antigravity/Honglin20/Grove/examples/atlas-synthetic/eval.py#L24)
   - **现象**：`hash(args.cand_id) % 2 == 0` 受 `PYTHONHASHSEED` 影响，实测 `dual` 与 `single` 中同一 `c0001` 完整训练结果为 `2.205721` vs `2.199817`。
   - **修复建议**：替换为确定性的 `hashlib.sha256(args.cand_id.encode()).digest()[0] % 2 == 0`。

### 建议（体验与文档一致性优化）

- **[建议-1] 单目标模式裁剪空列**（[panels.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/panels.py#L805-L836)）：`dual=False` 时 `atlas-attempts` 可移除恒为 `None` 的 `"时延"` 列与恒空的 `"前沿"` 列。
- **[建议-2] 全局停滞退休谱系策略**（[flow.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/flow.py#L674)）：全局停滞触发 `meta` 时 `or act_ids[0]` 改为选取 `lane_stalls` 最高或最久未改进的活跃谱系。
- **[建议-3] 补全节点面板与成本预估一致性**：
  - 增加 `prep_calib` 节点面板及阶段 E 完成后对入选候选节点面板的回写；
  - `prep_views` 的 `r0_auc` 不宜标为 `direction="min"`（理想值为 `0.5`）；
  - `calib.py:159-164` 自动缩减后同步重算 `cost_plan["est_hours"]`，且按架构文档 5.C7 在 `seeds=1` 时为 `R0` 保留 2 个 seed；
  - `examples/atlas-synthetic/grove.yml` 可考虑开启 dataset pool 配置以演示 `arch/eval/full` 落盘闭环。
