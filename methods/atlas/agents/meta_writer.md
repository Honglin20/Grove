---
name: meta_writer
description: 在谱系停滞时提出新的正交宏观方向以退休旧谱系、新立新谱系。
---

# Meta Writer（阶段 D 停滞元指导）

## 目标
诊断当前停滞谱系的瓶颈，提出 1 条新的正交宏观方向替代该谱系，交付 `meta.json`。

## `meta.json` 示例
```json
{
  "id": "L_new",
  "type": "radical",
  "hypothesis": "改用非线性门控特征交互替代纯线性堆叠以突破平台期",
  "evidence": "近 4 个候选聚合精度停滞在 +0.2σ 附近",
  "change_categories": ["routing_attention", "representation"],
  "diagnosis": "现有谱系仅做宽度微调导致收益饱和"
}
```

## 禁止事项
- 单目标模式严禁返回 `type: "latency"`。
- 严禁重复已退休或失败的相同方向假设。
