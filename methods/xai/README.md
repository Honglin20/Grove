# XAI：面向超越神经网络精度的多方向纯白盒可解释算法发散发现引擎

`xai` 是 Grove 内置的**目标导向纯白盒算法发现方法**，专为无线通信接收机（如类 DeepRx、Transformer/Attention 信道估计与均衡器）及科学信号处理模型的**纯白盒化与精度破顶**设计。方法不预设任何死板代码模板，由 Agent 自主勘察目标仓库代码、前向物理方程、`train` 数据统计特征与参考神经网络（`M000`）内部机理，满载利用 CPU/GPU 高并发探索多条正交数学方向，直至找到 **100% 纯白盒、物理数学机理完全透明可解释、且在权威 `Test` 集上精度（NMSE）超越参考神经网络**的算法。

---

## 1. 快速启动与 `grove.yml` 配置示例

在 Grove 源码目录执行 `pip install .` 与 `grove install`。进入目标研究仓库后启动 Claude Code，运行 `/grove-prepare` 选择 `xai` 生成配置（或直接创建 `grove.yml`），随后运行 `/grove` 启动探索，并通过 `grove serve` 打开实时学术看板。运行过程中可随时发送 `[finish]` 让 Grove 等待在途评测完成并生成终版学术报告。

```yaml
method: xai
run:
  max_parallel: 8
inputs:
  goal: "自主剖析仓库前向信号模型与参考神经网络机理，找到权威 Test 集 NMSE 超越神经网络 M000 且强外推的 100% 纯白盒可解释算法"
  primary_metric: "nmse"
  primary_direction: "min"
  metric_scale: "auto"
  references_policy: "gated"       # 防先验锚定：半数方向纯第一性原理零参考推导，半数方向按实测症状开放 WebSearch + 方法论透镜
  num_directions: 4                # 同时保持活跃并行的正交数学方向数
  max_candidates: 48               # 设为 0 可不限轮次持续冲顶，直至人工发送 [finish]
  max_concurrent_explorers: 6      # 并行白盒算法设计与 train 微实验 Agent 上限
  eval_slots: 0                    # 0 = 不设方法级上限，满载利用多核 CPU / 多卡 GPU 并发评测
  max_whitebox_params: 64          # 允许的显式命名物理标量常数上限（严防暗藏高维黑盒权重矩阵）
  max_deepen_streak: 2             # 单父节点最多允许派生的渐进深化子代数（硬锁死小修小补）
  stagnation_patience: 3           # 连续未获 >= min_significant_gain_db 突破即触发强制跳框或淘汰
  min_leap_novelty: 0.32           # genesis / paradigm_leap 要求的最低 AST 结构跳出相异度
  min_significant_gain_db: 0.15    # 判定为显著机理突破的单步增益阈值（dB）
  critic_every: 5                  # 每完成 5 个白盒评测触发一次 Critic 全局瓶颈审视与新方向挖掘
  execution_notes: >-
    本机/集群 CPU 与 GPU 算力充足，鼓励在纯白盒算法中使用 float64/complex128 批向量化精确矩阵分解（torch.linalg / torch.fft）。
```

- 若仓库已有固定评测命令，可显式填写 `eval_cmd`、`editable_paths`、`fixed_paths` 与 `hidden_test_paths`；留空时由 Stage-0 `scout` 自动识别并在 `<work_dir>/harness/` 下构建只读评测包装脚本，绝不篡改原仓库评测代码与数据。

---

## 2. 严格的 `Train / Valid / Test` 三集合科学防火墙（最终以 `Test` 为准）

`xai` 从契约校验、搜索提示词隔离到终版报告全程执行严格的三集合职责分离，杜绝测试集信息泄漏与过拟合：

