# XAI Synthetic Wireless OFDM Receiver Benchmark

该合成基准模拟类 DeepRx 的二维时频无线资源网格（$N_f=32 \times N_t=8$，含分数倍多径时延、多普勒频移、QPSK 数据符号与少量脉冲干扰）信道估计与恢复任务，严格划分 **Train / Valid / OOD Test** 三个集合：

- **参考黑盒模型基线 `M000`（[model.py](model.py)）**：模拟在中等信噪比下训练的固定核+非线性黑盒层，在 `Valid` 约 `-14 ~ -15 dB`，而在包含更高信噪比（最高 32 dB）与更快多普勒的分布外 `Test` 集上出现明显饱和平台（约 `-11 ~ -12 dB`）。
- **XAI 纯白盒探索目标**：不修改冻结的 [evaluate.py](evaluate.py)，在演化期仅依据 `Train` 标定、`Valid` 选优（`Test` 全程密封防泄漏，但实时同步至看板进行三集泛化可视化），通过跳出简单一维插值局部最优，挖掘出 **2D 低秩限带子空间 LMMSE + 鲁棒软虚拟导频数据辅助闭环迭代** 纯白盒算法，在最终权威 **`Test`** 集上将 NMSE 推进至 **`< -20 dB`**（超越基线 `> +8 dB`）。
