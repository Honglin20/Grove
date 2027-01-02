# Quest · 第一性原理开放范式算法探索

`quest` 面向“原项目或现有最优解可能从中间假设就走偏了”的开放算法研究场景：唯一目标是**在预测期合法原始观测与锁定评分口径下，尽可能提高（或降低）可复现的主指标**。

白盒解析推导、灰盒物理先验混合、全新黑盒深度学习与跨范式融合在同一标准下同台竞争、交叉借鉴；推理耗时与模型复杂度仅作为看板上的被动学术观测指标展示在帕累托前沿图中，绝不限制或剪枝主线探索。当需要针对具体硬件压榨推理时延时，直接检出 `quest` 沉淀的优胜快照组合运行内置 [`latency_opt`](../latency_opt/README.md)。

## 快速体验

在安装了 Grove 的环境中，可将零第三方依赖的合成基准 [examples/quest-synthetic](../../examples/quest-synthetic/) 复制到独立 Git 目录先做单次基线自检：

```sh
python3 evaluate.py --output-dir trial --stage valid
```

随后在支持 Grove 的宿主（Claude Code / Codex 等）中执行 `/grove` 选择 `quest` 启动研究，并通过 `grove serve` 查看实时多范式看板。运行途中可随时发送研究提示，或发送 `[finish]` / `收尾` 停止新增探索、排空在途实验并执行独立冻结复测与结题报告。

## 最小配置示例

```yaml
method: quest
run:
  max_parallel: 6
  workspace:
    protected_paths: [evaluate.py, raw_data.py]
inputs:
  goal: "从不规则带噪稀疏观测 (obs, mask, noise_std) 恢复完整物理场，最小化可复现的 NMSE。"
  evaluator: ["$GROVE_PYTHON", "evaluate.py", "--output-dir", "{output_dir}", "--stage", "{stage}"]
  evaluator_path: "evaluate.py"
  primary_metric: "nmse"
  primary_direction: "min"
  complexity_metric: "params"
  latency_metric: "latency_us"
  max_concurrent_explorers: 4
```

- **Phase-0 自适应双起点**：若 `evaluator` 留空，`scout` 会自动从仓库入口追溯原始输入与评分逻辑，在不删除（`git rm`）原仓文件的前提下建立**参考起点（`M000`）**与零原模型包耦合的**空白起点**，交由只读 `verifier` 在仓外干净沙箱核验逐样本等效性与负对照后锁定 `locked_paths`。
- **后台长训托管与定向早停**：方法仅包含唯一一个 100% 任务无关的进程组包装脚本 [`scripts/train_wrap.py`](scripts/train_wrap.py)。Explorer 冒烟确认训练启动后即可将长训移交后台并立即释放 Agent 名额；单例合并计时器 `review_tick` 按期唤醒 Explorer 短工单 `review_train` 直接作出 `continue` / `early_stop` / `diagnose` 裁决，早停通过 `work/attempts/<attempt_id>/stop.request` 安全清理训练进程组并释放 GPU。GPU 繁忙期间，Researcher 优先穿插派发白盒推导、残差探测与灰盒算子等 CPU 友好实验。
- **双区无冲突记忆与权重 SHA256 溯源**：`work/ledger.json`、`work/research.md`、`work/training.md`、`work/knowledge/index.md` 与 `work/artifacts_manifest.json` 由状态机按确认事件独占原子生成；在途 Explorer 通过单写分片 `work/live/<cand_id>.md` 实时广播早期现象与转向声明（`pivoted_before_test` 的未测原题自动退回待验池）。所有外部大权重持久保存在免疫工作树裁剪的 `work/attempts/<attempt_id>/` 中并全量登记字节数与 SHA256。
- **学术看板与交付**：看板同步呈现核心 KPI、按范式聚类的双边谱系图（实线 `parent` 代码祖先 + 虚线 `insp` 跨路机理借用）、主指标收敛曲线、被动观测型 `Primary × Complexity` / `Primary × Latency` 帕累托前沿及几何拐点、多范式归因图与三张结构化溯源表。收尾 `Finish(task_id=...)` 直连优胜候选的干净代码快照，支持一键 `grove apply` 落地或移交 `latency_opt` 继续提速。
