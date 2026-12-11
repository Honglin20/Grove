"""Demo of the chart kit: every panel type, rendered from the three real runs where they have matching data, and from
numbers read off evotrias.github.io where they have not (those panels say so in their caption).

    python -I -X utf8 chartkit_demo.py            writes v4/kit-light.html, v4/kit-dark.html, v4/style.html
"""
from __future__ import annotations

import html
import math
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
for folder in (HERE, HERE / "v2"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import chartkit  # noqa: E402
import mock as m  # noqa: E402
import mock2 as q  # noqa: E402
from chartkit import css, fmt, num, pick, seg  # noqa: E402
from chartkit_series import LANES, render_panel, running_best  # noqa: E402

OUT = HERE / "v4"
SAMPLE = "示例数据取自 evotrias.github.io 的结果图（刻度位置为估读），只用来展示样式；不是本项目的数据。"


def objective(data: dict) -> tuple[str, bool]:
    obj = ((data["run"]["config"].get("scoring") or {}).get("objective") or {})
    return obj.get("metric") or "fitness", obj.get("direction") == "minimize"


def progress(data: dict, over_clock: bool = False, y_tail: list | None = None, x_range: list | None = None, **extra) -> dict:
    metric, minimize = objective(data)
    rows = data["series"]
    t0 = datetime.fromisoformat(rows[0]["ts"].replace("Z", "+00:00"))

    def at(index: int) -> float:  # where an attempt sits on x: its number, or seconds since the run started
        return index if not over_clock else (datetime.fromisoformat(rows[index]["ts"].replace("Z", "+00:00")) - t0).total_seconds()

    scored = [(at(i), r["fitness"]) for i, r in enumerate(rows) if r.get("valid")]
    base = (data["state"].get("baseline") or {}).get("fitness")
    out = {"x": {"label": "运行时间" if over_clock else "评分次数", "kind": "time" if over_clock else "index",
                 "unit": "s" if over_clock else None, "range": x_range},
           "y": {"label": metric, "direction": "min" if minimize else "max",
                 "tail": y_tail, "tail_ticks": [base] if y_tail else None},
           "series": [{"id": "best", "name": "历史最优", "role": "primary", "points": running_best(scored, (lambda a, b: a < b) if minimize else (lambda a, b: a > b))}],
           "attempts": [(at(i), r["fitness"] if r.get("valid") else None) for i, r in enumerate(rows)],
           "refs": [{"value": base, "label": "基线", "role": "dim-2"}] if isinstance(base, (int, float)) else []}
    out.update(extra)
    return out


def lineage(data: dict, lanes_of, label_of, cursor=None, **extra) -> dict:
    """A tidy lineage: x by generation, one band of rows per lane, node size by quality."""
    nodes = {n["id"]: n for n in data["tree"]["nodes"]}
    scored = [n["fitness"] for n in nodes.values() if m.valid(n) and n["id"] != "base"]
    lo, hi = math.log(min(scored)), math.log(max(scored))
    edges: dict[str, list[str]] = {}
    for e in data["tree"].get("extra_edges") or []:
        edges.setdefault(e["to"], []).append(e["from"])
    out_nodes = []
    for n in data["tree"]["nodes"]:
        parent = (n.get("parents") or [None])[0]
        fitness = n["fitness"] if m.valid(n) and n["id"] != "base" else None
        quality = None if fitness is None else (-1 if objective(data)[1] else 1) * (math.log(fitness) - (hi + lo) / 2) / (hi - lo) + 0.5  # 0..1, and 1 is the best
        out_nodes.append({"id": n["id"], "label": label_of(n), "gen": n.get("round", 0), "lane": None if n["id"] == "base" else lanes_of(n),
                          "parent": parent, "order": int(n["id"][1:]) if n["id"][1:].isdigit() else 0, "quality": quality, "state": n["status"],
                          "insp": [s for s in edges.get(n["id"], []) if s != parent]})
    depth = {}
    for n in sorted(out_nodes, key=lambda q: q["order"]):
        depth[n["id"]] = 0 if n["parent"] is None else depth.get(n["parent"], -1) + 1
    for n in out_nodes:
        n["gen"] = depth[n["id"]]
    out = {"nodes": out_nodes, "lanes": extra.pop("lanes"), "best": (data["state"].get("best") or {}).get("node"), "cursor": cursor}
    out.update(extra)
    return out


def panels() -> list[dict]:
    running, items = q.projects()          # mcts-nas (simulated running), nas-mnist, orca (simulated running), evotrias
    nas, evotrias = items[0], items[3]
    orca = m.load_run("orca")              # the finished run, for the wall-clock chart
    nas_finished = m.load_run("mcts-nas")   # the finished run: panels that are pure data use it, not the simulated one
    out: list[dict] = []

    # ---- process charts
    def round_bands(data: dict) -> list[dict]:  # one band per round, read off the series: a round owns its scores, the baseline belongs to none
        out_ = []
        for k, rnd in enumerate(sorted({r["round"] for r in data["series"] if r.get("valid") and r.get("round")})):
            xs = [i for i, r in enumerate(data["series"]) if r.get("valid") and r["round"] == rnd]
            out_.append({"from": xs[0] - 0.5, "to": xs[-1] + 0.5, "label": f"第 {rnd} 轮", "role": "primary" if k % 2 == 0 else "amber"})
        return out_

    out.append({"id": "nas-progress", "type": "progress", "title": "历史最优", "overline": "mcts-nas · 模拟运行中", "span": 2, "height": 330,
                "caption": "空心圆是每一次评分自己的值；阶梯线是到该次评分为止的最优值。带色区间是轮次，竖线是回放头。数据是已完成的那次运行，“运行中”的状态是为展示回放编的。",
                "data": progress(nas, cursor=8.6, x_range=[0, 10], bands=round_bands(nas))})
    notes = {}
    for panel in evotrias["state"].get("panels") or []:
        if panel["id"] == "evotrias_notes":
            for row in (panel.get("data") or {}).get("rows") or []:
                task = str(row[4]).replace("task_", "").lstrip("0") or "0"
                notes[int(task)] = row[2]
    out.append({"id": "evo-progress", "type": "progress", "title": "历史最优", "overline": "evotrias · 进程", "span": 2, "height": 360,
                "caption": "纵轴在 1.2 处断开：上面是候选所在的区间，下面压缩放基线（43.65），否则 1600 倍的差距会把整条曲线压在底部。标记是工作流写入的 Note。",
                "data": progress(evotrias, y_tail=[1.2, 50], marks=[{"x": t, "y": evotrias["series"][t]["fitness"], "label": f"P{k + 1}", "role": "good", "offset": 26 + 10 * k}
                                                                    for k, t in enumerate(sorted(notes))],
                                 bands=[{"from": 0.5, "to": 4.5, "label": "根阶段", "role": "lilac"}])})
    def first_gain_seconds(data: dict) -> float:  # how long after the baseline the score first moved
        rows_, base_v = data["series"], data["state"]["baseline"]["fitness"]
        first = next(r for r in rows_[1:] if r.get("valid") and r["fitness"] != base_v)
        start = datetime.fromisoformat(rows_[0]["ts"].replace("Z", "+00:00"))
        return (datetime.fromisoformat(first["ts"].replace("Z", "+00:00")) - start).total_seconds()

    out.append({"id": "orca-clock", "type": "progress", "title": "历史最优（按运行时间）", "overline": "orca · 进程 · 已完成",
                "caption": "横轴换成真实时间：工作流给的是自运行开始的秒数，页面按分钟标。区间是基线之后、第一次改进之前，回答“多久之后变好”。",
                "data": progress(orca, over_clock=True, bands=[{"from": 0, "to": first_gain_seconds(orca), "label": "第一次改进之前", "role": "primary"}])})
    nas_finished = m.load_run("mcts-nas")
    out.append({"id": "nas-clock", "type": "progress", "title": "历史最优（按运行时间）", "overline": "mcts-nas · 已完成的同一次运行",
                "caption": "三次真实运行的同一张图：阶梯的高度是改进的幅度，横向的距离是两次改进之间隔了多久。",
                "data": progress(nas_finished, over_clock=True)})

    # ---- pareto
    front = {item["node"] for item in (nas_finished["state"].get("front") or {}).get("pareto") or []}
    base_m = (nas_finished["state"].get("baseline") or {})
    out.append({"id": "nas-pareto", "type": "scatter", "title": "帕累托前沿", "overline": "mcts-nas · 两个指标 · 已完成的运行", "span": 2, "height": 380,
                "caption": "实心点是工作流记录的前沿（按任务的全部指标算），在这两个指标上也没被压住；青色空心环是前沿成员，但靠别的指标入选，在这张图上看得像被压住。阶梯是这两个指标的边界。基线在两个轴的刻度之外，写在左下角。",
                "data": {"x": {"label": "params_m", "direction": "min"}, "y": {"label": "proxy_acc", "direction": "max"},
                         "points": [{"id": n["id"], "x": n["metrics"]["params_m"], "y": n["metrics"]["proxy_acc"], "front": n["id"] in front}
                                    for n in nas_finished["tree"]["nodes"] if m.valid(n) and n["id"] != "base"],
                         "baseline": {"x": base_m.get("metrics", {}).get("params_m"), "y": base_m.get("fitness"), "label": "base"},
                         "constraint": {"value": 0.3, "at_most": True, "label": "约束上限 0.3"}}})

    # ---- lineage replay
    lane_list = [{"id": f"c{i}", "label": f"谱系 c{i}"} for i in range(1, 5)]
    evo = lineage(evotrias, lambda n: (n.get("display") or {}).get("group", "谱系 c1").split(" ")[-1], lambda n: n["id"], cursor=13, lanes=lane_list)
    for n in evo["nodes"]:
        n["order"] = 0 if n["id"] == "base" else int(n["id"][1:])
        if int(n["order"]) in notes:
            n["badges"] = ["note"]
    evo["head"] = {"title": "evotrias · r1 · profile strict", "stats": [("任务", "13/16", False), ("当前最优", "0.0271", True)]}
    task13 = next(n for n in evotrias["tree"]["nodes"] if n["id"] == "c13")
    evo_by = {n["id"]: n for n in evotrias["tree"]["nodes"]}

    def gain(cid: str) -> str:  # improvement over the target parent, from the run's own numbers
        parent = evo_by[cid]["parents"][0]
        return f"较父代 {parent} 改进 {(evo_by[parent]['fitness'] - evo_by[cid]['fitness']) / evo_by[parent]['fitness'] * 100:.2f}%"

    def note_of(cid: str) -> str:
        return (evo_by[cid].get("display") or {}).get("note") or ""

    evo["side"] = {"capsule": {"head": "上下文", "title": "task_13", "phase": "演化阶段",
                               "rows": [["父代 target", "task_12"], ["参考", "c10、c7、c4"], ["fitness", num(evo_by["c13"]["fitness"])], ["谱系", "c4"]]},
                   "events": [{"kind": "positive note · task_13", "title": "c13 刷新了当前最优", "role": "good",
                               "body": f"{gain('c13')}，工作流写入一条 Note，之后的任务会按相关度读取它。"},
                              {"kind": "positive note · task_12", "title": f"c12 {gain('c12')}", "role": "good", "body": note_of("c12")}] }
    evo["focus"] = "c13"
    out.append({"id": "evo-lineage", "type": "lineage", "title": "谱系回放", "overline": "evotrias · 流程", "span": 2, "height": 440,
                "caption": "每一行是一个谱系（根方向），横向是代数。圆越大越好；右上角的橙点是 Note；虚线是这次任务参考过的其他候选。灰掉的是回放头之后还没发生的任务。",
                "data": evo})
    nas_lanes = [{"id": f"c{i}", "label": f"子树 c{i}"} for i in range(1, 5)]
    def lane_of(n):
        while n.get("parents") and n["parents"][0] != "base":
            n = next(x for x in nas["tree"]["nodes"] if x["id"] == n["parents"][0])
        return n["id"]
    nl = lineage(nas, lane_of, lambda n: n["id"], lanes=nas_lanes)
    scored_nas = [n for n in nas["tree"]["nodes"] if m.valid(n) and n["id"] != "base"]
    nl["head"] = {"title": "mcts-nas · r1 · tree · uct · 模拟运行中",
                  "stats": [("已评分", f"{len(scored_nas)} 个", False), ("实验中", "2 个", False), ("当前最优", num(max(n["fitness"] for n in scored_nas)), True)]}
    c8 = next(n for n in nas["tree"]["nodes"] if n["id"] == "c8")
    diff = (nas["dir"] / "nodes" / "c8" / "diff.patch").read_text(encoding="utf-8", errors="replace").splitlines()
    plus, minus = sum(1 for q in diff if q.startswith("+") and not q.startswith("+++")), sum(1 for q in diff if q.startswith("-") and not q.startswith("---"))
    nl["side"] = {"capsule": {"head": "节点", "title": "c8", "phase": "运行中 · 第 3 轮",
                              "rows": [["父代", c8["parents"][0]], ["proxy_acc", num(c8["fitness"])], ["较基线", f"+{(c8['fitness'] - base_m['fitness']) / base_m['fitness'] * 100:.1f}%"],
                                       ["改动", f"{' '.join(c8['changed_files'])}  +{plus} −{minus}"], ["轮次", f"第 {c8['round']} 轮"]]},
                  "events": [{"kind": "第 3 轮", "title": "c9、c10 实验中", "role": "primary",
                              "body": "两个新提案正在评估：c9 的父代是 c8，c10 的父代是 c4。"}]}
    nl["focus"] = "c8"
    out.append({"id": "nas-lineage", "type": "lineage", "title": "谱系回放", "overline": "mcts-nas · 流程 · 模拟运行中", "span": 2, "height": 400,
                "caption": "搜索树也可以这样看：横向是轮次，每一行是 base 下的一个子树。虚线圆和虚线是编出来的“实验中”节点；真实的那次运行已经跑完。",
                "data": nl})

    # ---- stems
    by = {n["id"]: n for n in evotrias["tree"]["nodes"]}
    stems = []
    for n in evotrias["tree"]["nodes"]:
        if n["id"] == "base":
            continue
        parent = by[n["parents"][0]]
        change = (n["fitness"] - parent["fitness"]) / parent["fitness"]
        stems.append({"x": int(n["id"][1:]), "from": parent["fitness"] if n["parents"][0] != "base" else None, "to": n["fitness"],
                      "kind": "root" if n["parents"][0] == "base" else "good" if change < -0.05 else "bad" if change > 0.05 else "plain",
                      "label": f"P{sorted(notes).index(int(n['id'][1:])) + 1}" if int(n["id"][1:]) in notes else None, "offset": 24 + 12 * (int(n["id"][1:]) % 3),
                      "role": LANES[int(n["id"][1:]) - 1] if n["id"][1:].isdigit() and int(n["id"][1:]) <= len(LANES) else None})
    out.append({"id": "evo-stems", "type": "stems", "title": "子代相对父代", "overline": "evotrias · 每次尝试", "span": 2, "height": 340,
                "caption": "每个任务一根竖线：从父代的 fitness 到自己的。绿色是明显变好（这次运行里每个任务都比父代好）。P 是写了 Note 的任务。",
                "data": {"rows": stems, "y": {"label": "tour_gap", "direction": "min"}, "x": {"label": "任务"},
                         "zones": [{"to": 4, "label": "根阶段 · 4 个方向"}]}})

    # ---- ranked bars, stats, table
    ranked = sorted((n for n in evotrias["tree"]["nodes"] if m.valid(n) and n["id"] != "base"), key=lambda n: n["fitness"])[:10]
    out.append({"id": "evo-ranked", "type": "bars", "title": "排行榜 · 前 10", "overline": "evotrias · tour_gap（越小越好）",
                "caption": "条的长短就是数值；工作流只说“越小越好”，排序和谁排第一由渲染器决定。",
                "data": {"rows": [{"label": n["id"], "value": n["fitness"]} for n in ranked],
                         "direction": "min", "domain": [0, 0.15], "dec": 4, "x": {"label": "tour_gap（越小越好）"}}})
    out.append({"id": "site-ranked", "type": "bars", "title": "排名条形图（带参考刻度）", "overline": "样式示例 · 非本项目数据",
                "caption": SAMPLE, "data": {"rows": [
                    {"label": "EvoTrias", "value": 80.67, "ref": 76.0, "role": "primary", "delta": {"text": "+20.1% vs CORAL-4", "role": "good"}},
                    {"label": "CORAL-4", "value": 67.14, "ref": 60.0, "role": "coral"}, {"label": "OpenEvolve", "value": 65.77, "ref": 55.5, "role": "neutral"},
                    {"label": "AdaEvolve", "value": 65.57, "ref": 55.5, "role": "blue"}, {"label": "CORAL-1", "value": 64.74, "ref": 58.5, "role": "amber"},
                    {"label": "EvoX", "value": 63.27, "ref": 59.5, "role": "violet"}], "sort": False, "key": "条 = 中位数 · 刻度 = 均值", "dec": 2, "x": {"label": "Frontier-CS 分数"}}})
    def hms(seconds: float) -> str:
        return f"{int(seconds // 60)}m{int(seconds % 60):02d}s" if seconds < 3600 else f"{int(seconds // 3600)}h{int(seconds % 3600 // 60):02d}m"

    best_evo = evotrias["state"].get("best") or {}
    base_evo = (evotrias["state"].get("baseline") or {}).get("fitness")
    rounds, wall = [(evotrias["state"].get("budget") or {}).get(key) or {} for key in ("rounds", "walltime")]
    over = wall.get("used_s", 0) > wall.get("limit_s", 0)
    out.append({"id": "evo-stats", "type": "stats", "span": 2, "title": "", "data": {"items": [  # every number from state.json
        {"value": num(best_evo["fitness"]), "caption": f"当前最优 {best_evo['node']}", "compare": f"tour_gap · 基线 {num(base_evo)}"},
        {"value": fmt((best_evo["fitness"] - base_evo) / base_evo * 100, 1) + "%", "caption": "较基线", "compare": f"{fmt(best_evo['fitness'] - base_evo, 2)} · 越小越好"},
        {"value": str(rounds["used"]), "unit": f"/{rounds['limit']}", "caption": "轮次",
         "compare": "没用完 · 时间预算先用完" if over and rounds["used"] < rounds["limit"] else "预算用完"},
        {"value": hms(wall["used_s"]), "caption": "用时",
         "compare": (f"预算 {hms(wall['limit_s'])} · 超出 {hms(wall['used_s'] - wall['limit_s'])}" if over else f"预算 {hms(wall['limit_s'])}")}]}})
    ranked_nas = sorted((n for n in nas_finished["tree"]["nodes"] if m.valid(n) and n["id"] != "base"), key=lambda n: -n["fitness"])
    base_nas = base_m.get("fitness")
    out.append({"id": "nas-table", "type": "table", "span": 2, "title": "排行榜", "overline": "mcts-nas · proxy_acc · 已完成的运行",
                "caption": "表头的箭头是方向，由 direction 加上去的；浅蓝一列是排序依据；名次徽标只在排序依据那一列。",
                "data": {"columns": ["#", "节点", "proxy_acc", "params_m", "latency_ms", "较基线", "轮次"], "highlight": 2, "delta": 5,
                         "direction_col": 2, "direction": "max",
                         "rows": [[str(i), n["id"], f"{n['fitness']:.4f}",
                                   f"{n['metrics']['params_m']:.4f}", f"{n['metrics']['latency_ms']:.2f}",
                                   ("+" if n["fitness"] > base_nas else "−") + f"{abs((n['fitness'] - base_nas) / base_nas * 100):.1f}%", f"第 {n['round']} 轮"]
                                  for i, n in enumerate(ranked_nas[:8], start=1)]}})

    # ---- what the strategies push today, in the shapes of Appendix D: unchanged, and still drawn
    pushed = {panel["id"]: panel for panel in evotrias["state"].get("panels") or []}
    out.append({"id": "evo-markdown", "type": "markdown", "title": pushed["evotrias_search"]["title"],
                "overline": "evotrias 现在就推的面板 · 类型 markdown",
                "caption": "形状一个字没改（附录 D 的 {text}）：现有的面板在新看板里照样能画。", "data": pushed["evotrias_search"]["data"]})
    rows_f = [r for r in nas_finished["series"] if r.get("valid")]
    out.append({"id": "legacy-line", "type": "line", "title": "附录 D 的旧写法：line", "span": 2, "overline": "兼容性 · mcts-nas 真实数据",
                "caption": "形状不变（{x, series}），新看板照样画：都是折线，没有阶梯、空心圆和参考线。",
                "data": {"x": "评分次数", "series": [
                    {"name": "历史最优", "points": running_best([(i, r["fitness"]) for i, r in enumerate(rows_f)], lambda a, b: a > b)},
                    {"name": "每次评分", "points": [(i, r["fitness"]) for i, r in enumerate(rows_f)]}]}})
    out.append({"id": "evo-tasks", "type": "table", "span": 2, "title": pushed["evotrias_tasks"]["title"],
                "overline": "evotrias 现在就推的面板 · 类型 table", "caption": "形状一个字没改。空着的格子画成短横线，不写 None。",
                "data": pushed["evotrias_tasks"]["data"]})

    # ---- the rest, with numbers read off the site
    out.append({"id": "site-grouped", "type": "grouped", "title": "分组柱状图", "overline": "样式示例 · 非本项目数据", "caption": SAMPLE + "第三根柱的颜色表示 OOD 相对 Original 的变化：青色是变好，珊瑚色和琥珀色是变差。",
                "tools": [{"kind": "segment", "param": "exposure", "options": ["Protected", "Exposed"], "on": 0}],
                "data": {"series": [{"label": "Original", "role": "neutral"}, {"label": "IID", "role": "blue"}, {"label": "OOD", "role": "primary"}],
                         "y": {"range": [0.6, 0.82]},
                         "groups": [{"label": "CORAL-1", "values": [0.664, 0.646, 0.639], "roles": [None, None, "amber"], "caption": {"text": "gap −0.025", "role": "bad"}},
                                    {"label": "CORAL-4", "values": [0.708, 0.716, 0.731], "roles": [None, None, "coral"], "caption": {"text": "gap +0.023", "role": "good"}},
                                    {"label": "EvoTrias", "values": [0.733, 0.732, 0.741], "caption": {"text": "gap +0.007", "role": "good"}, "role": "primary"}]}})
    out.append({"id": "site-tradeoff", "type": "tradeoff", "title": "柱线双轴图", "overline": "样式示例 · 非本项目数据", "caption": SAMPLE,
                "tools": [{"kind": "select", "param": "c", "options": ["1", "2", "3", "4", "8"], "on": 3, "knee": 3,
                           "readout": [["c =", "4"], ["", "3.9× faster"], ["fitness", "−0.0076"]]}],
                "data": {"x": ["c=1", "c=2", "c=3", "c=4", "c=8"], "bars": {"label": "wall-clock (min)", "values": [500, 320, 205, 138, 78], "labels": ["", "−35%", "−58%", "−74%", "−85%"]},
                         "line": {"label": "Δ fitness", "values": [0, -0.0095, -0.0128, -0.0076, -0.0308]}, "select": 3, "knee": 3, "knee_label": "拐点"}})
    rows = [("Full EvoTrias", 0.0, "primary"), ("w/o Notes", -1.9, "bad"), ("w/o Meta-guidance", -3.3, "bad"), ("w/o adaptation (Π₀)", -5.5, "bad"),
            ("n_dir = 1", -7.7, "bad"), ("n_dir = 2", -2.2, "bad"), ("Claude Code + DS-V4-Flash", -3.1, "amber"), ("OpenCode + GLM-5.2", 0.7, "good"),
            ("OpenCode + DS-V4-Flash", -3.2, "amber"), ("OpenCode + Opus-5", 11.1, "good")]
    out.append({"id": "site-deviation", "type": "deviation", "title": "偏差图", "overline": "样式示例 · 非本项目数据", "caption": SAMPLE,
                "tools": [{"kind": "segment", "param": "task", "options": ["Signal Proc.", "Circle Pack."], "on": 0}],
                "data": {"rows": [{"label": name, "value": 0.7329 * (1 + pct / 100), "ci": 0.0025, "ref": i == 0, "role": role} for i, (name, pct, role) in enumerate(rows)],
                         "separators": [1, 6]}})
    out.append({"id": "site-slope", "type": "slope", "title": "偏移图", "overline": "样式示例 · 非本项目数据", "caption": SAMPLE,
                "data": {"range": [0.62, 0.82], "diagonal_label": "零差距 (OOD = Original)", "region_label": "能迁移 ↑", "from_label": "protected", "to_label": "exposed",
                         "rows": [{"label": "EvoTrias", "from": [0.7405, 0.7405], "to": [0.8012, 0.7230], "primary": True},
                                  {"label": "CORAL-4", "from": [0.7052, 0.7235], "to": [0.7905, 0.7105], "role": "coral"},
                                  {"label": "CORAL-1", "from": [0.6585, 0.6355], "to": [0.7970, 0.7058], "role": "amber", "label_below": True}],
                         "x": {"label": "Original score"}, "y": {"label": "OOD held-out score"}}})
    return out


def page(title: str, intro: str, body: str, theme: str) -> str:
    return (f'<!doctype html><html lang="zh-CN" data-theme="{theme}"><head><meta charset="utf-8"><title>{html.escape(title)}</title>'
            f'<style>{css()}</style></head><body><div class="wrap"><div class="page-h"><div><h1>{html.escape(title)}</h1><p>{intro}</p></div></div>'
            f"{body}</div></body></html>")


WIDTH = {1: 612, 2: 1244}  # plot widths inside a half / full card


def render_all(items: list[dict]) -> str:
    return '<div class="ggrid">' + "".join(render_panel(p, WIDTH[p.get("span", 1)]) for p in items) + "</div>"


def style_page() -> str:
    def swatches(names: list[str], prefix: str = "") -> str:
        return '<div class="sw">' + "".join(f'<span><i style="background:var(--{n})"></i><code>--{prefix}{n}</code></span>' for n in names) + "</div>"
    body = f"""
<div class="ggrid">
<section class="gcard" style="--span:2"><header class="gh"><div class="ght"><div class="ov">令牌 · 配色</div><h3>颜色只表达状态、选中和数据</h3></div></header>
  <p class="gfoot" style="margin:0 0 10px">墨色三级、灰三级；一个主色（青）给“我们关心的那条线”；好 / 坏 / 警告 / 禁忌各一色；对比序列五个。</p>
  {swatches(["ink", "ink-2", "ink-3", "dim", "dim-2", "faint"])}
  {swatches(["accent", "teal", "good", "amber", "coral", "bad", "indigo", "violet", "lilac"])}
  {swatches(["s1", "s2", "s3", "s4", "s5"], "s")}
</section>
<section class="gcard" style="--span:2"><header class="gh"><div class="ght"><div class="ov">令牌 · 字体与线条</div><h3>三种字体、两种线宽</h3></div></header>
  <div class="spec"><div><span class="ov">标题 / 大数字</span><p class="sp-disp">历史最优 0.9579</p></div>
  <div><span class="ov">正文</span><p class="sp-sans">空心圆是每一次评分自己的值。</p></div>
  <div><span class="ov">坐标、数值、标注（等宽）</span><p class="sp-mono">iteration 0.70 · +12.4% · c13</p></div></div>
  <div class="spec"><div><span class="ov">主线 3px · 对比线 1.7px / 85%</span><p class="sp-lines"><i style="background:var(--accent);height:3px"></i><i style="background:var(--s1);height:2px;opacity:.85"></i><i style="background:var(--s2);height:2px;opacity:.85"></i></p></div>
  <div><span class="ov">参考线（虚线）· 网格 · 底线</span><p class="sp-lines"><i style="background:repeating-linear-gradient(90deg,var(--dim-2) 0 4px,transparent 4px 7px);height:2px"></i><i style="background:var(--grid);height:2px"></i><i style="background:var(--axis);height:2px"></i></p></div>
  <div><span class="ov">点：尝试（空心）· 事件（实心）· 菱形</span><p class="sp-lines"><i class="o" style="border-color:var(--dim-2)"></i><i class="d" style="background:var(--amber)"></i><i class="dm" style="border-color:var(--lilac)"></i></p></div></div>
</section>
<section class="gcard" style="--span:2"><header class="gh"><div class="ght"><div class="ov">令牌 · 卡片与控件</div><h3>面板 = 卡片头 + 图 + 图例 + 图注</h3></div></header>
  <div class="spec">
   <div><span class="ov">卡片</span><p class="sp-box">圆角 24 · 白到浅灰的渐变面 · 1px 渐变描边 · 两层很淡的阴影</p></div>
   <div><span class="ov">分段切换</span><p>{seg(["Signal Proc.", "Circle Pack.", "LLM-SQL"])}</p></div>
   <div><span class="ov">选择芯片</span><p>{pick(["1", "2", "3", "4", "8"], 3, knee=3)}</p></div>
   <div><span class="ov">图例（可点，关掉变淡）</span><p>{legend_html()}</p></div>
  </div>
</section>
</div>"""
    return body


def legend_html() -> str:
    from chartkit import legend
    return legend([("line", "primary", "历史最优"), ("ring", "dim-2", "每次尝试"), ("dash", "dim-2", "基线"), ("band", "bad", "超出约束")])


def index_page() -> str:
    """The entry page: links to the pages, then the tiles of both themes that were shot last."""
    def tiles(theme: str) -> str:
        folder = OUT / "shots"
        shots = sorted(folder.glob(f"kit-{theme}-[0-9].png"), key=lambda q: int(q.stem.rsplit("-", 1)[1])) if folder.is_dir() else []
        return "".join(f'<figure class="ix-fig"><img src="shots/{q.name}" alt=""><figcaption>{q.name}</figcaption></figure>' for q in shots)

    links = [("kit-light.html", "全部面板 · 浅色"), ("kit-dark.html", "全部面板 · 深色"), ("style.html", "令牌 · 浅色"), ("style-dark.html", "令牌 · 深色")]
    body = ('<nav class="ix-nav">' + "".join(f'<a class="ix-link" href="{href}">{label}</a>' for href, label in links) + "</nav>"
            + '<h2 class="ix-h">浅色</h2>' + tiles("light") + '<h2 class="ix-h">深色</h2>' + tiles("dark"))
    return page("Grove 图表能力 · 原型 · 入口", "静态原型，不是产品页面。每一张是一页完整截图的一段，点上面的链接看可以缩放的页面。", body, "light")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    items = panels()
    intro = ("标“mcts-nas / evotrias / orca”的图用的是三次真实运行的数据；其中两张标“模拟运行中”，数据是真实的，运行状态是为展示回放编的。"
             "标“样式示例”的图数字取自 evotrias 站点，只用来对照样式。"
             "同一套令牌、同一组渲染器，浅色和深色只差变量。")
    for theme in ("light", "dark"):
        (OUT / f"kit-{theme}.html").write_text(page("Grove 图表能力 · 原型", intro, render_all(items), theme), encoding="utf-8")
    style_intro = "从 evotrias.github.io 提取的视觉规格，整理成变量。渲染器只引用变量名，不写死颜色和字体。"
    (OUT / "style.html").write_text(page("Grove 图表风格 · 令牌", style_intro, style_page(), "light"), encoding="utf-8")
    (OUT / "style-dark.html").write_text(page("Grove 图表风格 · 令牌 · 深色", style_intro, style_page(), "dark"), encoding="utf-8")
    (OUT / "index.html").write_text(index_page(), encoding="utf-8")
    print("written", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
