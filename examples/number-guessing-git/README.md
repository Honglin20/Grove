# 猜数示例 · Git 工作树版

和 [`../number-guessing/`](../number-guessing/) 是同一道题：猜 `evaluator.py` 里的秘密整数，越近分越高。区别在这个示例是一个**多文件的 Git 仓库**，并且开了 `use_worktree: true`：

- 每个候选在自己的 Git worktree 里改代码，Grove 把它提交到 `refs/grove/<run_id>/<task_id>`，并导出 `patch.diff`。
- 所以看板上每个节点都能点开看到**这一步改了哪些文件、改了什么、改完的全文**，仓库本身（分支、暂存区）不受影响。
- 候选可以只改 `guess.py`，只改 `solver/strategy.py`，或两个都改。

| 文件 | 作用 |
|---|---|
| `guess.py` | 候选入口，评测器导入它并调用 `guess()` |
| `solver/strategy.py` | 当前猜测值所在的地方，基线是 50000 |
| `evaluator.py` | 评测器，受保护（`protected_paths`），候选改了会被还原 |
| `grove.yml` | `greedy` 方法，每轮 3 个候选、共 12 个 |
| `make_repo.py` | 把这个示例复制成一个独立的 Git 仓库 |

## 怎么跑

工作树模式要求项目自己是 Git 仓库（Grove 会往它的 `.grove/wt/` 下加 worktree、往 `refs/grove/` 下提交）。这个示例住在 Grove 的仓库里，所以先复制出去：

```bash
python make_repo.py ../../guess-repo      # 复制文件、把 grove.yml 里的 python3 换成当前解释器、git init 并提交
cd ../../guess-repo
grove install --host claude               # 或者 grove install --host cac
```

Claude Code 默认装在用户级，装过一次就不用再装；CAC 默认装在项目级，要在这个仓库里装一次。

然后在那个目录里启动 Claude Code 或 CAC，发 `/grove`（`grove.yml` 里已经写了 `method: greedy`）。

想换方法：把 `grove.yml` 的 `method` 改成 `mcts` 或 `evotrias`，`inputs` 换成对应方法的输入（见 `methods/<name>/method.yml`）；`use_worktree: true` 对它们同样有效。

## 看什么

- **流程页**：每列是一轮，列里是从同一个根派生的 3 个候选，卡片上是这一步的目的（代理开工前写的那句）、它交差时的摘要、分数和结果；★ 是当前最优，也是下一轮的根。
- **检查器**：点一个节点，右侧是它的任务。能看到工单、交付、改动文件与差异（统一或并排）、改完的全文，以及代理会话的记录。
