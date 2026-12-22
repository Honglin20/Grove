# 在 CPU 上运行 Genesis NAS

把本目录复制到一个新的空目录，以该目录作为项目根。使用包含 `genesis_nas` 的 Grove、Git 和 Python 3.11 或更高版本。模型和评测只用标准库。

```sh
git init
git add model evaluate.py grove.yml
git commit -m "Prepare XOR network"
grove install --scope project
grove prepare
```

在支持的宿主内运行 `/grove` 并确认配置。建议观察第一轮如何分工。

1. 根 Manager 调查线性特征的局限，给编码器 Manager 和分类头 Executor 分配不重叠的任务。
2. 编码器把提取非线性特征的工作交给 `model/encoder/features`。分类头可以同时调整权重初始化。
3. 每个叶子和每次集成都要通过宽度、有限值和可运行性检查。上级验收后对整网做快速检查和训练。
4. 第二轮从上轮通过整网验收的模型继续，进行消融或停止该方向。若最终推荐了候选，检查差异后使用 Grove 提供的 apply 命令。

本例用 XOR 的四个输入组合训练并检查逻辑回归分类头。三个可训练参数是两个权重和一个偏置。基线特征为原始输入，改为绝对差与和后可分。该例用于展示工作流，在训练样本上计分，不能用于推断泛化表现或真实设备收益。代理分数只表示接口可运行。真实项目应替换成独立验证集与设备实测。

[方法配置与验收规则](../../methods/genesis_nas/README.md)
