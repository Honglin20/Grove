# 方法怎么写：prof_opt 与 evotrias

2026-12-11 ｜ 配套 [grove-v3.md](grove-v3.md)、[method-design-principles.md](method-design-principles.md) 与 [docs/web/](../web/README.md) ｜ 状态：**拟议定稿**。`method.yml` 和示例项目已在仓库中；`flow.py`、算法模块与 `agents/*.md` 以本文为实现基准。

> **核心方法设计原则（新建与优化 Method 必读）**：详见 [《Grove 方法设计核心原则：构造 Agent 循环，而非用脚本限制 Agent》](method-design-principles.md)。**尽可能少用 `scripts/`（默认零脚本）**，除非是客观防篡改真值评测、脱离宿主的长耗时进程监管等关键或 100% 确定的机械任务；确定性内存状态计算放入 `flow.py` 同级 Python 模块，语义判断、探索与审查交给具有极大自主权的 Agent 角色闭环。（注：下表中早期原型 `prof_opt` 含大量辅助脚本的反面做法已于 `4a94942` 退役，新方法应以 `evotrias` / `xai` v2 为准。）

两个方法代表两类正交形态，验证 Grove 原子底座不带任何单一算法偏见：
- **`prof_opt`（顺序/有向图闭环型）**：节点串行推进、带失败修复回边（`po_repair`）与异步占卡后台全量训练；
- **`evotrias`（滚动异步搜索型）**：多候选并发探索、完成一个补一个、谱系选择、经验蒸馏（Notes）与停滞元指导（Meta-Guidance）。
同理，EoH、LLMatic、RZ-NAS、CoLLM-NAS、NADER、CORAL、DGM 或常规 `propose -> implement -> review` 开发流，均只需新增一个 `methods/<name>/` 目录即可表达，基座零改动。

---

## 一、一个方法目录包含哪些文件

| 文件 | 必须有吗 | 写什么 | `prof_opt`（已退役原型） | `evotrias`（推荐范式） |
|---|---|---|---|---|
| `method.yml` | 必须 | 声明：名称、规范版本、输入参数、环境变量、是否接收人工插入、入口类 | 有 | 有 |
| `flow.py` | 必须 | 纯状态机：收到原子事件，更新 `ctx.state`，返回新任务或终态 | ~90 行，两张路由表 | ~150 行 + 5 个算法模块 |
| `agents/<role>.md` | 有 `agent` 任务即必须 | 宿主中立的角色说明：拿到工单怎么做，最后调 `grove_done` 打卡 | 7 个节点角色 + 18 个辅助子代理 | 4 个角色 |
| `*.py` 算法模块 | 按需 | `flow.py` 内部调用的纯算法逻辑 | 不需要 | 5 个（谱系/选择/Notes/元指导/平原） |
| `scripts/` | **默认不写**（仅限关键隔离评测或 100% 确定任务） | 客观真值评测或脱离宿主的长进程脚本（严禁写启发式门禁/AST 审查脚本，见 [设计原则](method-design-principles.md)） | 约 47 个（历史反例） | **0 个（不需要）** |
| `references/` | 可选 | 供角色只读查阅的参考规范 | 有 | 无 |

职责三分：有哪些角色看 `agents/` 目录；每个角色具体怎么做看 `agents/<role>.md`；什么时候派谁、拼什么工单、走哪条分支全在 `flow.py`。

---

## 二、`prof_opt`：顺序与异步训练闭环型

### 2.1 流程拓扑

硬件 Profiling 证据驱动的深度学习模型结构优化。在影子工作区每轮提出一个结构变体并实测时延（达标变体立即异步占一张卡起完整训练，不阻塞下一轮提案）；出环后等所有在飞训练跑完，由 `po_report` 判定优胜者并写回。

