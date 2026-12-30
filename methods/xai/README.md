# XAI 目标导向可解释白盒算法搜索

`xai` 面向已有参考网络 `M000`、数据和离线评测入口的项目。完全以最终指标结果为导向，探索过程不限手段——既可以分析与逆向 `M000` 的模型权重和中间激活，也可以在训练集上拟合、模仿或符号蒸馏 `M000` 的输出与子模块（提取显式公式、分段函数或可读规则），或从数据与第一性原理推导解析/迭代算法，唯一硬性要求是**最终交付的推理算法本身必须透明可解释**。最终按 Test 选出白盒冠军，如实报告它与 `M000` 的实测对比。

## 快速启动

在 Grove 源码目录执行 `pip install .` 和 `grove install`。进入目标研究仓库，用 `/grove-prepare` 选择 `xai` 或参照下例创建 `grove.yml`，再运行 `/grove`。用 `grove serve` 查看实时看板。发送 `[finish]` 可停止新增候选，等待在途工作结束并生成报告。

```yaml
method: xai
run:
  max_parallel: 12
  workspace:
    protected_paths: [evaluate.py]
inputs:
  goal: "以最终指标为导向，不限手段（逆向权重、模仿/蒸馏输出或解析推导）找到可解释的白盒算法，比较三集指标和相对 M000 的增益"
  primary_metric: nmse
  primary_direction: min
  references_policy: gated
  num_directions: 4
  max_concurrent_explorers: 8
  trial_review_every: 6
  max_candidates: 48
  eval_slots: 0
  max_deepen_streak: 100
  stagnation_patience: 3
  min_significant_gain_db: 0.15
  critic_every: 5
  max_repair: 2
```

`max_concurrent_explorers` 限制同时编码的 Explorer，`run.max_parallel` 限制全部 Agent。示例里最多 8 个 Explorer、12 个 Agent，余下的容量可供 Verifier 和 Critic 使用。`eval_slots` 单独约束候选正式评测并发，0 表示方法不另设上限。内部试验和正式评测都应申请 `eval_resources` 中指定的硬件资源。

## 从第一批假设到多轮复盘

1. **Scout** 读仓库、参考模型 `M000`（结构、权重与激活）和 Train 数据，在 `contract.json` 绑定评测、划定 `editable_paths`，根据任务提出多条正交初始方向（可涵盖权重逆向、输出模仿/符号蒸馏、规则提取、第一性原理解析求解等）和 `mechanisms`。每个方向的 `hypothesis` 和各条 `subhypotheses` 都是独立实验。要并行 8 个 Explorer，首批至少需要 8 条可执行假设。M000 展示参考模型分析和实测结果。
2. **Explorer** 在独立工作树验证一项假设（可在 Train 上自由探测数据、分析 `M000` 权重、拟合/蒸馏 `M000` 输出或标定显式常数），自主决定继续、交稿或证伪。可提出新机理，额外发现写入 `proposal.json` 的 `leads`。交稿用 `grove_done`，空出的编码位可以直接接下一条已有假设。
3. **Verifier** 在交稿后独立检查最终推理代码的可解释性、推导/蒸馏依据、常数来源和实际机理，给出深化建议。通过后由 `run_eval.py` 正式评测 Train、Valid、Test。明确违规或运行失败才返修，受 `max_repair` 限制。
4. **Critic** 在首个白盒候选拿到正式成绩且仍有候选预算时即可启动，无需等另外 7 人。之后按储备不足、分支反馈、方向停滞或累计 `critic_every` 个新结果多轮复盘，同一时间至多一个 Critic。每轮审视报告独立归档至 `work/commons/critic_reviews/Rxx.md` 并在总览看板的「历轮审视档案」与流程页里程碑胶囊（`R01 审视`、`R02 审视`…）中完整保留可查。可新增方向、跨方向融合、用 `mechanism_aliases` 合并同义机理，保留原始核验记录。
5. **Reporter** 在候选总预算 `max_candidates` 用尽或收到 `[finish]`，且在途工作完成后汇总结果。0 表示不限制候选总数。报告给出 Valid 最佳、Test 冠军和相对 M000 的对比。

## 在同一节点里多次试验

Explorer 工单直接给出 `grove_watch` 的参数。每次改动后用 `run_eval.py --trial C001 --change "改动" --reason "依据"` 做可比验证。只在 Train 上分析原始数据、模仿/蒸馏参考模型和标定常数。每隔 `trial_review_every` 次（默认 6 次）或收益走低时复盘。只要能提出可验证的新判断，就可以继续任意多轮。收益饱和时交付最佳可复现版本，假设被推翻时写明 `outcome: disproved` 和 `mechanism_rationale`，可提前结束。

系统记录每轮实测值、历史最佳和可编辑文件快照。可用工单里的 `--restore-best C001` 主动恢复当前工单的最佳版本，未评测的修改需先处理。返修另开一段试验记录。Web 总览按节点显示试验进度，节点页显示实测和历史最佳两条曲线、改动与依据。只统计通过该入口执行的试验，私有 Train 探针不计数。正式排名只使用独立复测结果。

## 推荐、多白盒集成与渐进式去黑盒

以下是 `review_decision.json` 中的示例。`C007` 是已测且空闲的白盒精英节点（可来自本方向或跨方向全局最强候选），`C004` 是互补的已测白盒候选。调度器从 `C007` 的快照派单，并在工单中附带 `C004` 的精确提交哈希以便构建**多白盒精度加权集成、分段门控融合、多级残差级联（Residual Boosting）**或内部算子融合。

