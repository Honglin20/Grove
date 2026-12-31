# XAI Synthetic Wireless OFDM Receiver Benchmark

该合成基准模拟类 DeepRx 的二维时频无线资源网格（$N_f=32 \times N_t=8$，含分数倍多径时延、多普勒频移、QPSK 数据符号与少量脉冲干扰）信道估计与恢复任务，严格划分 **Train / Valid / OOD Test** 三个集合：

- **参考模型 M000** 使用 [model.py](model.py) 中的固定核和非线性变换模拟黑盒接收机。每次运行从干净快照实测三集分数。
- **探索目标** 在不改动 [evaluate.py](evaluate.py) 的前提下，用透明的数学算子改善 OOD Test NMSE。仅在 Train 探测和标定，用 Valid 对搜索排序，用 Test 决定最终交付。Explorer 仅使用 Train 和验证反馈。
- **并发探索** Scout 和 Critic 提供互不重复的可选问题。Explorer 自行选择研究路线与参考资料，可按需查阅、忽略建议或转向，额外线索写进 `proposal.json` 的 `leads` 数组。
- **推理耗时** [evaluate.py](evaluate.py) 给每个样本的 `estimate_channel` 调用计时，按 split 输出 `latency_ms`（平均每个样本的墙钟毫秒数）。M000 与候选在同一进程、同一机器上同样计时，看板据此为纯白盒候选画「Test 精度 × 推理耗时」。