| 节点 | 类型 | 职责 | 通过后去向 | 失败或异常去向 |
|---|---|---|---|---|
| `po_flatten` | `agent` | 勘察用户项目，建立影子工作区与三项就绪检查 | `po_contract` | `po_repair` |
| `po_contract` | `agent` | 探测并实测训练、评估、导出三个命令契约（可调 `grove_watch` 盯探针进程） | `po_baseline` | `po_repair` |
| `po_baseline` | `agent` | 跑通基线评测链，在 `output.json` 中交回基线完整训练命令 | `po_propose` + 后台 `train` | `po_repair` |
| `po_propose` | `agent` | 依据硬件瓶颈证据提出并实现一个结构变体 | `po_probe` | `po_repair` |
| `po_probe` | `agent` | 实测变体时延与可行性；达标则交回该变体的完整训练命令 | `po_gate` + 后台 `train` | `po_repair` |
| `po_gate` | `script` | 检查轮数与盘面决定继续循环（`loop`）还是收尾（`report`） | `loop → po_propose`；`report → 出环` | 出环 |
| `po_repair` | `agent` | 故障归因与自愈修复 | `rerun → 回原失败节点`；其余出环 | 出环 |
| `po_report` | `agent` | 所有在飞 `train` 结束后判定 Winner 并生成报告 | `Finish("completed")` | `Attention(...)` 等人处理 |

### 2.2 `methods/prof_opt/method.yml`

与仓库 [`methods/prof_opt/method.yml`](../../methods/prof_opt/method.yml) 逐字一致：

```yaml
name: prof_opt
spec: "3.1"
description: >-
  硬件 profiling 证据驱动的模型结构优化闭环。在用户项目旁的影子工作区里，每轮提出一个结构变体并实测时延；
  达标的变体占卡启动完整训练（异步，不阻塞下一轮）；任一变体成功、轮数到帽、或连续多轮零提案时收尾，
  等所有在飞训练结束后判定 winner 并写回。准入：模型可静态 shape 导出；训练按给定轮数精确执行。

# 顺序方法，不接收人工插入
notes: reject

# 流程在 flow.py 里：8 个节点谁先谁后、看什么结果走哪条边
entry: flow.py:ProfOpt

# 工作区放在用户项目下，跨运行复用：origin 锚、复用检查、轮次历史、规则镜像都在这里，
# 不放在 Grove 的运行目录里（沿用 Orca 的约定）。节点 agent 和脚本通过这个环境变量找到它。
env:
  PROF_OPT_WORKSPACE: "{{ inputs.project_root }}/artifacts/prof-opt"

# inputs：写了 ask 的，启动前必须问用户；其余取默认值。
inputs:
  project_root:
    type: string
    ask: 用户 PyTorch 项目的根目录（绝对路径）
  model_path:
    type: string
    ask: 要优化的模型定义文件（相对 project_root 或绝对路径）
  latency_reduction_min:
    type: number
    ask: 时延至少降低多少（相对原始基线 makespan 的比例，0 到 1）
  accuracy_budget:
    type: number
    ask: 精度最多允许掉多少（相对基线评估指标的比例）
  profile_chip:
    type: string
    ask: 评测工具的芯片参数
    enum: ["6613", "1951"]
  max_rounds:
    type: integer
    ask: 最多跑多少轮（一轮等于一个变体）
  seed:
    type: integer
    default: 0
  profile_precision:
    type: string
    default: INT8
    enum: [INT8, INT16, AMP]
  profile_core_num:
    type: integer
    default: 1
    enum: [1, 2, 4]
  idle_round_cap:
    type: integer
    default: 5
  fresh_start:
    type: boolean
    default: false
  full_train_epoch_cap:
    type: string
    default: ""
```

### 2.3 `methods/prof_opt/flow.py`

