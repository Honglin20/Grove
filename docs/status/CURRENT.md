# 当前任务

实现 XAI Scout 的评测入口适配、分集记录和 Explorer 的 Test 限制。

## 状态

已完成并验证：Scout 入口绑定、受管调用拦截、可选原生 Python 记录、分集看板、旧契约兼容与工单去 Test 化。合成项目 2 次 Train、5 次 Valid，Test 全部在启动前拒绝；终端直调原生入口的独立测试通过。

## 必读文件

- docs/architecture/2026-12-29-xai-eval-entry.md
- methods/xai/flow.py
- methods/xai/scripts/run_eval.py
- src/grove/runtime/_engine_watch.py
- tests/methods/test_xai.py
