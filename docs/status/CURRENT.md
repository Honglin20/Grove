# 当前任务

按已确认的 XAI v2 方案改造 `feat/xai-method`。基线 `5ce12b5` 已同步，本地 whitebox 工作树与分支已移除。

## 状态

集中派单、全量账本、线索回传及独立审核已实现。已通过真实三集评测与归档，正在扩充六路调度与收尾测试，排查全量回归结果。

## 全量回归收尾（2026-12-29 傍晚复核，已定性完毕）

- `feat/xai-method` 已推送：`5ce12b5..0ca22ff`（v2 代码 + 验收计划 docs）。
- 隔离 3.12 QA venv（`xai-temp/testenv`）补装了 mcp 2.4.1：pyproject 要求 `mcp>=2.0`，orca-win 基环境只有 1.27.2（受 Orca 的 `mcp<1.28` 约束，**不可在 orca-win 里升级**）；用 `pip --python <venv-python> install "mcp>=2.0"` 装进 venv 自己的 site-packages。
- `test_proc_start.py` 22/22 通过——此前 full1 的 19 个 ERROR 未在隔离环境复现，属旧运行环境问题。
- `test_host_mcp_cli.py` 9/9 通过——此前 3 个失败同一根因：QA venv 缺 `mcp>=2.0`。注意 host install 从源码树运行时会给 MCP 条目写 `PYTHONPATH=<src>`（`host/claude.py`），它**覆盖**继承的 PYTHONPATH，所以靠 PYTHONPATH 注入依赖救不了 grove 派生的 MCP 子进程。
- `test_proc_watch.py`、`test_resilience_and_baseline.py` 确认批全绿；`tests/methods/test_xai.py` 全绿（首轮 3 个失败为旧进程加载，重跑即绿）。
- 仍红且定性为环境的 5 项：`test_adaptive_suite` 2 项 + `test_deliverables_media` 3 项，符号链接创建 `WinError 1314`（本机无开发者模式/管理员权限，非代码问题）。要全绿需以管理员或开发者模式单独跑这 5 项。
- 日志：`D:\Projects\grove\xai-temp\{procstart1,confirm1,symlink1,hostmcp5}.log`。

## 必读文件

- docs/architecture/2026-12-29-xai-v2.md
- methods/xai/flow.py
- methods/xai/briefs.py
- methods/xai/islands.py
- tests/methods/test_xai.py
