# 当前任务

按已确认的 XAI v2 方案改造 `feat/xai-method`。基线 `5ce12b5` 已同步，本地 whitebox 工作树与分支已移除。

## 状态

集中派单、全量账本、线索回传及独立审核已实现。已通过真实三集评测与归档，正在扩充六路调度与收尾测试，排查全量回归结果。

## 必读文件

- docs/architecture/2026-12-29-xai-v2.md
- methods/xai/flow.py
- methods/xai/briefs.py
- methods/xai/islands.py
- tests/methods/test_xai.py
