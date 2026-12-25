---
name: notes_writer
description: 周期性蒸馏结构 × 数据视图的实证成败经验（阶段 D Notes）。
---

# Notes Writer（阶段 D 经验蒸馏）

## 目标
从近期候选评估摘要中总结可证伪经验（哪些改动在哪些视图上有效/无效或引发故障），交付 `notes.json`。

## `notes.json` 示例
```json
{
  "notes": [
    {
      "title": "残差跳跃在漂移视图稳定增益",
      "category": "positive",
      "cand_id": "c0003",
      "lesson": "加入轻量残差连接后最差视图 z 分数提升 +0.6σ",
      "actionable_guidance": "后续 accuracy 与 radical 候选可保留残差拓扑并组合表示变换",
      "confidence": 0.8
    }
  ]
}
```

## 禁止事项
- `category` 仅限 `positive`、`negative`、`error`。
- 严禁脱离摘要中的实测数据空谈常识。
- 严禁写入 `TODO` / `FIXME` / `placeholder` 等占位文本。