| 数据集合 | 访问权限与角色定位 | 科学准则 |
| :--- | :--- | :--- |
| **`Train` 训练集** | **Agent 机理剖析与物理常数标定沙箱** | `scout`、`explorer`、`critic` 的所有数据分布探测、`M000` 最差 15% 误差切片分析及物理常数标定（最小二乘变量投影 + `L-BFGS` + 3 子折稳定性检验）**仅允许在 `train` 上运行**。 |
| **`Valid` 验证集** | **Grove 自动化演化择优基准** | 客观评测器依据 `valid` 分数驱动方向排行榜、局部最优停滞判定、MAP-Elites 归档与纯白盒冠军候选锁定；严禁在 `valid` 上拟合常数。 |
| **`Test` 测试集** | **全程密封（`hidden_test_paths`）· 最终权威裁判** | 探索与审视阶段对所有 Agent **100% 密封禁读**，搜索简报中不暴露任何 `Test` 分数；仅由只读评测器客观记录，**最终实验结论及纯白盒是否超越参考神经网络 `M000` 严格以 `Test` 集表现为唯一权威标准**（同时在报告中审计 `Valid → Test` 泛化与外推一致性）。 |

---

## 3. 硬性防局部最优机制（拒绝单一框架无休止小修小补）

1. **单节点深化配额硬锁（`max_deepen_streak`）**：每个候选节点最多允许派生 `max_deepen_streak`（默认 `2`）次渐进深化（`deepen`）；若深化步增益 `< min_significant_gain_db`，该局部盆地立即标记耗尽封锁，严禁反复微调正则系数或窗口大小。
2. **干净快照强制跳框重构（`paradigm_leap` + AST 结构门控）**：当某方向局部配额耗尽或连续停滞时，新工单自动**重置回干净基线 `M000` 快照**（剥离旧代码路径依赖），并把旧方案列入禁用列表；`cand_gate.py` 计算 AST 结构相异度，若低于 `min_leap_novelty`（默认 `0.32`）或复现禁忌盆地，直接打回重设计。
3. **底层算子级跨方向融合（`synthesis`）**：自动配对7维算子画像余弦距离最远的异构方向精英进行算子级数学统一（如在最优限带子空间内嵌入闭环不确定度迭代），严禁 `w*y1 + (1-w)*y2` 式的低效输出线性拼盘。
4. **`Critic` 残差盲区诊断与死胡同淘汰重开**：定期或遇停滞时由 `critic` 在 `train` 上对比最佳纯白盒与 `M000` 残差，淘汰触及理论偏差上限的死胡同方向（`retire_directions`），提炼验证通过的算子沉淀至 `commons/whitebox_ops.py`，并开辟全新正交数学方向（`new_directions`）。

---

## 4. 防先验锚定（Anti-Anchoring）与 `references/` 诊断方法论透镜库

为防止内置知识库把 Agent 限制在少数几种固定教科书算法上，`xai` 采用**数据第一性优先 + 双认识论分流（`references_policy: "gated"`）**：

- **零先验代码与数据先行（Zero-Prior Wave）**：Stage-0 `scout` 与每一轮 `explorer` 必须**先读仓库前向代码并在 `train` 张量上实测线性度、奇异值谱衰减、边界泄漏、非高斯重尾与 `M000` 误差切片**，任何与实测数据矛盾的教科书假设必须立即舍弃。
- **双认识论并行轨道（`first_principles` vs `open_literature`）**：
  - `first_principles` 轨道（默认占半数方向）：完全屏蔽 `references/`，纯从仓库前向物理方程与 `train` 实测统计量出发做第一性原理数学构造与逆问题推导；
  - `open_literature` 与 `paradigm_leap` 轨道：将 `methods/xai/references/` 严格定位为**开放症状诊断透镜（绝非封闭算法菜单）**，强制结合开放 `WebSearch` 跨应用数学、逆问题、谐波分析与统计信号处理文献挖掘针对性新算法。
