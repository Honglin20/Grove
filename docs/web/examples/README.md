# 示例：参考材料，不是产品代码

2026-12-11 ｜ 从旧项目 `D:\Projects\recap\.artifacts\ui-mock\` 原样复制，只把 `v3-pages/index.html` 末尾「重新生成」一节换成了一段说明

这些是讨论时留下的证据。Grove 不导入、不运行这里的任何东西。规范在上一级的 [pages.md](../pages.md)、[chart-style.md](../chart-style.md)、[panel-contract.md](../panel-contract.md)。

| 目录 | 是什么 | 怎么看 |
|---|---|---|
| `v3-pages/` | 第三轮的页面样图（2026-12-08 到 12-09）：主页、总览、流程、图表、表格、记录、改动差异，13 个静态页面；`shots/` 里是 12 张截图 | 打开 `index.html`。配色和图表画法是旧的；发起人当时的评价是「比上一轮好了一些，但是感觉还是不够专业」。被沿用下来的是页面骨架：三栏、五个标签、点一项开右侧检查器 |
| `v4-panels/` | 图表套件的面板页（2026-12-09）：`index.html` 链到 19 个面板的浅色版、深色版，和令牌页的两版。字体已经嵌在文件里，可以离线打开 | 打开 `index.html`。这就是发起人确认的绘图风格 |
| `chartkit/` | 生成上面这些页面的原型：`chartkit_css.py`（令牌）、`chartkit.py` 和 `chartkit_series.py`（渲染器）、`chartkit_demo.py`（数据）、`check_v4.py`（确定性检查），共约 1,750 行 | 实现渲染器时对照它，不直接搬 |
| `fonts/` | Inter、Space Grotesk、JetBrains Mono 三个 woff2 字体 | 都是 SIL OFL，可以随产品分发 |

## 哪些是真的

- `v4-panels` 的 19 个面板里，14 个用三次真实运行的数据，5 个用站点截图上估读的数字。哪五个、哪几张混了编出来的演示状态，记在 [chart-style.md](../chart-style.md) 第六节。
- 那三次运行的文件在旧项目的 `.artifacts/e2e/{mcts-nas,orca,evotrias}/project/.grove/runs/r1/`。图上的数字是从这些文件算的，不是手敲的。

## 三点注意

1. **没有复制 evotrias.github.io 的站点代码。** 站点的源码仓库查不到，许可未知。只提取了视觉规格，图表是重新写的。
2. **原型里的谱系回放是旧方案。** 回放条、上下文卡、事件卡，发起人 2026-12-09 定了不做。`v4-panels` 的谱系面板页里还能看到这些，只当风格参考；现行做法见 [pages.md](../pages.md) 第五节。
3. **`chartkit` 里的脚本现在跑不起来，也不用跑。** 它们读的是旧项目里的运行数据，这个目录里没有。