```python
from grove.api import Attention, Finish, Method, Resumed, Started, Task, TaskFailed

PASSED = {
    "po_flatten":  lambda o: o["flatten_passed"] is not False,
    "po_contract": lambda o: o["viable"] is not False,
    "po_baseline": lambda o: o["status"] == "executed",
    "po_propose":  lambda o: o["status"] == "executed",
    "po_probe":    lambda o: o["status"] == "executed",
}
AFTER = {
    "po_flatten": "po_contract",
    "po_contract": "po_baseline",
    "po_baseline": "po_propose",
    "po_propose": "po_probe",
    "po_probe": "po_gate",
}


def output(ev):
    o = ev.json("output.json") if ev.task.kind == "agent" else ev.output_json
    return o if isinstance(o, dict) else {}


def passed(check, o):
    try:
        return bool(check(o))
    except (KeyError, TypeError):
        return False


class ProfOpt(Method):
    def on_event(self, ctx, ev):
        s = ctx.state
        if isinstance(ev, Started):
            s["round"] = 0
            return self.enter(ctx, "po_flatten")
        if isinstance(ev, Resumed):
            return self.enter(ctx, "po_report") if s.pop("retry", None) else []
        name = ev.task.name
        if name == "train":
            return self.close(ctx)
        if isinstance(ev, TaskFailed):
            s["failure"] = f"{name} 未正常完成：{ev.error}"
            if name == "po_report":
                s["retry"] = True
                return [Attention(s["failure"])]
            if name in ("po_gate", "po_repair"):
                return self.close(ctx, closing=True)
            return self.enter(ctx, "po_repair")
        o = output(ev)
        if name == "po_report":
            return [Finish("completed", summary=f"{o.get('status')}：{o.get('reason', '')}")]
        if name == "po_gate":
            if o.get("decision") == "loop":
                s["round"] = s.get("round", 0) + 1
                ctx.headline(f"Round {s['round']}/{ctx.inputs['max_rounds']} · entering po_propose", notify=True)
                return self.enter(ctx, "po_propose")
            return self.close(ctx, closing=True)
        if name == "po_repair":
            if o.get("action") == "rerun" and o.get("target") in PASSED:
                return self.enter(ctx, o["target"])
            return self.close(ctx, closing=True)
        if name in PASSED:
            if not passed(PASSED[name], o):
                s["failure"] = f"{name} 自报失败：{o.get('error', '')}"
                return self.enter(ctx, "po_repair")
            return self.jobs(o) + self.enter(ctx, AFTER[name])
        raise RuntimeError(f"未预期的任务名：{name}")

    def enter(self, ctx, node):
        ctx.state["node"] = node
        if node == "po_gate":
            ws = ctx.env["PROF_OPT_WORKSPACE"]
            return [Task(
                kind="script",
                name=node,
                timeout="2m",
                argv=[
                    "bash", f"{ws}/scripts/gate_node.sh",
                    "--max-rounds", str(ctx.inputs["max_rounds"]),
                    "--idle-round-cap", str(ctx.inputs["idle_round_cap"]),
                ],
            )]
        return [Task(
            kind="agent",
            name=node,
            role=node,
            deliverables=["output.json"],
            brief=ctx.state.get("failure", "") if node == "po_repair" else "",
        )]

    def jobs(self, o):
        """节点交回的完整训练命令由基座托管运行：自动租 GPU 令牌并做流式异常看守。"""
        return [
            Task(
                kind="script",
                name="train",
                argv=j["argv"],
                resources=j.get("resources", {"gpu": 1}),
                watch=j.get("watch", {
                    "abort_regex": [r"CUDA out of memory", r"RuntimeError: NCCL"],
                    "idle_timeout": "30m",
                }),
                meta={"vid": j.get("vid", "")},
            )
            for j in o.get("jobs", [])
        ]

    def close(self, ctx, closing=False):
        """出环：不杀在飞训练，等所有 train 到达终态后派一次 po_report。"""
        ctx.state["closing"] = ctx.state.get("closing", False) or closing
        if not ctx.state["closing"] or ctx.tasks.list(name="po_report", status=("ready", "running")):
            return []
        active_trains = ctx.tasks.list(name="train", status=("ready", "running"))
        if active_trains:
            ctx.headline(f"出环等待后台训练收尾（剩余 {len(active_trains)} 个）", notify=True)
            return []
        return self.enter(ctx, "po_report")
```

### 2.4 执行闭环体验（全程零人工介入）

