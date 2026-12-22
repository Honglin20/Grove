# 在 CPU 上运行 Genesis NAS

把本目录复制到一个新的空目录，以该目录作为项目根。使用包含 `genesis_nas` 的 Grove、Git 和 Python 3.11 或更高版本。模型和评测只用标准库。

```sh
git init
git add model evaluate.py grove.yml
git commit -m "Prepare XOR network"
grove install --scope project
grove prepare
```

在支持的宿主内运行 `/grove` 并确认配置。默认使用模块模式，可观察第一轮如何分工。

1. 根 Manager 调查线性特征的局限，给编码器 Manager 和分类头 Executor 分配不重叠的任务。
2. 编码器把提取非线性特征的工作交给 `model/encoder/features`。分类头可以同时调整权重初始化。
3. 每个叶子和每次集成都要通过宽度、有限值和可运行性检查。上级验收后对整网做快速检查和训练。
4. 第二轮从上轮通过整网验收的模型继续，进行消融或停止该方向。若最终推荐了候选，检查差异后使用 Grove 提供的 apply 命令。

## 试用研究模式

在项目首次提交前，把以下字段放入 `grove.yml` 的 `inputs` 下，替换已有同名字段。保留原有的 `train_cmd`。已运行过的项目应提交配置变更后另开一次运行。

```yaml
goal: "Independently test a nonlinear XOR feature and a new head initialization. Test a compatible pair, then validate the winner."
mode: research
max_branches: 2
try_combination: true
train_top_k: 1
probe_cmd: ["$GROVE_PYTHON", "evaluate.py", "short"]
```

以相同初始版本分别改动 `model/encoder/features` 和 `model/head`。每个单项都用整网训练 8 轮。短训分数取平均交叉熵相反数的指数，越高越好。若尝试组合，组合也单独训练 8 轮。得分最高的候选长训 80 轮，与已有基线长训准确率比较。流程页点击实验看工单，表格页查看各分支来源和分工。

本例用 XOR 的四个输入组合训练并检查逻辑回归分类头。三个可训练参数是两个权重和一个偏置。基线特征为原始输入，改为绝对差与和后可分。该例在训练样本上计分，不能用于推断泛化表现或真实设备收益。默认模块模式的 `probe` 仅表示接口可运行。真实项目应使用独立验证集与设备实测。

[方法配置与验收规则](../../methods/genesis_nas/README.md)
