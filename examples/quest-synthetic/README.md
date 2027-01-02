# Quest Synthetic Benchmark · 稀疏带噪物理场第一性原理恢复

本合成基准用于验证 `quest` 方法在**原始项目内置了错误中间假设**时，能否从预测期真实可观测输入出发，跨白盒推导、灰盒混合与黑盒学习寻找突破方案：

- **原始观测与目标**：预测期真实可得 `(obs, mask, noise_std)`（稀疏带噪采样值、精确采样掩码与噪声标准差），目标是恢复完整 32 点场并最小化 `nmse`（[evaluate.py](evaluate.py) 与 [raw_data.py](raw_data.py) 受保护，零第三方依赖纯标准库即可运行）。
- **参考基线 `M000` 的共同盲点**：[model.py](model.py) 先做 4 段粗分箱插值与均值平滑，丢弃了精确掩码位置和噪声水平，再送入 2,112 参数的 MLP。任何继续沿用该插值图的微调都会受限于混叠下界。
- **多范式争鸣空间**：
  - **白盒（第一性原理）**：直接在频域/余弦基上用原始 `(obs, mask, noise_std)` 建立带噪加权正则最小二乘（Wiener / Tikhonov）闭式解，仅几个标量超参即可大幅超越 `M000`。
  - **黑盒（端到端学习）**：绕开粗插值，利用 [train.py](train.py)（支持 `QUEST_ATTEMPT_DIR` 外部权重保存与 `QUEST_STOP_FILE` 早停退出）直接从 `(obs, mask)` 学习恢复映射。
  - **灰盒（跨方向融合）**：先由白盒闭式估计恢复主频分量，再用轻量残差估计器拟合非线性谐波耦合项，在 `Valid` 与 `Confirm (OOD Test)` 上同时取得最优 `nmse`。
- **多维看板观测**：评测器顺带输出 `params` 与 `latency_us`，主线排名与派工严格只看 `nmse`，看板同步绘制历史最优曲线、精度×复杂度与精度×时延帕累托前沿；需要专门压时延时可直接将胜出快照移交 `latency_opt`。

单次本地自检命令：

```sh
python evaluate.py --output-dir trial --stage valid
```