1. 用户执行 `/grove prof_opt` → 主会话收集缺失必填项，调用 `grove_start`，打印唯一看板地址。
2. 主会话调用 `grove_next(run_id)`，后台派发 `grove-prof_opt-po_flatten`；该子代理干完活后调用 `grove_done` 打卡退出。
3. 宿主收到子代理结束通知唤醒主会话 → 主会话无脑再调 `grove_next(run_id)`（无需传 `done` 与 `summary`）→ 推进至 `po_contract`、`po_baseline`。
4. `po_baseline` 调 `grove_done` 的同一毫秒，基座已根据 `flow.py` 在后台给 `train` 租下空闲 GPU 并拉起脱离宿主的训练进程，同时将下一张 `po_propose` 放入就绪队列。
5. 当进入 `po_gate`（脚本任务）或收尾阶段只剩多个数小时的后台 `train` 在跑时，`grove_next` 返回 `spawn_waiter: true`，主会话后台派出单个 `grove-waiter` 看守，主会话自身处于空闲状态。
6. 训练一旦完成或命中 `CUDA out of memory` / 静默卡死，`jobrun.py` 毫秒级释放 GPU 并唤醒 `grove-waiter` → 唤醒主会话继续流转，直至 `po_report` 产出最终报告。即使中途关掉客户端睡觉，后台训练照跑，次日重开客户端 `/grove` `resume` 立即对账接续。

---

## 三、`evotrias`：滚动异步搜索型（支持单文件算法题与多文件真实工程）

### 3.1 核心演化生命周期

```text
implement（executor 子代理写代码并调 grove_done）
  → 基座秒起 evaluate（script 任务客观计分，子代理不碰评测器）
      ├─ 成功（退出码 0 且 fitness 为有限数值）：记账入池、按规则派 notes_writer 蒸馏、更新面板与节流心跳、滚动补位
      └─ 失败：若剩余尝试次数未用尽 → debug（executor 子代理基于上次快照/错误定点修复）→ evaluate …
              若次数耗尽 → 记 all_failed、按需蒸馏错误经验、滚动补位
```

支持两种模式无缝切换：
- **轻量单文件模式**（`use_worktree: false`，默认，如 `examples/number-guessing`）：候选产物保存在 `tasks/<id>/<artifact>`，开箱即跑；
- **真实多文件工程模式**（`use_worktree: true`，如改整个 PyTorch 仓库的多个模块）：每个 `implement` / `debug` 任务自动从父代任务的 Git 快照检出独立 Worktree（`workdir={"from": ..., "parents": ...}`），`evaluate` 在该 Worktree 上运行，基座自动生成完整 Git Commit DAG 与 `patch.diff`。

### 3.2 `methods/evotrias/method.yml`

与仓库 [`methods/evotrias/method.yml`](../../methods/evotrias/method.yml) 逐字一致：

```yaml
name: evotrias
spec: "3.1"
description: >-
  谱系感知的程序进化。从多个初始方向并行探索，围绕当前最优持续进化；
  把有效的尝试蒸馏成 Notes 供后续任务复用，停滞时生成元指导跳出平台期；预算耗尽后写运行总结。

# 接收人工插入：说"基于 <候选> 试试 Y"，这一项排进下一次补位的最前面
notes: accept

# 流程在 flow.py 里：补位、选父、选参考、Notes、元指导。agent 文件在 agents/ 目录下
entry: flow.py:Evotrias

# inputs：写了 ask 的，启动前必须问用户；其余取默认值。
inputs:
  goal:
    type: string
    ask: 要优化什么
  evaluator:
    type: array
    ask: 评测命令，按参数逐个写；用 $ARTIFACT 指候选程序文件，用 $OUTPUT_JSON 指结果 JSON
  artifact:
    type: string
    default: solution.py
    description: 候选程序的主文件名（多文件仓库开启 use_worktree 时可留作主入口说明）
  initial_program:
    type: string
    default: ""
    description: 起始程序的路径；根候选以它为参考。可以没有
  use_worktree:
    type: boolean
    default: false
    description: 修改多文件真实 Git 仓库时设为 true，每个候选在独立 Git Worktree 上演化并记录完整 diff DAG
  eval_resources:
    type: object
    default: {}
    description: 评测/训练脚本每次租借的资源令牌，如 {"gpu": 1, "port": 1}
  max_total_tasks:
    type: integer
    default: 50
    description: 硬预算：全程最多铸多少个候选（成功和失败都算）
  lineage_root_number:
    type: integer
    default: 4
    description: 初始方向数，等于谱系根数
  max_concurrent_tasks:
    type: integer
    default: 4
    description: 同时在跑的候选数上限；run.max_parallel 建议设成它加 1
  eval_timeout:
    type: string
    default: "10m"
    description: 一次评测最多跑多久；超时算这次尝试失败
  notes_enabled:
    type: boolean
    default: true
    description: 关掉之后不蒸馏 Notes
  meta_evolve_enabled:
    type: boolean
    default: true
    description: 关掉之后停滞时不请元指导
```

