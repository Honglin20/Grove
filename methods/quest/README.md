# Quest · 第一性原理开放范式算法探索

`quest` 面向“原项目或现有最优解可能从中间假设就走偏了”的开放算法研究场景：唯一目标是**在预测期合法原始观测与锁定评分口径下，尽可能提高（或降低）可复现的主指标**。

白盒解析推导、灰盒物理先验混合、全新黑盒深度学习与跨范式融合在同一标准下同台竞争、交叉借鉴；推理耗时与模型复杂度仅作为看板上的被动学术观测指标展示在帕累托前沿图中，绝不限制或剪枝主线探索。当需要针对具体硬件压榨推理时延时，直接检出 `quest` 沉淀的优胜快照组合运行内置 [`latency_opt`](../latency_opt/README.md)。

## 独立开题和多轮实验

M000 仅供对照。只给 `idea` 的根提案默认从 `blank` 开始，沿用原始输入和评分入口，不能指定其他父代或借鉴来源。参考模式也须改变核心机制。独立工单减少对已有解法的提示，仓库内的基线文件仍可读。已通过核验的机制可反复调试、校准和融合，不设固定轮数或算法配额。

Explorer 交单后立即释放编码名额。独立 Verifier 阅读快照差异和 `research.md`，用 `direction.json` 记录结论、稳定机制名与证据。新机制用 `new`，沿用已核验父代机制用 `deepen`，基线微调、重复开题或证据不足用 `reject`。只有通过后才可派生、长训或正式评测。退回仍计入候选尝试预算。主指标只用于排名，失分后保留问题。直接证伪需提交 `mode=disproved` 和包含反例的 `reason`。

Researcher 同时检查未试方向与首版尚弱的路线。可以给 `decision.json` 附上最多两项可执行的 `backlog` 提案。候补用尽时，核验、训练及评测均不会挡住新一轮规划。确需等待时用 `wait_for` 指定在途 ID。

`work/ledger.json` 的 `branches` 记录核验后的机制、迭代深度和实测轨迹。`load` 累计可分配空槽秒、已分配槽秒，以及已完成任务的排队和运行秒数。队列等待包含宿主派发开销，不能视为硬件利用率。

按目标和证据决定研究范围。初步试验用来判断方向，关键结论须经足够验证。需要长期计算才能得到可评测产物时，沿用 `mode: train` 提交完整命令。复查间隔用于观察进展，默认不设方法级研究时限。宿主资源限制、显式预算和停止指令仍然有效。

## 快速体验

### 合成项目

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
- **后台长训托管与复查**。唯一的脚本 [`scripts/train_wrap.py`](scripts/train_wrap.py) 负责管理进程组。Explorer 移交长训后释放名额。`review_tick` 按期唤醒 Explorer，通过 `review_train` 判断继续、早停或诊断。停止请求写入 `work/attempts/<attempt_id>/stop.request`。Researcher 根据研究价值与实际资源安排候补顺序，调度器按此顺序派发有效提案。
- **双区无冲突记忆与权重 SHA256 溯源**：`work/ledger.json`、`work/research.md`、`work/training.md`、`work/knowledge/index.md` 与 `work/artifacts_manifest.json` 由状态机按确认事件独占原子生成；在途 Explorer 通过单写分片 `work/live/<cand_id>.md` 实时广播早期现象与转向声明（`pivoted_before_test` 的未测原题自动退回待验池）。所有外部大权重持久保存在免疫工作树裁剪的 `work/attempts/<attempt_id>/` 中并全量登记字节数与 SHA256。
- **学术看板与交付**：看板同步呈现核心 KPI、按范式聚类的双边谱系图（实线 `parent` 代码祖先 + 虚线 `insp` 跨路机理借用）、主指标收敛曲线、被动观测型 `Primary × Complexity` / `Primary × Latency` 帕累托前沿及几何拐点、多范式归因图与三张结构化溯源表。收尾 `Finish(task_id=...)` 直连优胜候选的干净代码快照，支持一键 `grove apply` 落地或移交 `latency_opt` 继续提速。
