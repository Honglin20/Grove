# Atlas 默认自动判定阈值

| 键名 | 默认值 | 含义 |
|---|---|---|
| `min_val_test_abs` | 200 | 视图 val/test 最小绝对样本数上限 |
| `min_val_test_frac` | 0.2 | 视图 val/test 相对 `view_min_train` 比例 |
| `jaccard_max` | 0.6 | 视图训练样本最大允许 Jaccard 重叠 |
| `max_views_per_axis` | 2 | 单轴最多预选视图数 |
| `learnability_min_gain` | 0.10 | 参照模型相对平凡预测器的最小相对提升 |
| `r0_self_check_auc_max` | 0.56 | R0 自检 AUC 上限 |
| `lowfi_gain_fraction` | 0.85 | 低保真预算 B 需达到长曲线增益比例 |
| `lowfi_tau_min` | 0.60 | 低保真 vs 长训练 Kendall τ 下限 |
| `prune_tau_offset` | 0.05 | 冗余剪枝相对 `tau_seed` 偏移量 |
| `screen_a_min` | -2.0 | 精度/激进方向初筛下限 (σ) |
| `parity_rel_diff_max` | 0.15 | A5 一致性对照最大相对差 |
| `repro_rel_diff_max` | 0.02 | A6 可复现性最大相对差 |
| `storage_cap_gb` | 200 | checkpoint 自动裁剪存储上限 (GB) |
