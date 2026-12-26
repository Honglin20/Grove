"""Design tokens, typography declarations, and semantic role color mapping for ``grove.plot``.

Implements the Light (default) and Dark (``[data-theme="dark"]``) CSS custom property
palette and closed 17-role semantic mapping specified in ``docs/web/chart-style.md``.

Every colour that can carry text meets WCAG AA (4.5:1) on the surface, the second surface and the track of
its theme, so a label is never too faint to read in either theme (发起人 2026-12-19: no small print).
"""

from __future__ import annotations

import base64
from functools import lru_cache
from pathlib import Path
from typing import Final

STATIC_DIR: Final[Path] = Path(__file__).resolve().parents[1] / "web" / "static"
STATIC_FONTS_DIR: Final[Path] = STATIC_DIR / "fonts"

FONT_SPECS: Final[tuple[tuple[str, str, str], ...]] = (
    ("Inter", "Inter.woff2", "300 800"),
    ("JetBrains Mono", "JetBrainsMono.woff2", "400 700"),
    ("Space Grotesk", "SpaceGrotesk.woff2", "300 700"),
)

# Closed 17-role mapping from grove.spec.COLOR_ROLES -> CSS custom property name
ROLE_TO_CSS_VAR: Final[dict[str, str]] = {
    "primary": "accent",
    "neutral": "s1",
    "violet": "s2",
    "blue": "s3",
    "amber": "s4",
    "coral": "s5",
    "good": "good",
    "bad": "bad",
    "indigo": "indigo",
    "lilac": "lilac",
    "teal": "teal",
    "dim": "dim-2",
    "faint": "faint",
    "ink": "ink",
    "ink2": "ink-2",
    "ink3": "ink-3",
    # The baseline of a run: the base layer alone names it, for the reference mark it draws on every chart
    "baseline": "baseline",
}

_INTERNAL_RAW_VARS: Final[frozenset[str]] = frozenset(
    {
        "surface",
        "surface-2",
        "track",
        "line",
        "line-2",
        "on-accent",
        "bg",
        "dim-2",
        "dim",
        "accent",
        "accent-ink",
        "ink-2",
        "ink-3",
        "grid",
        "axis",
        # ``running`` is not one of the 16 roles a method may name: only the base layer uses it, for what is
        # under way right now (发起人 2026-12-19: running is blue and means nothing else).
        "running",
        "on-running",
    }
)


def role_color(role: str | None) -> str:
    """Resolve one of the 17 closed ``COLOR_ROLES`` to its CSS variable.

    Unknown, empty, or raw color strings gracefully fall back to neutral grey
    (``var(--dim-2)``) so unmapped series are never invisible and raw colors
    cannot bypass theme tokens.
    """
    if not isinstance(role, str) or not role:
        return "var(--dim-2)"
    mapped = ROLE_TO_CSS_VAR.get(role)
    if mapped is None:
        return "var(--dim-2)"
    return f"var(--{mapped})"


def token_color(role_or_token: str | None, *, default: str = "dim-2") -> str:
    """Internal renderer helper resolving either a closed role or a base surface variable."""
    if not isinstance(role_or_token, str) or not role_or_token:
        return f"var(--{default})"
    mapped = ROLE_TO_CSS_VAR.get(role_or_token)
    if mapped is not None:
        return f"var(--{mapped})"
    if role_or_token in _INTERNAL_RAW_VARS:
        return f"var(--{role_or_token})"
    return "var(--dim-2)"