- **内置 5 篇高密度诊断与数学方法论参考（`methods/xai/references/`）**：
  - `00_escape_local_optima_playbook.md`：第一性原理六问、实测残差症状到异构白盒范式的跳出矩阵与算子融合规范；
  - `01_neural_receiver_mechanistic_equivalence.md`：DeepRx / ResNet / Linear & Softmax Attention / FFN 的精确数学等价逆向与白盒超越机理；
  - `02_exact_spectral_subspace_and_bayesian_solvers.md`：`complex128` 精确求解、去噪 OAS 协方差收缩、Van Loan–Pitsianis 多秩 Kronecker 分解、2D Slepian/DPSS 限带基与多假设 `GMM-MMSE`；
  - `03_closed_loop_iterative_and_robust_whitebox.md`：全网格软虚拟导频误差方差传播闭环（`JCEDD`）、腔方差期望传播（`EP`）、无发散 `OAMP`、`MMSE-IRC` 白化、复数 Student-$t$ `IRLS` 与 Bussgang/CPE 非线性补偿；
  - `04_probing_and_constant_calibration.md`：`train` 集 `M000` 最差 15% 切片剖析、变量投影 + 多起点 `L-BFGS` + 3 子折常数稳健标定与纯白盒 GPU 向量化编码规范。

---

## 5. 100% 纯白盒硬门禁保证

每个候选在进入客观评测前均须通过 `scripts/cand_gate.py` 静态 AST 与纯度门禁：
- **鼓励使用**：`torch`、`torch.linalg`（`solve`/`cholesky_ex`/`eigh`/`svd`/`lstsq`）、`torch.fft`、`torch.special`、`numpy`、`scipy` 等 GPU/CPU 批向量化精确数学运算，以及不超过 `max_whitebox_params` 的显式物理命名常数。
- **严厉禁止**：任何黑盒神经网络层（`nn.Linear`、`nn.Conv*`、`nn.MultiheadAttention`、`nn.Transformer*`、`nn.LSTM/GRU`、`nn.LayerNorm` 等）、高维权重矩阵字面量、推理期加载权重文件（`torch.load`/`.pt`/`.ckpt`/`.safetensors`）或推理期调用参考模型 `M000`。

---

## 6. 学术看板与运行产物结构

运行 `grove serve` 可实时查看多维学术研究看板：
- **`Train / Valid / Test` 精度演进与超越 `M000` 轨迹**（含线性指标与学术 `10*log10` dB 增益对照）；
- **奥卡姆简洁度–精度（MDL / Parsimony）Pareto 前沿**（显式物理常数个数 + AST 复杂度 vs 精度增益）；
- **正交数学方向排行榜**（各方向认识论轨道、活跃/淘汰状态、跳框次数与最佳候选）；
- **7 维白盒算子归因画像与 MAP-Elites 生态矩阵**（频谱正交基、精确子空间分解、协方差收缩、贝叶斯混合、闭环反馈迭代、非高斯鲁棒统计、解析非线性）；
- **冠军纯白盒算法完整数学方程与物理常数词典**。

每次运行产物保存在 `.grove/runs/<run_id>/` 下：

| 路径 | 内容说明 |
| :--- | :--- |
| `work/FINAL_WHITEBOX_ALGORITHM.md` | 最终纯白盒冠军算法完整数学方程、物理常数释义及 `Train / Valid / Test`（以 `Test` 为准）权威对比报告 |
| `work/commons/problem_anatomy.md` | Stage-0 仓库信号前向机理、`train` 统计特征与参考神经网络 `M000` 解剖图谱 |
| `work/commons/whitebox_ops.py` | 跨方向沉淀复用的已验证纯白盒向量化数学算子库 |
| `work/commons/strategic_review.md` | `Critic` 阶段性残差盲区诊断、局部最优禁忌表与新方向挖掘蓝图 |
| `work/commons/bulletin.md` | 跨方向候选评测实时战报流水 |
| `work/gates/` & `work/evals/` | 各候选纯白盒门禁审计 JSON 与三集合客观评测结果记录 |
| `work/reports/final_digest.json` | 终版三集合统计汇总账本 |
