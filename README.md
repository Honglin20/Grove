# Grove

通用科研与深度学习自动寻优底座：遵循第一性原理，把「什么时候调子代理、什么时候跑脚本」完全交给每个方法插件（`methods/<name>/`）自治，基座只提供**状态事务、工单队列、跨平台后台进程监管、流式阻塞监控（`grove_watch`）、资源令牌池、无侵入 Git Worktree 快照与全历史可回溯 Web 界面**。

**状态：规范定稿阶段（2026-12-11，Spec v3.1），待进入分阶段实现。**

一句话模型：**（当前状态 `ctx.state`，刚发生的原子事件 `event`）→（新状态 `ctx.state'`，要派的新任务 `list[Task]`）**。
- 主会话只管无脑循环调用 `grove_next(run_id)` 后台派发业务子代理或 `grove-waiter`；
- 子代理干完活退出前自调 `grove_done` 交单，需要监控长耗时子进程时调 `grove_watch`（补齐 CAC 等无内置 `Monitor` 宿主的原子监控能力），全程零人工介入。

## 目录导览

| 路径 | 内容 |
|---|---|
| `docs/spec/grove-v3.md` | 基座核心规范（v3.1）：第一性原理边界、运行协议、8 个原子工具、零人工介入防断链、Worktree/防作弊、跨宿主适配 |
| `docs/web/` | Web 界面规范与参考原型：`pages.md`（三栏+五标签页面规范）、`chart-style.md`（绘图风格与令牌）、`panel-contract.md`（13 种面板契约） |
| `docs/spec/methods.md` | 两个代表性方法完整定义：`prof_opt`（顺序/修复/异步占卡训练闭环）与 `evotrias`（滚动异步谱系进化） |
| `docs/research/2026-12-10-references.md` | 外部依据与宿主实测：Orca `prof-opt` v8、FAST-Evolve、`grove-v5.1` 及宿主实测事实 |
| `methods/prof_opt/method.yml`、`methods/evotrias/method.yml` | 两个方法的声明文件 |
| `examples/number-guessing/`、`examples/prof-opt/` | 最小可运行任务与配置样例（`grove.yml`、评测器、起始程序） |

## 阅读顺序

1. 先读 `docs/spec/grove-v3.md`：确认基座原子能力边界、工具契约与零人工介入循环。
2. 再读 `docs/web/README.md`（及 `pages.md`、`chart-style.md`、`panel-contract.md`）：确认简洁页面骨架、Python 原生 SVG 绘图风格与面板契约。
3. 最后读 `docs/spec/methods.md`：看具体算法如何零耦合装到基座上运行。