TOKENS_CSS: Final[str] = """
:root{color-scheme:light;
  --bg:#f7f8f8;--surface:#ffffff;--surface-2:#f0f2f2;--track:#e9ecec;
  --ink:#15191b;--ink-2:#2b3236;--ink-3:#41494d;--dim:#4f5a5f;--dim-2:#5a656a;--faint:#5f6b72;
  --line:#e2e6e6;--line-2:#cbd2d3;--grid:#ecefef;--axis:#d3d9d9;
  --accent:#0898b0;--accent-ink:#0b7489;--accent-16:rgba(8,152,176,.10);--accent-45:rgba(8,152,176,.45);
    --on-accent:#032229;
  --running:#0b62c4;--running-16:rgba(11,98,196,.10);--on-running:#ffffff;
  --attention:#8a5a00;--attention-16:rgba(138,90,0,.10);
  --first-fg:#0b5c46;--first-bg:#d9efe4;
  --baseline:#15191b;
  --teal:#0d755f;--good:#176f30;--amber:#8a5a00;--coral:#a8431f;--bad:#c2202c;--indigo:#434bd0;--violet:#6549bd;
    --lilac:#6f4bc9;
  --s1:#57697a;--s2:#6549bd;--s3:#1a68ad;--s4:#8a5a00;--s5:#a8431f;
  --bar-a:#55add5;--bar-b:#62c4af;--bar-c:#efc451;
  --grad:linear-gradient(90deg,#55add5,#62c4af 55%,#efc451);
  --num-grad:linear-gradient(115deg,#0b5c70,#0b7489 55%,#0d755f);
  --edge:var(--line);
  --font-sans:"Inter","Segoe UI","PingFang SC","Microsoft YaHei",system-ui,sans-serif;
  --font-disp:"Space Grotesk","Inter","Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  --font-mono:"JetBrains Mono","Cascadia Mono",Consolas,"Microsoft YaHei",monospace;
  --fs-12:12px;--fs-13:13px;--fs-14:14px;--fs-16:16px;--fs-20:20px;--fs-24:24px;--fs-32:32px;
  --r-card:12px;--r-ctl:8px;--r-inner:10px;
  --shadow-card:0 1px 2px rgba(20,25,27,.06);
  --shadow-pop:0 8px 24px rgba(20,25,27,.14),0 0 0 1px rgba(20,25,27,.06);
  --scan:.14;
  --glow:none;
  --ease:cubic-bezier(.22,1,.36,1);
}
[data-theme="dark"]{color-scheme:dark;
  --bg:#0e1112;--surface:#161a1b;--surface-2:#1d2324;--track:#252b2d;
  --ink:#eceff0;--ink-2:#d6dbdc;--ink-3:#bcc4c6;--dim:#a3adb0;--dim-2:#99a4a7;--faint:#909c9f;
  --line:#2a3133;--line-2:#3d4749;--grid:#232a2c;--axis:#3d4749;
  --accent:#4fd1e8;--accent-ink:#67d6ea;--accent-16:rgba(79,209,232,.14);--accent-45:rgba(79,209,232,.45);
    --on-accent:#04141a;
  --running:#74afff;--running-16:rgba(116,175,255,.16);--on-running:#04121f;
  --attention:#f0b354;--attention-16:rgba(240,179,84,.16);
  --first-fg:#a9efcf;--first-bg:#123b2b;
  --baseline:#eceff0;
  --teal:#5fd7b5;--good:#4ade80;--amber:#f0b354;--coral:#ff9c73;--bad:#ff7b85;--indigo:#9aa8ff;--violet:#b3a3ee;
    --lilac:#c0a8ff;
  --s1:#93a5b1;--s2:#b3a3ee;--s3:#79b8ff;--s4:#f0b354;--s5:#ff9c73;
  --bar-a:#4fd1e8;--bar-b:#22a889;--bar-c:#e0a24a;
  --grad:linear-gradient(90deg,#4fd1e8,#22a889 55%,#e0a24a);
  --num-grad:linear-gradient(180deg,#ffffff,#bff4ff);
  --edge:var(--line);
  --shadow-card:none;
  --shadow-pop:0 8px 24px rgba(0,0,0,.5),0 0 0 1px rgba(255,255,255,.08);
  --scan:.07;
  --glow:drop-shadow(0 0 5px var(--accent));
}
"""

