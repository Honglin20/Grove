"""The card layout of the ``lineage`` renderer: one card per node when a node carries a name or a summary."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

from grove.plot.charts import _lineage_cards as layout
from grove.plot.charts import render_lineage, render_panel_svg, text_px_width
from grove.plot.validator import PanelValidator

SVG_NS = "{http://www.w3.org/2000/svg}"
CARD_W = layout._CARD_W


def _panel(
    nodes: list[dict[str, Any]], *, best: str | None = None, lanes: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {
        "id": "p",
        "type": "lineage",
        "title": "树",
        "data": {"nodes": nodes, "best": best, "lanes": lanes or [{"id": "l", "label": "主干"}]},
    }


def _cards(svg: str) -> list[dict[str, Any]]:
    root = ET.fromstring(svg)
    out: list[dict[str, Any]] = []
    for group in root.iter(f"{SVG_NS}g"):
        if group.attrib.get("class") != "lineage-node":
            continue
        tx, ty = (float(v) for v in group.attrib["transform"][len("translate(") : -1].split(","))
        rect = next(r for r in group.iter(f"{SVG_NS}rect") if r.attrib.get("class") == "card")
        ring = next(c for c in group.iter(f"{SVG_NS}circle") if c.attrib.get("data-main-ring") == "1")
        texts = [
            {
                "cls": t.attrib["class"],
                "x": float(t.attrib["x"]),
                "y": float(t.attrib["y"]),
                "anchor": t.attrib.get("text-anchor"),
                "text": "".join(t.itertext()),
            }
            for t in group.iter(f"{SVG_NS}text")
        ]
        out.append(
            {
                "id": group.attrib["data-node-id"],
                "state": group.attrib["data-node-state"],
                "name": group.attrib.get("data-node-name"),
                "summary": group.attrib.get("data-node-summary"),
                "card": group.attrib.get("data-card"),
                "title": "".join(next(group.iter(f"{SVG_NS}title")).itertext()),
                "x": tx,
                "y": ty,
                "w": float(rect.attrib["width"]),
                "h": float(rect.attrib["height"]),
                "ring": float(ring.attrib["r"]),
                "ring_cy": float(ring.attrib["cy"]),
                "texts": texts,
            }
        )
    return out


def _boxes_do_not_overlap(cards: list[dict[str, Any]]) -> None:
    for i, a in enumerate(cards):
        for b in cards[i + 1 :]:
            overlap_x = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
            overlap_y = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
            assert not (overlap_x > 0.5 and overlap_y > 0.5), f"cards {a['id']} and {b['id']} overlap"


def _text_stays_inside(cards: list[dict[str, Any]]) -> None:
    sizes = {"cname": 12.5, "csum": 11.5, "cmeta": 10.5}
    for card in cards:
        # A card's contents are written in the group's own coordinates: adding the group's own offset again
        # would put every line a card or more below its box.
        first_line = layout._CARD_LINE * 1.5 - 4.5
        assert abs(card["ring_cy"] - (first_line - 4.0)) < 0.01, (card["id"], card["ring_cy"])
        # The id ends the first line, or the last one when the name needed the whole first line; it is left out
        # altogether when it would cost a badge its place
        ids = [t for t in card["texts"] if t["anchor"] == "end"]
        assert all(t["y"] >= first_line and abs((t["y"] - first_line) % layout._CARD_LINE) < 0.01 for t in ids), (
            card["id"], card["texts"]
        )
        # An id on the name line leaves the name its room: the two never run into each other
        for ident in ids:
            for text in card["texts"]:
                if text is not ident and text["y"] == ident["y"]:
                    room = ident["x"] - text_px_width(ident["text"], font_px=sizes[ident["cls"]]) - 4.0
                    assert text["x"] + text_px_width(text["text"], font_px=sizes[text["cls"]]) <= room, (
                        card["id"], text, ident
                    )
        for text in card["texts"]:
            assert 2.0 <= text["y"] <= card["h"] - 3.0, (card["id"], text)
            width = text_px_width(text["text"], font_px=sizes[text["cls"]])
            if text["anchor"] == "end":
                assert text["x"] - width >= 2.0, (card["id"], text)
            else:
                assert text["x"] + width <= CARD_W - 2.0, (card["id"], text)


def _node(nid: str, *, parent: str | None = None, gen: int = 0, order: int = 1, **extra: Any) -> dict[str, Any]:
    return {
        "id": nid,
        "label": nid,
        "gen": gen,
        "lane": "l",
        "parent": parent,
        "order": order,
        "quality": 0.5,
        "state": "done",
        **extra,
    }


def test_a_node_with_a_name_or_a_summary_is_drawn_as_a_card_and_otherwise_stays_a_circle() -> None:
    bare = [_node("a"), _node("b", parent="a", gen=1)]
    assert 'data-card="1"' not in render_lineage(_panel(bare)["data"])[0]
    assert 'data-main-ring="1"' in render_lineage(_panel(bare)["data"])[0]

    named = [_node("a", name="参数校准"), _node("b", parent="a", gen=1)]
    cards_svg = render_lineage(_panel(named)["data"])[0]
    assert cards_svg.count('data-card="1"') == 2
    assert 'class="lin-cards"' in cards_svg and 'width="' in cards_svg and 'height="' in cards_svg

    summarised = [_node("a"), _node("b", parent="a", gen=1, summary="未超过")]
    assert render_lineage(_panel(summarised)["data"])[0].count('data-card="1"') == 2

    # A name that is not a string does not switch the layout on
    odd = [_node("a", name=42, summary=None), _node("b", parent="a", gen=1)]
    assert 'data-card="1"' not in render_lineage(_panel(odd)["data"])[0]


def test_cards_carry_name_summary_and_badges_and_keep_their_full_text_in_the_title() -> None:
    nodes = [
        _node(
            "a",
            name="参数校准",
            summary="把猜测从 50000 改成 46459",
            badges=["第1轮", "0.95965", "选中"],
            quality=1.0,
        ),
        _node(
            "b",
            parent="a", gen=1, name="启发式打分", summary="改了取值方式，返回类型写错",
            badges=["第2轮", "失败"], state="failed",
        ),
        _node(
            "c",
            parent="a", gen=1, order=2, name="局部精修", summary="实现中",
            badges=["第2轮"], state="running", quality=None,
        ),
    ]
    svg, legend = render_panel_svg(_panel(nodes, best="a"), width=880, height=420)
    cards = {c["id"]: c for c in _cards(svg)}
    assert set(cards) == {"a", "b", "c"}
    _text_stays_inside(list(cards.values()))

    a = cards["a"]
    assert a["card"] == "1" and a["name"] == "参数校准" and a["summary"] == "把猜测从 50000 改成 46459"
    assert [t["text"] for t in a["texts"]] == ["★ 参数校准", "a", "把猜测从 50000 改成 46459", "第1轮 · 0.95965 · 选中"]
    assert a["title"] == "a · ★ 参数校准 · 把猜测从 50000 改成 46459 · 第1轮 · 0.95965 · 选中"
    # The best node keeps the largest ring, so "the best is the biggest" still holds on cards
    assert a["ring"] > cards["b"]["ring"] and a["ring"] > cards["c"]["ring"]

    # A node without a summary has two lines; one without badges too has only its name
    assert [t["text"] for t in cards["c"]["texts"]] == ["局部精修", "c", "实现中", "第2轮"]
    assert cards["a"]["h"] > cards["b"]["h"] or cards["a"]["h"] == cards["b"]["h"]

    assert "当前最优 ★" in legend and "失败" in legend and "进行中" in legend


def test_long_text_is_cut_on_the_card_but_not_in_the_title() -> None:
    long_name = "把二分查找的上界从十万收窄到五万并在每一步根据距离提示修正" * 2
    long_summary = "先读工单，再把猜测从 50000 改成 46459，最后调用 grove_done 交差" * 3
    svg, _ = render_panel_svg(_panel([_node("a", name=long_name, summary=long_summary)], best="a"))
    (card,) = _cards(svg)
    shown = {t["cls"]: t["text"] for t in card["texts"] if t["cls"] != "cname"}
    names = [t["text"] for t in card["texts"] if t["cls"] == "cname"]
    # Two lines for the name, the second one cut; the summary is one line, cut
    assert len(names) == 2 and names[0].startswith("★ 把二分查找的上界") and names[-1].endswith("…")
    assert shown["csum"].endswith("…")
    assert "".join(names) != f"★ {long_name}" and len(shown["csum"]) < len(long_summary)
    assert long_name in card["title"] and long_summary in card["title"]
    assert card["name"] == long_name and card["summary"] == long_summary
    _text_stays_inside([card])


def test_a_long_name_wraps_onto_a_second_line_and_the_id_moves_down_to_the_badges() -> None:
    name = "一阶线性斜率与偏置联合校准，修正负偏置"
    assert text_px_width(name, font_px=12.5) > CARD_W - 42.0 - text_px_width("c0002", font_px=10.5) - 10.0

    nodes = [_node("c0002", name=name, summary="把二次项系数从 0 调到 3", badges=["第1轮", "0.99"])]
    (card,) = _cards(render_panel_svg(_panel(nodes, best="c0002"))[0])
    names = [t["text"] for t in card["texts"] if t["cls"] == "cname"]
    # Shown in full, broken after the comma; the card grows by a line to hold it
    assert names == ["★ 一阶线性斜率与偏置联合校准，", "修正负偏置"]
    assert card["h"] == 4 * layout._CARD_LINE + layout._CARD_LINE
    step, first = layout._CARD_LINE, layout._CARD_LINE * 1.5 - 4.5
    by_class = {cls: [t for t in card["texts"] if t["cls"] == cls] for cls in ("cname", "csum", "cmeta")}
    # Name, second name line, summary, then the badges with the id at their end: one line each
    assert [t["y"] for t in by_class["cname"]] == [first, first + step]
    assert by_class["csum"][0]["y"] == first + 2 * step
    ident, badges = sorted(by_class["cmeta"], key=lambda t: t["anchor"])[:2]  # "end" sorts before "start"
    assert (ident["text"], ident["anchor"], ident["y"]) == ("c0002", "end", first + 3 * step)
    assert (badges["text"], badges["anchor"], badges["y"]) == ("第1轮 · 0.99", "start", first + 3 * step)
    badge_end = badges["x"] + text_px_width(badges["text"], font_px=10.5)
    assert badge_end <= ident["x"] - text_px_width("c0002", font_px=10.5) - 9.0
    _text_stays_inside([card])


def test_the_id_is_left_out_when_it_would_cost_a_badge_its_place() -> None:
    badges = ["0.99976", "+0.0142", "选中", "人工"]
    whole = " · ".join(badges)
    # The badges fit on the last line, but not next to the id
    assert layout._join_fitting(badges, CARD_W - 24.0, font_px=10.5) == whole
    assert layout._join_fitting(
        badges, CARD_W - 24.0 - text_px_width("c0007", font_px=10.5) - 10.0, font_px=10.5
    ) != whole

    nodes = [
        _node(
            "c0007", name="按用户的提示把猜测直接放到它说的位置", summary="把 GUESS 从 41000 改成 42420", badges=badges
        )
    ]
    (card,) = _cards(render_panel_svg(_panel(nodes))[0])
    # Badges are shown whole, "人工" included; the id gives up the line and stays in the tooltip
    assert [t["text"] for t in card["texts"] if t["cls"] == "cmeta"] == [whole]
    assert all(t["anchor"] != "end" for t in card["texts"])
    assert card["title"].startswith("c0007 · ")
    _text_stays_inside([card])


def test_two_line_names_keep_their_rows_apart() -> None:
    long_name = "把二分查找的上界收窄之后，再根据每一步的距离提示修正下一个取值"
    nodes = [
        _node(
            f"n{i}", name=long_name, summary="把 GUESS 从 50000 改成 46459", badges=["第1轮", "0.96", "落选"], order=i
        )
        for i in range(4)
    ]
    cards = _cards(render_panel_svg(_panel(nodes))[0])
    tallest = 4 * layout._CARD_LINE + layout._CARD_LINE  # two name lines, a summary, badges
    assert [c["h"] for c in cards] == [tallest] * 4 and tallest < layout._CARD_ROW
    _boxes_do_not_overlap(cards)
    _text_stays_inside(cards)
    assert all("".join(t["text"] for t in c["texts"] if t["cls"] == "cname").endswith("…") for c in cards)


def test_badges_are_shown_whole_and_only_as_many_as_fit() -> None:
    nodes = [_node("a", name="x", summary="y", badges=["n=120", "Q=0.67", "0.99378", "user"])]
    (card,) = _cards(render_panel_svg(_panel(nodes))[0])
    meta = next(t["text"] for t in card["texts"] if t["cls"] == "cmeta" and t["anchor"] == "start")
    assert meta == "n=120 · Q=0.67 · 0.99378 · 人工"

    many = [_node("a", name="x", badges=["第一个很长的徽标", "第二个也很长的徽标", "第三个", "第四个", "第五个"])]
    (card,) = _cards(render_panel_svg(_panel(many))[0])
    meta = next(t["text"] for t in card["texts"] if t["cls"] == "cmeta" and t["anchor"] == "start")
    assert meta.endswith(" · …") and meta.count(" · ") >= 1
    _text_stays_inside([card])


def test_cards_never_overlap_on_a_wide_tree_and_parents_sit_between_their_children() -> None:
    nodes: list[dict[str, Any]] = [_node("root", name="根", order=1)]
    for i in range(1, 7):
        nodes.append(_node(f"c{i}", parent="root", gen=1, order=i, name=f"子{i}"))
        nodes.extend(
            _node(f"g{i}{j}", parent=f"c{i}", gen=2, order=j, name=f"孙{i}{j}") for j in (1, 2)
        )
    svg, _ = render_panel_svg(_panel(nodes, best="root"))
    cards = _cards(svg)
    assert len(cards) == 19
    _boxes_do_not_overlap(cards)
    _text_stays_inside(cards)
    by_id = {c["id"]: c for c in cards}
    # Columns follow the generation
    assert by_id["root"]["x"] < by_id["c1"]["x"] < by_id["g11"]["x"]
    # A parent is level with the middle of its children
    for i in range(1, 7):
        parent_center = by_id[f"c{i}"]["y"] + by_id[f"c{i}"]["h"] / 2
        children = sorted(by_id[f"g{i}{j}"]["y"] + by_id[f"g{i}{j}"]["h"] / 2 for j in (1, 2))
        assert children[0] - 1.0 <= parent_center <= children[1] + 1.0, i


def test_lanes_are_stacked_and_the_canvas_grows_with_the_rows() -> None:
    lanes = [{"id": "l1", "label": "谱系 1"}, {"id": "l2", "label": "谱系 2"}]
    nodes = [
        _node("a1", name="一", lane="l1"),
        _node("a2", parent="a1", gen=1, lane="l1", name="二"),
        _node("b1", name="三", lane="l2"),
        _node("b2", parent="b1", gen=1, lane="l2", name="四"),
    ]
    svg, _ = render_panel_svg(_panel(nodes, best="a2", lanes=lanes))
    cards = _cards(svg)
    _boxes_do_not_overlap(cards)
    by_id = {c["id"]: c for c in cards}
    assert by_id["b1"]["y"] >= by_id["a1"]["y"] + by_id["a1"]["h"]
    assert by_id["b1"]["y"] >= by_id["a2"]["y"] + by_id["a2"]["h"]

    tall = [_node(f"n{i}", name=f"叶{i}", order=i) for i in range(12)]
    tall_svg, _ = render_panel_svg(_panel(tall))
    height = float(ET.fromstring(tall_svg).attrib["height"])
    assert height > 12 * layout._CARD_ROW


def test_too_many_nodes_keep_the_circles() -> None:
    nodes = [_node(f"n{i}", name="x", order=i) for i in range(layout.CARD_NODE_CAP + 1)]
    assert 'data-card="1"' not in render_lineage(_panel(nodes)["data"])[0]
    nodes = [_node(f"n{i}", name="x", order=i) for i in range(layout.CARD_NODE_CAP)]
    assert render_lineage(_panel(nodes)["data"])[0].count('data-card="1"') == layout.CARD_NODE_CAP


def test_the_validator_accepts_the_two_new_node_fields() -> None:
    nodes = [
        _node("a", name="参数校准", summary="落选"),
        _node("b", parent="a", gen=1, name="局部精修", summary="实现中", state="running", quality=None),
    ]
    valid, issues = PanelValidator().validate_panels([_panel(nodes, best="a")])
    assert issues == [] and len(valid) == 1
    assert valid[0]["data"]["nodes"][0]["name"] == "参数校准"


def _groups_by_node(svg: str) -> dict[str, ET.Element]:
    root = ET.fromstring(svg)
    return {
        g.attrib["data-node-id"]: g
        for g in root.iter(f"{SVG_NS}g")
        if g.attrib.get("class") == "lineage-node"
    }


def test_an_unclickable_node_has_no_ref_and_no_hand_in_both_renderers() -> None:
    """A node marked ``clickable: false`` (a tree's start) is a label, not a candidate: nothing to click
    through to, in the card layout and in the circle layout alike."""
    named = [_node("start", name="起点", clickable=False), _node("a", parent="start", gen=1, name="子")]
    card_groups = _groups_by_node(render_panel_svg(_panel(named, best="a"))[0])
    assert set(card_groups) == {"start", "a"}
    assert "data-ref" not in card_groups["start"].attrib
    assert "cursor:default" in card_groups["start"].attrib["style"]
    assert "data-ref" in card_groups["a"].attrib
    assert "cursor:pointer" in card_groups["a"].attrib["style"]
    # The start card still carries its texts, so the reader can tell what it is
    assert any(t.attrib.get("class") == "cname" for t in card_groups["start"].iter(f"{SVG_NS}text"))

    bare = [_node("start", clickable=False), _node("a", parent="start", gen=1)]
    circle_groups = _groups_by_node(render_lineage(_panel(bare)["data"])[0])
    assert set(circle_groups) == {"start", "a"}
    assert "data-ref" not in circle_groups["start"].attrib
    assert circle_groups["start"].attrib["style"] == "cursor:default"
    assert "data-ref" in circle_groups["a"].attrib
    assert circle_groups["a"].attrib["style"] == "cursor:pointer"


def test_cluster_lanes_groups_directions_under_headers_and_centers_single_root() -> None:
    lanes = [
        {"id": "boot", "label": "M000 参考基线", "role": "baseline"},
        {
            "id": "D01",
            "label": "D01 · 频域解耦",
            "header": "D01 · 频域解析维纳滤波",
            "meta": "第一性原理",
            "role": "blue",
        },
        {
            "id": "D02",
            "label": "D02 · 子空间投影 [淘汰]",
            "header": "D02 · 低秩子空间投影",
            "meta": "已淘汰局部最优",
            "role": "teal",
        },
    ]
    nodes = [
        _node(
            "M000",
            lane="boot",
            gen=0,
            parent=None,
            name="M000 · 参考神经网络",
            summary="Test=-12.30 dB",
            badges=["基线"],
        ),
        _node(
            "M001",
            lane="D01",
            gen=1,
            parent="M000",
            order=1,
            name="M001 · 频域维纳",
            summary="Test=-15.10 dB",
            badges=["D01", "开宗"],
        ),
        _node(
            "M003",
            lane="D01",
            gen=2,
            parent="M001",
            order=1,
            name="M003 · 边界镜像精修",
            summary="Test=-16.40 dB",
            badges=["D01", "深化"],
        ),
        _node(
            "M004",
            lane="D01",
            gen=1,
            parent="M000",
            order=2,
            name="M004 · 干净跳框重构",
            summary="Test=-15.80 dB",
            badges=["D01", "跳框"],
        ),
        _node(
            "M002",
            lane="D02",
            gen=1,
            parent="M000",
            order=3,
            name="M002 · SVD 截断",
            summary="Test=-13.20 dB",
            badges=["D02", "开宗"],
        ),
    ]
    panel = {
        "id": "xai-graph",
        "type": "lineage",
        "title": "XAI 单根多方向白盒演化树",
        "data": {"lanes": lanes, "nodes": nodes, "best": "M003", "cluster_lanes": True},
    }
    svg, _ = render_panel_svg(panel, width=960)
    cards = _cards(svg)
    assert len(cards) == 5
    _boxes_do_not_overlap(cards)
    _text_stays_inside(cards)

    by_id = {c["id"]: c for c in cards}
    root_cy = by_id["M000"]["y"] + by_id["M000"]["h"] / 2.0
    g1_cys = [by_id[k]["y"] + by_id[k]["h"] / 2.0 for k in ("M001", "M004", "M002")]
    assert abs(root_cy - (min(g1_cys) + max(g1_cys)) / 2.0) < 1.0

    xml_root = ET.fromstring(svg)
    clusters = [g for g in xml_root.iter(f"{SVG_NS}g") if g.attrib.get("class") == "lin-cluster"]
    assert [g.attrib.get("data-lane-id") for g in clusters] == ["D01", "D02"]
    d1_text = "".join(clusters[0].itertext())
    d2_text = "".join(clusters[1].itertext())
    assert "D01 · 频域解析维纳滤波" in d1_text and "3 节点" in d1_text
    assert "D02 · 低秩子空间投影" in d2_text and "1 节点" in d2_text
    # Inter-cluster divider separates D02 cleanly below D01's bottom card
    d1_bot = max(by_id["M003"]["y"] + by_id["M003"]["h"], by_id["M004"]["y"] + by_id["M004"]["h"])
    assert by_id["M002"]["y"] > d1_bot + 30.0