### 3.3 `methods/evotrias/flow.py`

```python
import math
from grove.api import Attention, Finish, Method, Note, Resumed, Started, Task, TaskDone, TaskFailed
from . import lineage, meta, notes, plateau, selection

ROOT_ATTEMPTS, EVO_ATTEMPTS = 10, 3
AUX = ((notes, "notes_writer"), (meta, "meta_writer"))


def score(o):
    v = o.get("fitness")
    return float(v) if type(v) in (int, float) and math.isfinite(v) else None


class Evotrias(Method):
    def on_event(self, ctx, ev):
        s = ctx.state
        if isinstance(ev, Started):
            s.update(
                lineage=lineage.empty(),
                notes=notes.empty(),
                meta=meta.empty(),
                watch=plateau.empty(),
                aux={"explore": True},
                inserts=[],
                directions=[],
                minted=0,
                completed=0,
                best_fitness=None,
                bare=0,
            )
            return [self.agent(
                "explore",
                "explorer",
                f"按运行目标给出 {ctx.inputs['lineage_root_number']} 个互相独立的初始探索方向",
                ["directions.json"],
            )]
        if isinstance(ev, Note):
            s["inserts"].append(ev.text)
            return self.refill(ctx)
        if isinstance(ev, Resumed):
            cid = s.pop("reevaluate", None)
            return [self.evaluate(ctx, lineage.get(s, cid))] if cid else self.refill(ctx)

        name = ev.task.name
        if name == "explore":
            s["aux"].pop("explore", None)
            found = (ev.json("directions.json") or {}).get("directions") if isinstance(ev, TaskDone) else None
            s["directions"] = found or ["自由探索"] * ctx.inputs["lineage_root_number"]
            return self.refill(ctx)
        if name in ("notes", "meta"):
            mod = notes if name == "notes" else meta
            s["aux"].pop(name, None)
            if isinstance(ev, TaskDone):
                mod.commit(s, ev.json(name + ".json"))
                if name == "meta":
                    ctx.headline(f"Progress {s['completed']}/{ctx.inputs['max_total_tasks']} · meta-guidance updated", notify=True)
            else:
                mod.drop(s)
            return self.refill(ctx)

        cand = lineage.get(s, ev.task.meta["cand"])
        if name in ("implement", "debug"):
            if isinstance(ev, TaskFailed):
                return self.failed(ctx, cand, f"代码交付失败：{ev.error}")
            cand["last_code_task"] = ev.task.id
            cand["file"] = (
                f"{ctx.inputs['artifact']}"
                if ctx.inputs.get("use_worktree")
                else f"{ev.task.dir}/{ctx.inputs['artifact']}"
            )
            return [self.evaluate(ctx, cand)]

        if name == "evaluate":
            o = ev.output_json if isinstance(ev.output_json, dict) else {}
            v = score(o)
            if isinstance(ev, TaskDone) and v is not None:
                return self.succeeded(ctx, cand, v, o)
            if "fitness" not in o:
                s["bare"] += 1
                if s["bare"] >= 5:
                    s["reevaluate"], s["bare"] = ev.task.meta["cand"], 0
                    return [Attention("评测命令连续 5 次未产出含 fitness 的结果 JSON，请检查 evaluator 后恢复运行")]
            else:
                s["bare"] = 0
            return self.failed(ctx, cand, o.get("error") or str(getattr(ev, "error", "候选程序无效")))
        raise RuntimeError(f"未预期的任务名：{name}")

    def succeeded(self, ctx, cand, v, o):
        s = ctx.state
        lineage.attempt(s, cand, fitness=v, metrics=o.get("metrics", {}))
        lineage.finish(s, cand, outcome="repaired" if cand["attempt"] > 1 else "success")
        s["completed"] += 1
        new_best = s["best_fitness"] is None or v > s["best_fitness"]
        if new_best:
            s["best_fitness"] = v
        if new_best or s["completed"] % 5 == 0:
            ctx.headline(
                f"Progress {s['completed']}/{ctx.inputs['max_total_tasks']} · best {s['best_fitness']:.6g}",
                notify=True,
            )
        self.ask_notes(ctx, cand)
        plateau.observe(s, v)
        return self.refill(ctx)

    def failed(self, ctx, cand, error):
        s = ctx.state
        lineage.attempt(s, cand, fitness=None, error=error)
        if cand["attempt"] >= cand["max_attempts"]:
            lineage.finish(s, cand, outcome="all_failed")
            s["completed"] += 1
            if s["completed"] % 5 == 0:
                best_str = f"{s['best_fitness']:.6g}" if s["best_fitness"] is not None else "—"
                ctx.headline(f"Progress {s['completed']}/{ctx.inputs['max_total_tasks']} · best {best_str}", notify=True)
            self.ask_notes(ctx, cand)
            return self.refill(ctx)
        cand["attempt"] += 1
        if not cand.get("last_code_task"):
            return [self.implement(ctx, cand, selection.brief(s, ctx.inputs, cand))]
        return [self.debug(ctx, cand, error)]

    def ask_notes(self, ctx, cand):
        if ctx.inputs["notes_enabled"]:
            notes.enqueue(ctx.state, lineage.note_requests(ctx.state, cand))

    def refill(self, ctx):
        s, inp, out = ctx.state, ctx.inputs, []
        if inp["meta_evolve_enabled"] and plateau.should_request(s):
            meta.request(s)
        for mod, role in AUX:
            if mod.KIND not in s["aux"] and mod.pending(s):
                s["aux"][mod.KIND] = True
                out.append(self.agent(mod.KIND, role, mod.pending(s), [mod.KIND + ".json"]))
        while lineage.in_flight(s) < inp["max_concurrent_tasks"] and not meta.pending(s):
            if s["inserts"]:
                out.append(self.open(ctx, "user", text=s["inserts"].pop(0)))
            elif s["minted"] >= inp["max_total_tasks"] or lineage.root_barrier(s, inp["lineage_root_number"]):
                break
            else:
                s["minted"] += 1
                out.append(self.open(ctx, "planned", root=lineage.in_root_phase(s, inp["lineage_root_number"])))
        ctx.publish(lineage.panels(s))
        if not out and not lineage.in_flight(s) and not s["aux"]:
            return [Finish("budget_spent", summary=lineage.summary(s))]
        return out

    def open(self, ctx, tag, root=False, text=None):
        s, inp = ctx.state, ctx.inputs
        if text is not None:
            cand = lineage.open(s, tag, parent=selection.mentioned(s, text), refs=[], direction=text, attempts=EVO_ATTEMPTS)
        elif root:
            cand = lineage.open(
                s,
                tag,
                root=True,
                parent=None,
                refs=[inp["initial_program"]] if inp["initial_program"] else [],
                direction=s["directions"][lineage.roots(s) % len(s["directions"])],
                attempts=ROOT_ATTEMPTS,
            )
        else:
            parent = selection.parent(s, ctx.rng)
            cand = lineage.open(
                s,
                tag,
                parent=parent,
                refs=selection.references(s, parent, ctx.rng),
                direction=None,
                attempts=EVO_ATTEMPTS,
                guidance=meta.assign(s),
            )
        return self.implement(ctx, cand, selection.brief(s, inp, cand))

    def _workdir(self, ctx, cand, from_last_attempt=False):
        if not ctx.inputs.get("use_worktree"):
            return None
        if from_last_attempt and cand.get("last_code_task"):
            return {"from": f"task:{cand['last_code_task']}", "parents": [cand["last_code_task"]]}
        parent_task = lineage.code_task_of(ctx.state, cand.get("parent"))
        ref_tasks = [t for r in cand.get("refs", []) if (t := lineage.code_task_of(ctx.state, r))]
        base = f"task:{parent_task}" if parent_task else "HEAD"
        parents = ([parent_task] if parent_task else []) + ref_tasks
        return {"from": base, "parents": parents}

    def implement(self, ctx, cand, brief):
        cand["stage"] = "implement"
        deliverables = [] if ctx.inputs.get("use_worktree") else [ctx.inputs["artifact"]]
        return Task(
            kind="agent",
            name="implement",
            role="executor",
            tag=cand["tag"],
            brief=brief,
            deliverables=deliverables,
            workdir=self._workdir(ctx, cand, from_last_attempt=False),
            meta={"cand": cand["id"]},
        )

    def debug(self, ctx, cand, error):
        cand["stage"] = "debug"
        deliverables = [] if ctx.inputs.get("use_worktree") else [ctx.inputs["artifact"]]
        return Task(
            kind="agent",
            name="debug",
            role="executor",
            tag=cand["tag"],
            brief=selection.brief(ctx.state, ctx.inputs, cand, error=error),
            deliverables=deliverables,
            workdir=self._workdir(ctx, cand, from_last_attempt=True),
            meta={"cand": cand["id"], "attempt": cand["attempt"]},
        )

    def evaluate(self, ctx, cand):
        cand["stage"] = "evaluate"
        cwd = f"task:{cand['last_code_task']}" if ctx.inputs.get("use_worktree") else None
        return Task(
            kind="script",
            name="evaluate",
            cwd=cwd,
            timeout=ctx.inputs["eval_timeout"],
            resources=ctx.inputs.get("eval_resources") or None,
            argv=selection.evaluate_argv(ctx.inputs["evaluator"], cand["file"]),
            meta={"cand": cand["id"], "attempt": cand["attempt"]},
        )

    def agent(self, name, role, brief, deliverables):
        return Task(kind="agent", name=name, role=role, brief=brief, deliverables=deliverables)
```

