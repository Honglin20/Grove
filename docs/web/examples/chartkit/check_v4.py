"""Deterministic check of chart-kit pages: no two texts overlap, no chart label sits on a marker or another label,
nothing is clipped without a tooltip. A second opinion next to the visual review.

    python -I -X utf8 check_v4.py <folder with *.html> [<page name>.html ...]
"""
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

REPO = Path(r"D:\Projects\recap")
sys.path.insert(0, str(REPO / "tools" / "e2e"))
from checks.cdp import EdgeSession  # noqa: E402

SCRIPT = r"""
(() => {
  const out = {overlap: [], svg: [], trunc: []};
  const box = (el) => el.getBoundingClientRect();
  const visible = (el) => { const cs = getComputedStyle(el); return cs.display !== "none" && cs.visibility !== "hidden" && cs.opacity !== "0"; };
  const cross = (a, b) => {
    const w = Math.min(a.right, b.right) - Math.max(a.left, b.left), h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    return w > 1.5 && h > 1.5 ? Math.round(w * h) : 0;
  };
  const hasText = (el) => [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
  const leaves = [...document.querySelectorAll(".wrap *")].filter((el) =>
    !el.closest("svg") && visible(el) && hasText(el) && box(el).width > 0 && ![...el.querySelectorAll("*")].some(hasText));
  const items = leaves.map((el) => ({el, r: box(el), t: el.textContent.trim().slice(0, 24)}));
  for (let i = 0; i < items.length; i++) for (let j = i + 1; j < items.length; j++) {
    const a = items[i], b = items[j];
    if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
    const area = cross(a.r, b.r);
    if (area) out.overlap.push([a.t, b.t, area]);
  }
  for (const svg of document.querySelectorAll(".wrap svg")) {
    const marks = [...svg.querySelectorAll("circle, rect")].filter((el) => {
      const r = box(el);
      return r.width <= 14 && r.height <= 14 && r.width > 0 && (el.tagName.toLowerCase() === "circle" || el.getAttribute("width") <= 14);
    }).map((el) => ({el, r: box(el)}));
    const labels = [...svg.querySelectorAll("text")].filter((el) => /^(tk|lab|ann|mini|val|big|delta|pill|note)/.test(el.getAttribute("class") || "") && box(el).width > 0)
      .map((el) => ({el, r: box(el), t: el.textContent.trim()}));
    for (let i = 0; i < labels.length; i++) {
      for (let j = i + 1; j < labels.length; j++) {
        const area = cross(labels[i].r, labels[j].r);
        if (area) out.svg.push([labels[i].t, labels[j].t, "label", area]);
      }
      for (const m of marks) {
        if (m.el.closest("text")) continue;
        const grown = {left: m.r.left - 1, right: m.r.right + 1, top: m.r.top - 1, bottom: m.r.bottom + 1};
        const area = cross(labels[i].r, grown);
        if (area) out.svg.push([labels[i].t, m.el.tagName.toLowerCase(), "marker", area]);
      }
    }
  }
  for (const el of document.querySelectorAll(".wrap *")) {
    if (el.closest("svg") || !visible(el)) continue;
    const cs = getComputedStyle(el);
    if (el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 1 && ["hidden", "clip"].includes(cs.overflowX))
      out.trunc.push([el.tagName.toLowerCase() + "." + (el.className || "").toString().split(" ")[0], el.textContent.trim().slice(0, 40), el.hasAttribute("title")]);
  }
  return out;
})()
"""


def main() -> int:
    folder = Path(sys.argv[1])
    names = sys.argv[2:]
    pages = [folder / n for n in names] if names else sorted(folder.glob("*.html"))
    profile = Path(__file__).resolve().parent / "_check_profile"
    bad = 0
    try:
        with EdgeSession(1600, 2400, profile) as edge:
            for path in pages:
                edge.open(path.resolve().as_uri(), "document.readyState === 'complete' && document.fonts.status === 'loaded'")
                time.sleep(0.5)
                result = edge.evaluate(SCRIPT)
                counts = {key: len(value) for key, value in result.items()}
                bad += sum(counts.values())
                print(f"== {path.name}: {counts}", flush=True)
                for key, rows in result.items():
                    for row in rows[:40]:
                        print("   ", key, json.dumps(row, ensure_ascii=False), flush=True)
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    print("total flagged:", bad)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
