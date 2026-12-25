# 工单：Atlas 方法与 Web 可视化补齐

2026-12-24 ｜ 状态：需求已确认，待开发 ｜ 起因：发起人规划通信任务模型的 NAS 路径（结构 × 数据视图交叉评估，沉淀 benchmark，后续训练 predictor、挖掘 proxy），当天确认了方法方案和可视化缺口方案

## 一、需求文档

| 文档 | 内容 |
|---|---|
| [2026-12-24-atlas-method.md](../architecture/2026-12-24-atlas-method.md) | Atlas 方法：阶段 A 工程适配 → B 数据视图（证据驱动）→ C 标定与视图定稿 → D 多谱系并行搜索 → E 筛选 Y 个完整训练；Web 方案、阈值、无人值守保障、验收标准（13.1） |
| [2026-12-24-web-viz-gaps.md](../architecture/2026-12-24-web-viz-gaps.md) | 基座可视化补齐：`graph` 画布、图型目录、带类型交付件与 `image` 面板、`place` / `order`、`ctx.publish_node`；分批与验收（第五节） |

两份文档文首都有“决策记录”，标的是发起人 2026-12-24 定的，开发中不要改变其意图。

## 二、开发顺序

| 顺序 | 内容 | 说明 |
|---|---|---|
| 1 | 可视化第 1 批 | 先于 Atlas：`heatmap`、`distribution`、4 种比较图补校验、`scatter` 分组着色、参考线、带类型交付件预览 |
| 2 | Atlas（按其第 12 节的实现顺序） ∥ 可视化第 2 批 | 并行：Atlas 画布先用 `lineage` 过渡写法，第 2 批合入后切到 `graph` |
| 3 | 可视化第 3、4 批 | Atlas 之后；`image` 面板合入后 Atlas 再把附图提升到图表页 |

## 三、约束提醒

- `src/grove` 中不得出现算法概念（零成本、低保真、epoch、fitness 等），`tests/test_architecture_boundaries.py` 必须通过。
- `methods/atlas/` 只 import 标准库和 `grove.api`；evotrias 的模块复制后修改，不跨方法继承。
- 分数只来自脚本；Web 层只读；网页与导出共用 Python 渲染。
- Atlas 端到端测试需要一个 CPU 合成回归示例（放在 `examples/`），几分钟内跑完 A–E。
- 遵循既有流程：按文档中的验收标准开发，完成后由另一个 session 验收，不过就迭代。
