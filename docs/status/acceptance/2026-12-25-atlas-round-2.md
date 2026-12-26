# Grove `Atlas` 方法独立盲验复核报告（Round 2）

- **验收日期**：2026-12-25
- **验收对象**：`methods/atlas/`、`examples/atlas-synthetic/`（复核 Round 1 全部缺陷修复与端到端/边界回归）
- **验收方式**：纯只读审查 + `/tmp/grove-review/probe-atlas/round2/` 独立对抗探针与 `RuntimeEngine` + `WebExporter` 端到端实跑（未修改 `{src,methods,examples,tests}/` 任何文件）
- **总体结论**：**通过**（Round 1 的 **2 项阻塞缺陷 + 5 项重要缺陷全部复验通过**；遗留 1 处非阻塞 `[建议-2]` 键名笔误及 3 条可选增强建议，见第四节）

---

## 一、Round 1 缺陷逐项复验总表

| 编号 | 复验项 | 结论 | 独立探针 / 实跑证据 |
|---|---|---|---|
| **阻塞-1** | 阶段 A `Attention` 挂起后 `Resumed` 恢复 | **通过** | [flow.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/flow.py#L100-L107) 已增加 `if phase == "A":` 分支重置 `survey_attempts=0` 并重派 `contract_check`。实测 `before_resume_action="Attention"` → `Resumed(after=1.0)` → `survey_attempts_after_resume=0`, `after_resume_action="Task"`, `after_resume_step="contract_check"`, `after_resume_name="contract_check-3"`。 |
| **阻塞-2** | `contract_check.py` 严格契约门禁与 `latency_cmd` 实跑 | **通过** | 极简适配器（缺失 `sample_hashes`/`parity_curve`/`save_checkpoint`/`measure_latency`/`trivial_evaluate`）复跑：`returncode=1`, `passed=false`, `failed_ids=["A10","A3","A5","A7","A8"]`。实跑 `latency_cmd`：`contract_check.py` 落盘 marker=`true`, `baseline_latency=0.777`, `latency_source="latency_cmd"`；`cand_check.py`（隔离目录）落盘 marker=`true`, `latency=0.456`, `latency_source="latency_cmd"`。 |
| **重要-1** | 哈希锁完整性、git 越权检查、ONNX 状态真实性与并发去重 | **通过** | ① 篡改 `manifest.json`：`cand_check.py` 返回 `rc=1, status="violation", reason="views/manifest.json 哈希锁被破坏"`；`run_view.py` 返回 `rc=1, RuntimeError: Protocol hash lock mismatch: views/manifest.json`。② 篡改 `fidelity.json`：`cand_check.py` 返回 `rc=1, status="violation", reason="fidelity.json 哈希锁被破坏"`；`run_view.py` 返回 `rc=1, RuntimeError: Protocol hash lock mismatch: fidelity.json`。③ 自报 `--modified-files []` 但脏改 `eval.py`：`cand_check.py` 返回 `rc=1, status="violation", reason="越权修改非允许路径: eval.py"`。④ `onnx_checked=false, onnx_ok=null`（不再硬编码 `true`）。⑤ 并发同 `graph_hash` 去重：探针中 `c0001` 进 `screen`（派发 2 评估任务），`c0002` 判 `outcome="duplicate"`；真实 `E2E_dual`/`E2E_single` 中 `c0001` 放行、`c0002`/`c0003` 被标为并发重复、`c0004`–`c0006` 在 `cand_check` 被拦截。 |
| **重要-2** | 阶段 E `atlas-final-scatter` 方向与 `atlas-final-slope` 归一化 | **通过** | `E2E_dual` 实测 `atlas-final-scatter`：`x={label:"latency",direction:"min"}`, `y={label:"val_loss",direction:"min"}`, `front=true`（与 `primary_direction: min` 一致）；`atlas-final-slope`：`x`/`y` 范围统一为 `[0.0, 1.0]` 且同向归一化（`from=[0.5,0.5], to=[0.5,0.5]`，因仅 1 个有效评估候选退化至中点 0.5）。 |
| **重要-3** | 反泄漏校验（AST、`n_groups==2`、移除 `i%7` 兜底） | **通过** | `check_compute_axes_ast`：含 `random` 返回 `(false, ['禁止导入 random (line 1)', '禁止调用随机属性 .random (line 2)'])`；含 `RAW_TEST_DATA` 返回 `(false, ['禁止引用原始测试集符号 RAW_TEST_DATA (line 2)'])`；示例 `compute_axes.py` 返回 `(true, [])`。`bucket_groups`（2 组）输出 `{'train':[2,3],'val':[0,1],'test':[]}` 且 `check_no_leakage` 返回 `(false, ['唯一 group_id 数 2 < 3，无法隔离 train/val/test'])`。`views_build.py --fallback residual`（无 `residual_errors`）输出 `mode="single_view"`, `order=["R0"]`, `residual_fallback_skipped="adapter 缺少 residual_errors，已降级单视图模式"`。 |
| **重要-4** | `validate_directions` 数值证据核验 | **通过** | 传真实 `evidence_text='{"baseline_latency": 0.25, "tau": 0.42}'`：伪造数值返回 `['directions[0].evidence 含未证实数值: 999999', 'directions[2].evidence 含未证实数值: 0.8888']`；真实数值返回 `[]`。 |
| **重要-5** | `examples/atlas-synthetic/eval.py` 跨进程确定性 | **通过** | [eval.py](file:///home/antigravity/Honglin20/Grove/examples/atlas-synthetic/eval.py#L25) 改用 `hashlib.sha256`；跨 `PYTHONHASHSEED ∈ {1, 42, 12345, 999999}` 实测 `unique_outputs=1`, `all_equal=true`, `val_loss=2.205721`。`E2E_dual` 与 `E2E_single` 均稳定得出 `c0001: 2.205721`。 |
| **建议-1** | 单目标 `atlas-attempts` 裁剪空列 | **通过** | `E2E_single` 列名为 `['候选', '谱系', '方向', '父代', 'A (σ)', '最差视图', '状态']`（已移除 `"时延"` 与 `"前沿"`）；`E2E_dual` 完整保留 9 列。 |
| **建议-2** | 全局停滞选取最高 `lane_stalls` 活跃谱系 | **未生效（非阻塞）** | [flow.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/flow.py#L705) 读取了错误键名 `(s.get("plateau") or {}).get("lane_stalls")`，而状态实际键名为 `s["watch"]`（见 [state.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/state.py#L154)、[plateau.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/plateau.py#L37)）。实测 `watch.lane_stalls={"L1":0,"L2":1,"L3":3}` 时仍选中 `"L1"` 而非 `"L3"`。 |

---

## 二、Round 2 端到端实跑与回归证据

### 2.1 `RuntimeEngine` + `WebExporter` 端到端实跑（`/tmp/grove-review/probe-atlas/round2/`）
| 指标 | `E2E_dual` (`enable_latency: true`) | `E2E_single` (`enable_latency: false`) |
|---|---|---|
| `run_id` / 状态 | `r-20261225-085330` / `finished` | `r-20261225-085346` / `finished` |
| 任务统计 | `agent done=9, script done=18, script failed=3` | `agent done=9, script done=18, script failed=3` |
| 面板数 / 校验告警 | `27` / `[]` | `25` / `[]` |
| `run-page.html` | `1,220,552` bytes | `1,205,565` bytes |
| 节点面板 | `c0001.json`, `prep_survey.json`, `prep_views.json` | 同左 |
| `atlas-pareto` / `atlas-final-scatter` | `true` / `true`（`y.direction="min"`） | `false` / `false` |
| `atlas-attempts` 列数 | `9`（含 `时延` / `前沿`） | `7`（已省略空列） |
| 并发去重效果 | `c0001` 放行；`c0002`–`c0003` 并发重复拦截；`c0004`–`c0006` `cand_check` 拦截 | 同左 |
| `c0001` 完整训练 `val_loss` | `2.205721` | `2.205721` |

### 2.2 自动化测试与静态检查命令输出
```text
$ /home/antigravity/.venv-grove/bin/pytest tests/methods/test_atlas.py tests/test_architecture_boundaries.py tests/test_architecture_layers.py -q
..................................                                       [100%]
34 passed

$ /home/antigravity/.venv-grove/bin/ruff check src tests tools methods examples/atlas-synthetic
All checks passed!
```

---

## 三、原始探针关键输出摘录

```text
B1_stage_a_resume:
  before_resume_action=Attention, survey_attempts_after_resume=0,
  after_resume_action=Task, after_resume_step=contract_check, after_resume_name=contract_check-3

B2_contract_check_and_latency_cmd:
  min_adapter_rc=1, min_adapter_passed=False, min_adapter_failed_ids=['A10','A3','A5','A7','A8']
  contract_check_lat_rc=0, marker=True, baseline_latency=0.777, latency_source='latency_cmd'
  cand_check_lat_rc=0, marker=True, latency=0.456, latency_source='latency_cmd',
  onnx_checked=False, onnx_ok=None

I1_locks_git_onnx_dedup (isolated art/ dir):
  2_tamper_manifest: 1 {'status': 'violation', 'reason': 'views/manifest.json 哈希锁被破坏'}
  3_tamper_fidelity: 1 {'status': 'violation', 'reason': 'fidelity.json 哈希锁被破坏'}
  4_git_dirty_eval:  1 {'status': 'violation', 'reason': '越权修改非允许路径: eval.py'}
  run_view_tampered_manifest_rc=1, err='RuntimeError: Protocol hash lock mismatch: views/manifest.json'
  run_view_tampered_fidelity_rc=1, err='RuntimeError: Protocol hash lock mismatch: fidelity.json'
  concurrent_c1_stage='screen', concurrent_c1_eval_tasks=2, concurrent_c1_onnx=(False, None)
  concurrent_c2_outcome='duplicate', concurrent_c2_dup_logged=True

I3_anti_leakage:
  ast_random=(False, ['禁止导入 random (line 1)', '禁止调用随机属性 .random (line 2)'])
  ast_raw_test=(False, ['禁止引用原始测试集符号 RAW_TEST_DATA (line 2)'])
  ast_example_clean=(True, [])
  bucket_2groups={'train': [2, 3], 'val': [0, 1], 'test': []}
  leak_2groups=(False, ['唯一 group_id 数 2 < 3，无法隔离 train/val/test'])
  views_build_no_residual_mode='single_view', order=['R0']

I4_validate_directions:
  fake_errors=['directions[0].evidence 含未证实数值: 999999', 'directions[2].evidence 含未证实数值: 0.8888']
  real_errors=[]

I5_eval_determinism:
  unique_outputs=1, all_equal=True, val_loss=2.205721

S2_global_plateau_lane_pick:
  watch_lane_stalls={'L1': 0, 'L2': 1, 'L3': 3}, picked_stalled_lane='L1', expected='L3'
```

---

## 四、非阻塞遗留与后续优化建议

1. **`[建议-2]` 修复笔误**（[flow.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/flow.py#L705)）：将 `(s.get("plateau") or {}).get("lane_stalls")` 改为 `(s.get("watch") or {}).get("lane_stalls")`，使全局停滞准确选中 `lane_stalls` 最高的活跃谱系。
2. **`run_view.py` 缺失锁文件保护**（[run_view.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/scripts/run_view.py#L70)）：当前 `if args.lock and Path(args.lock).is_file():` 在传入 `--lock` 但锁文件被删除时会静默跳过校验，建议改为文件不存在即报错。
3. **显式 `latency_cmd` 失败语义**（[contract_check.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/scripts/contract_check.py#L195-L210)、[cand_check.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/scripts/cand_check.py#L148-L156)）：当用户显式配置了 `latency_cmd` 但该命令非零退出时，当前会静默回退 `adapter.measure_latency`；后续可考虑记录 `latency_source="adapter_fallback"` 降级或直接报错。
4. **`cand_check.py` git diff 覆盖面**（[cand_check.py](file:///home/antigravity/Honglin20/Grove/methods/atlas/scripts/cand_check.py#L32-L55)）：当前 `_git_modified_files` 仅检查 `git status --porcelain`，若后续引入“agent 在工作树内自行 `git commit`”的场景，建议叠加相对基线提交的 `git diff --name-only <base>..HEAD`。
