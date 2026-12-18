# TinyNet 神经架构搜索示例（`nas_agent`）

这是一个零第三方深度学习框架依赖（纯 Python 手写前向/反向传播）的多文件微仓库示例，演示 `nas_agent` 如何在独立 Git Worktree 中完成**架构提案（`architect`）→ 多文件代码实现（`coder`）→ 快速代理验证与参数量/延迟门控（`probe`）→ 异步占卡完整训练（`train`）→ 提交差异结构归因反思（`reflector`）**，并追踪精度与参数量的二维 Pareto 前沿。

## 如何运行

由于 `nas_agent` 全程在目标仓库的独立 Git Worktree（`.grove/wt/`）中修改代码，请先用 `make_repo.py` 将示例初始化为独立的 Git 仓库：

```bash
python make_repo.py ../../tinynet-repo
cd ../../tinynet-repo
grove install --host claude   # Claude Code 用户级安装只需整机执行一次
```

随后在 `tinynet-repo` 目录启动宿主会话并输入 `/grove` 即可确认配置并启动搜索；运行完成后可通过 `grove apply --in-place` 一键将最优架构写回工作区。
