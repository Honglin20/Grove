# 用 CPU 跑一次 EvoResearch

把本目录复制到一个新的空目录，以该目录作为项目根。示例仅使用 Python 标准库和 Git。用包含 evoresearch 的 Grove 版本，在新目录执行以下命令。

```sh
git init
python evaluator.py --output-dir baseline/run-1
git add solver.py evaluator.py research.md research_spec.json baseline grove.yml
git commit -m "Prepare quadratic research baseline"
grove install --scope project
grove prepare
```

随后在支持的宿主中运行 `/grove`，按提示确认当前项目的配置。使用其他项目时，请先阅读[方法说明](../../methods/evoresearch/README.md)。

初始预测恒为 0，均方误差为 6.8。研究任务要求先并行比较两个假设，然后根据测量结果选一个父代继续研究。正式实验串行运行。常量 2 的误差为 2.8，精确平方函数的误差为 0。这些值可用来核对评测器，具体提案由 Researcher 决定。

看板展示提案、谱系和各项指标。确认推荐后再按 Grove 给出的命令应用实现。若保留基线，无需执行 apply。
