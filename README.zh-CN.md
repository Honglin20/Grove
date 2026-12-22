<p align="center">
  <img src="docs/assets/grove-banner.svg" alt="Grove — 面向编码智能体的自动科研与模型架构寻优引擎" width="100%">
</p>

<p align="center">
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/version-0.3.1-1d4ed8?style=flat-square" alt="Version 0.3.1"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-%E2%89%A53.11-3776ab?style=flat-square" alt="Python >= 3.11"></a>
  <a href="docs/spec/grove-v3.md"><img src="https://img.shields.io/badge/MCP-2.x-059669?style=flat-square" alt="MCP 2.x"></a>
  <a href="docs/spec/grove-v3.md"><img src="https://img.shields.io/badge/hosts-Claude%20Code%20%7C%20Codex%20%7C%20OpenCode%20%7C%20CAC-4f46e5?style=flat-square" alt="Supported Hosts"></a>
</p>

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong>
</p>

**Grove** 将你的编码智能体（**Claude Code**、**Codex CLI**、**OpenCode** 或 **CAC**）转化为自动科研、代码性能调优与神经网络架构搜索（NAS）引擎。

只需给定代码仓库与优化目标（例如“在精度不退化的前提下将模型推理时延降低 50%”），Grove 即可在隔离的 Git Worktree 中并行调度后台智能体改写结构、执行可信基准评测、提前熔断劣质分支，并将每一代候选模型自动归档为可复用的结构化数据集。

## 核心特性

- ⚡ **宿主会话原生运行** — 直接在当前智能体对话中通过 `/grove-prepare` 与 `/grove` 启动；搜索期间可随时输入自然语言指导，无需中断在途训练。
- 🧭 **6 种可插拔搜索方法** — 修改 `grove.yml` 中一行 `method:`，即可在演化科研、模块多保真 NAS、Pareto NAS、MCTS、多谱系进化与爬山基线间自由切换。
- 🛡️ **隔离 Git 沙盒与防篡改评测** — 每个候选在独立 Git Worktree 中运行，零污染当前分支；评测脚本与私有测试集全程物理防写、防偷看。
- 🎯 **基线自动校准与早停熔断** — 搜索前自动实测基线耗时与噪声水平，无死锁调度多卡 GPU，遇到发散或 OOM 自动提前止损。
- 🗄️ **统一科研数据池** — 自动将每次实验的代码 Diff、时延/精度指标、ONNX 模型与训练曲线去重归档至 SQLite + CAS 存储，直接支撑性能预测器（Predictor）与 Zero-Cost NAS 研究。
- 📊 **实时只读 Web 看板** — 实时追踪演化谱系树、二维 Pareto 前沿与逐节点代码 Diff，支持一键导出单文件离线报告。

## 快速上手

安装 Grove 并接入当前编码智能体（需 **Python >= 3.11** 与 **Git >= 2.25**）：

```bash
pip install .
grove install
```

在目标 Git 项目目录下打开 **Claude Code**（或对应编码智能体）：

1. **`/grove-prepare`** — 交互式初始化：自动探测基线耗时与噪声，与你确认训练预算及时延/精度目标，并生成 `grove.yml`。
2. **`/grove`** — 启动自动寻优（启动前亦可执行 `grove setup-check` 做一次沙盒冒烟预检）。运行期间可随时在对话中补充优化思路。

查看实时看板、查询已沉淀的数据池，并将最优候选一键落地：

```bash
grove serve              # 打开实时只读 Web 看板
grove dataset stats      # 查看已归档的模型结构、指标与产物统计
grove apply --in-place   # 将最优候选写回工作区（或用 --branch feat/best 导出新分支）
```

## 内置搜索方法

通过 `grove.yml` 中的 `method: <name>` 一行切换搜索策略：

| 方法 | 核心思路 | 适用场景 |
|---|---|---|
| **[`evoresearch`](methods/evoresearch/)** | 提出可证伪假设 -> 代码实现 -> 独立审查 -> 重复可信测量 | 严谨模型结构寻优与带噪基准评测 |
| **[`genesis_nas`](methods/genesis_nas/)** | 模块递归拆解、同主干并行短训快筛与双目标 Pareto 晋升 | 骨干网络、Neck 与任务头联合演化设计 |
| **[`nas_agent`](methods/nas_agent/)** | 架构师–编码–反思闭环、流式快筛自愈与 2D Pareto 前沿 | 受时延、FLOPs 或参数量约束的模型轻量化 |
| **[`mcts`](methods/mcts/)** | 带虚拟损失（Virtual Loss）的并行 UCT 蒙特卡洛树搜索 | 需要多步深层结构改写的非凸搜索空间 |
| **[`evotrias`](methods/evotrias/)** | 多谱系异步进化、跨谱系精英迁移与经验蒸馏 | 长周期算法发现与复杂启发式演化 |
| **[`greedy`](methods/greedy/)** | 并行多样化严格单调爬山 | 快速局部调优与消融对照基线 |

## 极简配置示例

`/grove-prepare` 会自动生成 `grove.yml`，你也可以手动编写：

```yaml
method: evoresearch

run:
  max_parallel: 4
  resources:
    gpu:
      tokens: ["0", "1"]
      env: { CUDA_VISIBLE_DEVICES: "{token}" }
  workspace:
    mounts: ["data"]
    protected_paths: ["scripts/eval.py"]
  dataset:
    dir: datasets/nas_pool

inputs:
  goal: "在验证集指标退化不超过基线噪声的前提下，将推理时延降低 40%"
```

## 示例与进阶文档

- **可运行示例** — 查看 [`examples/`](examples/) 获取自包含示例工程：[`evoresearch`](examples/evoresearch/)、[`genesis-nas`](examples/genesis-nas/)、[`nas-agent`](examples/nas-agent/)、[`mcts`](examples/mcts/)、[`greedy`](examples/greedy/) 与 [`number-guessing-git`](examples/number-guessing-git/)。
- **系统架构与自定义方法 SDK** — [Grove v3.2 核心规范](docs/spec/grove-v3.md)（完整 CLI/MCP 工具表、Git Worktree 隔离机制、数据集 Schema 及自定义 `grove.api.Method` 开发指南）。
- **内置方法详解** — [内置方法规范指南](docs/spec/methods.md)。
- **看板与可视化契约** — [Web 看板规范](docs/web/pages.md) · [面板数据契约](docs/web/panel-contract.md)。