CHART_RULES_CSS: Final[str] = """
.mono{font-family:var(--font-mono);font-variant-numeric:tabular-nums}
.ggrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;align-items:start}
.gcard{position:relative;grid-column:span var(--span,1);padding:20px 24px 18px;border-radius:var(--r-card);min-width:0;
  background:var(--surface);border:1px solid var(--edge);box-shadow:var(--shadow-card)}
.gh{display:flex;justify-content:space-between;align-items:flex-start;gap:14px;flex-wrap:wrap;margin-bottom:12px}
.gh:empty{display:none}
.gh h3{margin:0;font:600 18px/1.25 var(--font-disp);letter-spacing:-.01em;color:var(--ink)}
.gtools{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.gplot{position:relative;max-width:100%;overflow-x:auto;overflow-y:hidden;scrollbar-width:thin}
.gplot svg{display:block;overflow:visible}
.glegend{display:flex;flex-wrap:wrap;gap:6px 14px;margin-top:12px;font-size:var(--fs-13);line-height:1.4;
  color:var(--ink-3)}
.glegend .lg{display:inline-flex;align-items:center;gap:8px;min-height:24px;padding:2px 4px;margin:-2px -4px;
  color:inherit;font:inherit;background:none;border:0;user-select:none}
.glegend button.lg{cursor:pointer;border-radius:6px}
.glegend button.lg:hover{color:var(--ink);background:var(--surface-2)}
.glegend button.lg:focus-visible{outline:2px solid var(--accent-ink);outline-offset:1px}
.glegend .lg.is-off{opacity:.45;text-decoration:line-through}
.glegend .lg.primary{color:var(--ink);font-weight:700}
.glegend i{flex:none;display:inline-block;width:16px;height:3px;border-radius:2px;background:var(--c);position:relative}
.glegend i.dash{background:repeating-linear-gradient(90deg,var(--c) 0 3px,transparent 3px 6px)}
.glegend i.square{width:10px;height:10px;border-radius:2px}
.glegend i.ring{width:10px;height:10px;border-radius:50%;background:var(--surface);border:1.6px solid var(--c)}
.glegend i.ring2{width:12px;height:12px;border-radius:50%;background:var(--surface);border:1.1px solid var(--c);
  box-shadow:inset 0 0 0 2px var(--surface),inset 0 0 0 3px var(--c)}
.glegend i.dot{width:10px;height:10px;border-radius:50%}
.glegend i.band{width:12px;height:12px;border-radius:3px;opacity:.22}
.glegend i.diam{width:8px;height:8px;background:none;border:1.6px solid var(--c);transform:rotate(45deg)}
.glegend i.size{width:5px;height:5px;border-radius:50%;background:none;border:1.4px solid var(--c);margin-right:9px}
.glegend i.size::after{content:"";position:absolute;width:9px;height:9px;margin:-3px 0 0 3px;border-radius:50%;
  border:1.4px solid var(--c)}
.glegend i.sampled{width:14px;height:3px;
  background:repeating-linear-gradient(90deg,var(--ink-3) 0 3px,transparent 3px 6px)}
.glegend i.cross{width:auto;height:auto;background:none;font:700 14px/1 var(--font-mono);color:var(--c)}
.glegend .cut{margin-left:auto;color:var(--attention)}
svg text.tk{font-family:var(--font-mono);font-size:11px;fill:var(--faint);font-variant-numeric:tabular-nums}
svg text.lab{font-family:var(--font-mono);font-size:11px;fill:var(--dim);paint-order:stroke;stroke:var(--surface);
  stroke-width:3px;stroke-linejoin:round}
svg text.ann{font-family:var(--font-mono);font-size:11px;fill:var(--ink-2);paint-order:stroke;stroke:var(--surface);
  stroke-width:3px;stroke-linejoin:round}
svg text.mini{font-family:var(--font-mono);font-size:11px;fill:var(--dim);paint-order:stroke;stroke:var(--surface);
  stroke-width:2.5px;stroke-linejoin:round}
svg text.hm-val{font-family:var(--font-mono);font-size:11px;font-weight:600;stroke:none;
  font-variant-numeric:tabular-nums}
svg text.val{font-family:var(--font-mono);font-size:13px;font-weight:700;fill:var(--ink);
  font-variant-numeric:tabular-nums}
svg text.big{font-family:var(--font-disp);font-size:16px;font-weight:700;letter-spacing:-.01em;fill:var(--ink);
  font-variant-numeric:tabular-nums}
svg text.delta{font-family:var(--font-disp);font-size:12px;font-weight:700}
svg text.pill{font-family:var(--font-mono);font-size:11px;font-weight:700;fill:var(--ink)}
svg text.note{font-family:var(--font-mono);font-size:11px;fill:var(--dim)}
svg text.stitle{font-family:var(--font-sans);font-size:12.5px;font-weight:600;fill:var(--ink)}
svg text.smeta{font-family:var(--font-sans);font-size:11px;fill:var(--dim)}
svg text.cname{font-family:var(--font-sans);font-size:12.5px}
svg text.csum{font-family:var(--font-sans);font-size:11.5px}
svg text.cmeta{font-family:var(--font-mono);font-size:11px;font-variant-numeric:tabular-nums}
svg rect.card{fill:var(--surface);stroke:var(--node-stroke,var(--line-2));stroke-width:var(--node-sw,1.2)}
svg line.gl,svg line.gv{stroke:var(--grid)}
svg line.base{stroke:var(--axis)}
svg path.ln{fill:none;stroke-linejoin:round;stroke-linecap:round}
svg path.ref,svg line.ref,svg path.brk{fill:none}
svg circle.ringdot,svg circle.ring2{fill:var(--surface)}
svg .glow{filter:var(--glow)}
svg .layer-off{opacity:.08;pointer-events:none}
svg .hit{fill:transparent;pointer-events:all}
svg g.lineage-node,svg g.step-node,svg g.task-band-node{outline:none}
svg g.lineage-node:hover rect.card{stroke-width:calc(var(--node-sw) + .9)}
svg g.step-node:hover>rect{filter:drop-shadow(0 0 2px var(--accent-ink))}
svg g.task-band-node:hover>rect{stroke:var(--accent-ink)}
svg g.lineage-node:focus-visible rect.card,svg g.step-node:focus-visible>rect,svg g.task-band-node:focus-visible>rect{
  filter:drop-shadow(0 0 2px var(--accent-ink))}
.seg{display:inline-flex;padding:3px;border-radius:var(--r-ctl);background:var(--track);border:1px solid var(--line)}
.seg span,.seg button{padding:5px 12px;font:600 var(--fs-13)/1.2 var(--font-sans);color:var(--dim);border-radius:6px;
  border:1px solid transparent;background:transparent;cursor:pointer}
.seg .on{background:var(--surface);border-color:var(--line-2);color:var(--ink);box-shadow:var(--shadow-card)}
.pick{display:inline-flex;gap:6px}
.pick span{min-width:38px;height:34px;display:grid;place-items:center;border-radius:8px;border:1px solid var(--line-2);
  font:700 var(--fs-13) var(--font-mono);color:var(--dim)}
.pick .on{color:var(--surface);background:var(--ink);border-color:var(--ink)}
.pick .knee:not(.on){border-color:var(--accent-ink);color:var(--ink)}
.readout{font-family:var(--font-mono);font-size:var(--fs-13);color:var(--dim)}
.readout b{color:var(--ink);font-size:var(--fs-16);font-weight:700}
.counters{display:grid;grid-template-columns:repeat(var(--n,4),minmax(0,1fr));gap:16px}
.ctr{position:relative;container-type:inline-size;padding:18px 20px 16px;border-radius:var(--r-card);min-width:0;
  background:var(--surface);border:1px solid var(--edge)}
.ctr-v{font-weight:600;font-size:min(var(--fs-32),calc(88cqw/var(--em,4)));line-height:1.15;
  font-family:var(--font-disp);white-space:nowrap;letter-spacing:-.02em;background:var(--num-grad);
  -webkit-background-clip:text;background-clip:text;color:transparent;font-variant-numeric:tabular-nums}
.ctr-v small{font-size:.5em;color:var(--dim);margin-left:3px;font-weight:600}
.ctr-l{margin-top:8px;font-size:var(--fs-13);line-height:1.4;color:var(--dim);overflow-wrap:anywhere}
.ctr-c{display:block;margin-top:2px;font-size:var(--fs-13);color:var(--ink-3)}
.twrap{overflow-x:auto}
table.gt{width:100%;border-collapse:separate;border-spacing:0;font-size:var(--fs-13)}
.gt th{font-family:var(--font-sans);font-size:var(--fs-12);font-weight:600;color:var(--dim);text-align:left;
  padding:9px 12px;border-bottom:1px solid var(--line-2);white-space:nowrap}
.gt th.r{text-align:right}
.gt th.ours{color:var(--accent-ink)}
.gt td{padding:9px 12px;text-align:left;font-family:var(--font-sans);font-size:var(--fs-13);color:var(--ink-3);
  border-bottom:1px solid var(--line);white-space:nowrap}
.gt td.r{text-align:right;font-family:var(--font-mono);font-variant-numeric:tabular-nums}
.gt td:first-child{text-align:left;font-family:var(--font-sans);color:var(--ink);font-weight:500}
.gt td.ours{background:var(--accent-16)}
.gt tbody tr:not(.grp):hover td{background:var(--surface-2)}
.gt tr.grp td{font-family:var(--font-sans);font-size:var(--fs-13);font-weight:600;color:var(--ink-2);padding-top:16px;
  text-align:left;background:none}
.gt .v{display:inline-block;padding:2px 8px;border-radius:6px}
.gt .v.first{color:var(--first-fg);background:var(--first-bg);font-weight:700}
.gt .v.second{color:var(--attention);box-shadow:inset 0 0 0 1px var(--attention);font-weight:600}
.gt td.up{color:var(--good);font-weight:700}
.gt td.down{color:var(--coral);font-weight:700}
.gt td.even{color:var(--dim);font-weight:700}
.gt td.dim{color:var(--faint)}
.tbl-more{margin-top:10px;padding:6px 14px;border-radius:var(--r-ctl);border:1px solid var(--line-2);
  background:var(--surface);color:var(--ink-2);font:600 var(--fs-13) var(--font-sans);cursor:pointer}
.tbl-more:hover{background:var(--surface-2)}
.gtools .tbl-more{margin-top:0}
.gimg-wrap{max-width:100%;overflow:hidden}
.gimg-fig{margin:0;display:flex;flex-direction:column;gap:6px;min-width:0}
.gimg-fig img{display:block;width:100%;max-width:100%;height:auto;border-radius:8px;border:1px solid var(--line);
  cursor:zoom-in}
.gimg-fig figcaption{font-size:var(--fs-12);color:var(--dim);line-height:1.4;overflow-wrap:anywhere}
.gimg-gallery{display:grid;grid-template-columns:repeat(var(--cols,2),minmax(0,1fr));gap:12px;max-width:100%}
.empty{padding:40px 12px;text-align:center;font-size:var(--fs-14);color:var(--dim)}
.json{margin:0;padding:12px 14px;border-radius:var(--r-inner);background:var(--track);
  font:var(--fs-12)/1.55 var(--font-mono);color:var(--ink-3);white-space:pre-wrap;max-height:340px;overflow:auto}
.md{font-size:var(--fs-14);line-height:1.65;color:var(--ink-2);overflow-wrap:anywhere}
.md p{margin:0 0 10px}
.md p:last-child,.md ul:last-child,.md ol:last-child,.md pre:last-child{margin-bottom:0}
.md h4{margin:10px 0 6px;font:600 15px/1.35 var(--font-sans);color:var(--ink)}
.md ul,.md ol{margin:0 0 10px;padding-left:22px}
.md li{margin:3px 0}
.md code{padding:1px 5px;border-radius:5px;background:var(--track);font:12.5px var(--font-mono);color:var(--ink)}
.md pre{margin:0 0 10px;padding:10px 12px;border-radius:10px;background:var(--track);font:12.5px/1.55 var(--font-mono);
  color:var(--ink-2);overflow:auto}
.md pre code{padding:0;background:none}
.md a{color:var(--accent-ink);text-decoration:none}
.md a:hover{text-decoration:underline}
@media (prefers-reduced-motion:reduce){
  *,*::before,*::after{animation-duration:.001ms!important;transition-duration:.001ms!important}
}
"""