### 3.4 与 FAST-Evolve 架构解耦对照总结

| 环节 | FAST-Evolve（紧耦合） | Grove + `methods/evotrias/`（解耦底座） |
|---|---|---|
| 主会话职责 | 299 行 Skill，手算根任务/演化任务的 `max_attempts=10/3`，专门拦截调度元指导 Worker | 极简通用 `/grove` 循环：只调 `grove_next(run_id)` 派发子代理或 `grove-waiter`，对算法零感知 |
| 执行者子代理 | 背诵 18 条算法铁律，在任务内调 7 个 EvoTrias 专属 MCP 工具并自己跑评测脚本记分 | 只读 `order.md`（父代/参考/Notes/指导均已由 `flow.py` 注入正文），改完代码调唯一原子工具 `grove_done` |
| 客观评测与长训 | 子代理自己在 `Bash` 内同步跑验证器，不支持多日脱离客户端 GPU 训练与占卡排队 | `grove_done` 瞬间由基座拉起独立 `evaluate` 后台进程（支持 GPU/端口令牌池排队、流式异常中止与离线续跑） |
| 多文件仓库与追溯 | 所有子代理挤在同一工作目录改单文件 `solution.py`，靠 `PreToolUse` 限路径（漏拦 `Bash`） | `use_worktree: true` 一键切换至独立 Git Worktree + 双层防作弊守卫 + 永久 Git Commit / `git diff` DAG |
