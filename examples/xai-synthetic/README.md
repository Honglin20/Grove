# XAI Synthetic Wireless OFDM Receiver Benchmark

该合成基准模拟类 DeepRx 的二维时频无线资源网格（$N_f=32 \times N_t=8$，含分数倍多径时延、多普勒频移、QPSK 数据符号与少量脉冲干扰）信道估计与恢复任务，严格划分 **Train / Valid / OOD Test** 三个集合：

- **参考模型 M000** 使用 [model.py](model.py) 中的固定核和非线性变换模拟黑盒接收机。每次运行从干净快照实测三集分数。
- **探索目标** 在不改动 [evaluate.py](evaluate.py) 的前提下，用透明的数学算子改善 OOD Test NMSE。仅在 Train 探测和标定，用 Valid 对搜索排序，用 Test 决定最终交付。各角色可查看三个集合的汇总分数。
- **并发探索** 由 scout 和 critic 规划互不重复的假设，调度器固定父快照和融合来源。每个 explorer 执行一项实验，额外线索写进 `proposal.json` 的 `leads` 数组。
