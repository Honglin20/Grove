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
- 🧭 **搜索策略与执行基座解耦** — 寻优算法以纯状态机插件独立演进，修改一行 `grove.yml` 即可切换内置或自定义搜索策略。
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

**使用 Codex 时**，在 `pip install .` 后明确指定宿主。以下命令二选一。

```bash
grove install --host codex
grove install --host codex --scope project --project-dir <目标项目>
```

第一条在 `CODEX_HOME`（默认 `~/.codex`）安装一次。第二条只配置目标项目，可加 `--method greedy` 预装角色。
在目标项目中重开 Codex，确认项目信任，在 `/hooks` 审阅 Grove 的三个命令，在 `/mcp` 检查 `grove`。
使用 `$grove-prepare` 准备基线，使用 `$grove` 选择或续行方法。用 `grove doctor` 检查安装文件。
Codex 有自己的安装记录和角色清单，与 Claude Code、CAC 共用同一项目时仍然只允许一个进行中的运行。

在目标 Git 项目目录下打开 **Claude Code**（或对应编码智能体）：

1. **`/grove-prepare`** — 交互式初始化：自动探测基线耗时与噪声，与你确认训练预算及时延/精度目标，并生成 `grove.yml`。
2. **`/grove`** — 启动自动寻优（启动前亦可执行 `grove setup-check` 做一次沙盒冒烟预检）。运行期间可随时在对话中补充优化思路。

查看实时看板、查询已沉淀的数据池，并将最优候选一键落地：

```bash
grove serve              # 打开实时只读 Web 看板
grove dataset stats      # 查看已归档的模型结构、指标与产物统计
grove apply --in-place   # 将最优候选写回工作区（或用 --branch feat/best 导出新分支）
```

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

## 文档与示例

- **示例工程** — 查看 [`examples/`](examples/) 获取自包含可运行示例。
- **架构与自定义方法 SDK** — [Grove v3.2 核心规范](docs/spec/grove-v3.md)。
- **方法设计核心原则** — [极简脚本、Agent 自主权与循环构造原则](docs/spec/method-design-principles.md)。
- **搜索方法指南** — [内置方法说明](docs/spec/methods.md)（[`methods/`](methods/)）。
- **Web 看板与可视化** — [Web 看板规范](docs/web/pages.md) · [面板数据契约](docs/web/panel-contract.md)。
