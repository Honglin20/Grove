# 2027-01-01 surrogate 代理模型搜索

目标是为很慢的仿真器找到快速代理，技术路线不限，只看结果：全局排序一致性为主，逐 case 一致性为辅，各算法都要好用。沿用 Grove 任务和事件接口，基座零改动，唯一脚本是受保护评测的计分 `score.py`。发起人明确暂不做 GPU 部署/加速支线。

## 计划与进度

- [x] 角色：scout / sim_analyst / surveyor 并行情报，researcher 发散提案，explorer 实现，critic 复盘，reporter 收尾。
- [x] 发散约束：首批与早期必须覆盖未试家族（`min_families`），离冠军分支比例（`min_divergent_share`，停滞时至少一半），停滞窗口触发 Critic。
- [x] 仿真任务：Researcher 通过 `sim_jobs.json` 排队，校验留出 case，`max_concurrent_sims` 限流；`[finish]` 会终止仍在运行的仿真。
- [x] 指标与计分、合成示例、8 项专项测试、ruff。
- [ ] 真实项目试跑（发起人的无线仿真数据）。

## 必读文件

- docs/spec/method-design-principles.md
- methods/surrogate/flow.py
- methods/surrogate/metrics.py
- tests/methods/test_surrogate.py