```json
{
  "recommendations": [
    {
      "direction_id": "D02",
      "parent_id": "C007",
      "inspired_by": ["C004"],
      "hypothesis": "在 Train 上用折外残差标定 C007 与 C004 的信噪比门控加权融合并叠加二阶边缘残差修正项，冲击超越 M000 的目标精度。",
      "reason": "两方案在边界与内部子载波上的误差互补。"
    }
  ]
}
```

省略 `parent_id` 时由调度器选择可用父节点。跨方向或同方向互补融合/残差级联均可由 Critic 显式指定 `parent_id` 与 `inspired_by`。指定 `M000` 可从头建树。同义标签用 `"mechanism_aliases": {"旧称": "统一名称"}` 表示，后续随时可以提出新机理。

`allow_deepen` 是 Verifier 的投入建议。合法候选照常评测和排名。反对继续的建议会结合相对父节点的正式 Valid 增益复核。连续停滞、收益低或已达到常规子节点数 `max_deepen_streak` 时，默认从 M000 换机理。若有新证据，Critic 可以在推荐中点名已测父节点，并写出 `continue_reason` 继续一次。可反复提出，但须遵守父节点独占、全局候选预算和用户收尾指令。

- **高表达力结构化白盒算子**：除闭式解析算子（`torch.fft`、`torch.linalg.solve`）与标量常数外，允许在 `Train` 上提取具有明确数学/统计含义的结构化显式算子（如经验协方差收缩 Wiener 矩阵、SVD/KLT 正交基底、1D/2D 样条与有理曲线 GAM、显式分段规则与决策树、多白盒集成与残差级联），可在 `physical_constants` 中按 `shape` + `count`（有效自由度）或 `values` 登记。
- **渐进式逐模块白盒化（Stepping Stones）**：面对复杂多模块 `M000` 时，允许中间节点先将部分子模块替换为白盒算子并显式声明 `"is_stepping_stone": true` 与 `"remaining_blackbox"`，经评测验证精度后再由子节点逐步剥离剩余黑盒模块；**仅 `100% pure_whitebox`（零黑盒层、零 `M000` 权重调用）的候选才能进入纯白盒冠军榜与最终验收交付**。
- 严禁把未经机理化简的黑盒多层神经网络权重直接硬编码进 NumPy 伪装白盒、篡改评测或探测隐藏数据。对必须禁止写入的文件，请同时配置 `run.workspace.protected_paths`。

## 数据、评测与产物

- **Train** 用于数据探测、`M000` 权重逆向与逐模块蒸馏、真实标签 $Y_{\text{train}}$ 重定标与残差级联、以及显式常数/基底标定（**以 `M000` 为参考跳板而非精度天花板**）。`gated` 模式下保留零先验第一性原理方向，并由 `Scout` 与 `Critic` 按四大正交范式象限为各方向定向路由专属 `inspired_refs` 透镜（含 `05_reverse_engineering_distillation_and_boosting.md` 逆向蒸馏与残差超越手册）与 WebSearch，防止参考资料增多后各方向趋同。`off` 禁用内置参考资料。
- **Valid** 用于选父、方向排名与停滞统计。**Test** 用于最终排名与相对 M000 的结论。三集汇总分数在搜索期间可见，原始 Valid、Test 数据不得用于探测、蒸馏或标定。由于 Test 分数参与了诊断和最终选优，报告应披露这一点。
- `scripts/run_eval.py` 是唯一的子进程脚本。支持一次返回三集的 `eval_cmd`、含 `{split}` 的命令或 `split_eval_cmds`。缺少任一集会报错。若使用一次返回三集的接口，Scout 还需提供独立的 `trial_cmd`，例如 `["$GROVE_PYTHON", "evaluate.py", "--valid-only"]`。也可显式配置 `trial_split: train_holdout`、专用 `trial_cmd` 和 `trial_notes`，固定留出一部分 Train 并从标定中排除。无安全单集命令时须补全契约，禁止回退到三集。基线固定实测。子进程默认 `OPENBLAS_NUM_THREADS=1`、`OMP_NUM_THREADS=1`，保留显式设置。
- `panels.py` 用实测分数和独立审核结果生成独占整行的三集历史最优演化轨迹、泛化对比、方向归因、历轮 Critic 审视档案和单根多方向白盒演化树。

运行目录位于 `.grove/runs/<run_id>/`。

| 路径 | 内容 |
| --- | --- |
| `work/commons/problem_anatomy.md` | 仓库、训练数据与参考模型权重/输出分析 |
| `work/commons/ledger.json` | 全量节点、三集分数与增益、审核结论、谱系、提交线索、待派假设及历次复盘 |
| `work/commons/strategic_review.md`、`work/commons/critic_reviews/Rxx.md` | 最近一次及历轮 Critic 瓶颈审视与规划档案 |
| `tasks/<id>/trials.json`、`work/trials/<候选>.json` | 本工单的试验历史及节点最新一轮工单的看板数据 |
| `tasks/<id>/verification.json` | 独立审核证据和分支潜力判断 |
| `work/evals/<id>/eval_result.json` | 实测的三集原始指标与 dB |
| `work/reports/final_digest.json` | 统计、比较表与最终冠军 |
| `work/FINAL_WHITEBOX_ALGORITHM.md` | 最终报告 |
