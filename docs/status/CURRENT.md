# 2027-01-01 surrogate 代理模型搜索

目标是为很慢的仿真器找到快速代理器或离线仿真器，技术路线完全开放，只看结果：全局排序一致性为主，逐 case、最差 10% case 与各算法一致性并重，精度为辅。严格遵循极简脚本与高自由度原则：基座零改动，全方法仅保留唯一脚本 `methods/surrogate/scripts/score.py` 用于脱离 Agent 的受保护真值计分；暂不做 GPU 部署/推理加速支线。

## 计划与进度

- [x] 角色闭环：`scout`（含真值/洗牌阴性对照）/ `sim_analyst` / `surveyor`（五类异质机理调研）开局并行；`researcher` 自主规划；`explorer` 隔离工作树实现；`monitor` 定时复查后台训练；`critic` 按需或周期并行独立复盘（无否决权）；`reporter` 收尾撰写终稿（仅此时揭晓 `report_split` 分数）。
- [x] 自由度与广度/深度平衡：移除家族配额、偏离比例和停滞强拦硬校验；在 `flow.py` 中维护根分支深度与边际收益轨迹（`branches`）、在途广度/深度分布（`search_map`）、逐 case 互补胜负（`contrast` / `worst_wins`）、跨轮战略与待探方向池（`strategy` / `frontier`）、`independent` 盲开题与 `review_cadence` 非阻塞周期复盘，兼顾快速基线、慢热深度路线培育与正交新机理拓荒。
- [x] 资源利用率最大化：慢仿真（`sim_jobs.json`）与长训练（`train_job.json`）交稿即脱离 Agent 槽位转后台运行；长训练带定时睡眠唤醒、`Monitor` / `Researcher` 早停或续训（`$SURROGATE_STOP_FILE`）、完成后自动携 `$SURROGATE_WEIGHTS` 送入正式评测，收尾带 `closing_grace` 存盘宽限期。
- [x] 指标与计分、合成无线调度示例、专项测试与 ruff 校验全部通过。
- [ ] 真实项目试跑（发起人的无线仿真数据）。

## 必读文件

- docs/spec/method-design-principles.md
- methods/surrogate/flow.py
- methods/surrogate/metrics.py
- methods/surrogate/agents/researcher.md
- tests/methods/test_surrogate.py