@lru_cache(maxsize=2)
def _inline_font_faces() -> str:
    faces: list[str] = []
    for family, filename, weight_range in FONT_SPECS:
        font_path = STATIC_FONTS_DIR / filename
        if font_path.is_file():
            encoded = base64.b64encode(font_path.read_bytes()).decode("ascii")
            faces.append(
                f'@font-face{{font-family:"{family}";font-style:normal;font-weight:{weight_range};'
                f'font-display:swap;src:url("data:font/woff2;base64,{encoded}") format("woff2")}}'
            )
    return "\n".join(faces)


def font_face_css(*, inline_base64: bool = False, font_url_prefix: str = "/static/fonts") -> str:
    """Return ``@font-face`` rules for the 3 bundled SIL OFL variable fonts."""
    if inline_base64:
        return _inline_font_faces()
    prefix = font_url_prefix.rstrip("/")
    faces = [
        f'@font-face{{font-family:"{family}";font-style:normal;font-weight:{weight_range};'
        f'font-display:swap;src:url("{prefix}/{filename}") format("woff2")}}'
        for family, filename, weight_range in FONT_SPECS
    ]
    return "\n".join(faces)


def chart_css(*, inline_fonts: bool = False, font_url_prefix: str = "/static/fonts") -> str:
    """Return complete standalone stylesheet (fonts + Light/Dark tokens + ChartKit rules)."""
    fonts = font_face_css(inline_base64=inline_fonts, font_url_prefix=font_url_prefix)
    return f"{fonts}\n{TOKENS_CSS}\n{CHART_RULES_CSS}"


__all__ = [
    "CHART_RULES_CSS",
    "FONT_SPECS",
    "ROLE_TO_CSS_VAR",
    "STATIC_DIR",
    "STATIC_FONTS_DIR",
    "TOKENS_CSS",
    "chart_css",
    "font_face_css",
    "role_color",
    "token_color",
]
