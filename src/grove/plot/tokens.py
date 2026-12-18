"""Design tokens, typography declarations, and semantic role color mapping for ``grove.plot``.

Implements the Light (default) and Dark (``[data-theme="dark"]``) CSS custom property
palette and closed 16-role semantic mapping specified in ``docs/web/chart-style.md``.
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

# Closed 16-role mapping from grove.spec.COLOR_ROLES -> CSS custom property name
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
        "accent",
        "ink-2",
        "ink-3",
        "grid",
        "axis",
    }
)


def role_color(role: str | None) -> str:
    """Resolve one of the 16 closed ``COLOR_ROLES`` to its CSS variable.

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
  --bg:#f6f8fa;--surface:#ffffff;--surface-2:#fbfdfe;--track:#eef3f6;
  --ink:#16232a;--ink-2:#21343d;--ink-3:#33434a;--dim:#4d5d63;--dim-2:#5d6d73;--faint:#7c909b;
  --line:rgba(90,127,144,.16);--line-2:rgba(90,127,144,.28);--grid:#e9eef2;--axis:#d2e0e6;
  --accent:#0898b0;--accent-16:rgba(8,152,176,.16);--accent-45:rgba(8,152,176,.45);--on-accent:#ffffff;
  --first-fg:#15566e;--first-bg:#c4e8ed;
  --teal:#128a70;--good:#0f9e74;--amber:#c27f12;--coral:#e0662a;--bad:#d8414f;--indigo:#4a63e6;--violet:#6f5cc4;--lilac:#7b62d9;
  --s1:#8296a3;--s2:#6f5cc4;--s3:#4b96ba;--s4:#c27f12;--s5:#d68061;
  --bar-a:#55add5;--bar-b:#62c4af;--bar-c:#efc451;
  --num-grad:linear-gradient(115deg,#286f8e,#308e9b 55%,#437d93);
  --grad:linear-gradient(90deg,#55add5,#62c4af 55%,#efc451);
  --edge:linear-gradient(155deg,#dce8ee,#edf3f5 55%,#dbe9ed);
  --font-sans:"Inter","Segoe UI","PingFang SC","Microsoft YaHei",system-ui,sans-serif;
  --font-disp:"Space Grotesk","Inter","Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  --font-mono:"JetBrains Mono","Cascadia Mono",Consolas,"Microsoft YaHei",monospace;
  --r-card:24px;--r-ctl:12px;--r-inner:14px;
  --shadow-card:0 1px 2px rgba(46,78,95,.025),0 8px 28px rgba(46,78,95,.045);
  --scan:.14;
  --glow:none;
  --ease:cubic-bezier(.22,1,.36,1);
}
[data-theme="dark"]{color-scheme:dark;
  --bg:#03060a;--surface:#0b131b;--surface-2:#080f16;--track:rgba(255,255,255,.04);
  --ink:#e8f1ef;--ink-2:#e8f1ef;--ink-3:#c3d2cf;--dim:#a9bab7;--dim-2:#8ea3a0;--faint:#74888a;
  --line:rgba(120,220,235,.13);--line-2:rgba(120,220,235,.28);--grid:rgba(255,255,255,.06);--axis:rgba(255,255,255,.18);
  --accent:#4fd1e8;--accent-16:rgba(79,209,232,.16);--accent-45:rgba(79,209,232,.45);--on-accent:#041014;
  --first-fg:#041014;--first-bg:#4fd1e8;
  --teal:#22a889;--good:#2ed3a0;--amber:#e0a24a;--coral:#ff8a4c;--bad:#ff6f7d;--indigo:#6f8cff;--violet:#9b8ad0;--lilac:#b49cff;
  --s1:#7f8e99;--s2:#9b8ad0;--s3:#5fb3d9;--s4:#e0a24a;--s5:#ff7a45;
  --bar-a:#4fd1e8;--bar-b:#22a889;--bar-c:#e0a24a;
  --num-grad:linear-gradient(180deg,#ffffff,#bff4ff);
  --grad:linear-gradient(90deg,#4fd1e8,#22a889 55%,#e0a24a);
  --edge:linear-gradient(180deg,rgba(170,235,245,.24),rgba(170,235,245,.06) 38%,rgba(170,235,245,.1));
  --shadow-card:none;
  --scan:.07;
  --glow:drop-shadow(0 0 5px var(--accent));
}
"""

CHART_RULES_CSS: Final[str] = """
.mono{font-family:var(--font-mono);font-variant-numeric:tabular-nums}
.ggrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;align-items:start}
.gcard{position:relative;grid-column:span var(--span,1);padding:20px 24px 18px;border-radius:var(--r-card);min-width:0;
  background:linear-gradient(180deg,var(--surface),var(--surface-2)) padding-box,var(--edge) border-box;border:1px solid transparent;
  box-shadow:var(--shadow-card)}
.gh{display:flex;justify-content:space-between;align-items:flex-start;gap:14px;flex-wrap:wrap;margin-bottom:10px}
.gh:empty{display:none}
.ov{font-family:var(--font-mono);font-size:11px;letter-spacing:.2em;text-transform:uppercase;color:var(--accent);margin-bottom:4px}
.ov::before{content:"";display:inline-block;width:22px;height:1px;background:var(--accent);vertical-align:middle;margin-right:10px}
.gh h3{margin:0;font:600 18px/1.25 var(--font-disp);letter-spacing:-.01em;color:var(--ink)}
.gtools{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.gplot{position:relative;width:100%}
.gplot svg{width:100%;height:auto;display:block;overflow:visible}
.glegend{display:flex;flex-wrap:wrap;gap:8px 14px;margin-top:10px}
.glegend.top{margin:0 0 8px}
.glegend span{display:inline-flex;align-items:center;gap:7px;font-size:12px;color:var(--ink-3);user-select:none}
.glegend span[data-target]{cursor:pointer;transition:opacity .18s var(--ease)}
.glegend span.is-off{opacity:.35;text-decoration:line-through}
.glegend .primary{color:var(--ink);font-weight:700}
.glegend i{flex:none;display:inline-block;width:16px;height:3px;border-radius:2px;background:var(--c);position:relative}
.glegend i.dash{background:repeating-linear-gradient(90deg,var(--c) 0 3px,transparent 3px 6px)}
.glegend i.square{width:10px;height:10px;border-radius:2px}
.glegend i.ring{width:9px;height:9px;border-radius:50%;background:var(--surface);border:1.6px solid var(--c)}
.glegend i.ring2{width:12px;height:12px;border-radius:50%;background:var(--surface);border:1.1px solid var(--c);box-shadow:inset 0 0 0 2px var(--surface),inset 0 0 0 3px var(--c)}
.glegend i.dot{width:9px;height:9px;border-radius:50%}
.glegend i.band{width:12px;height:12px;border-radius:3px;opacity:.22}
.glegend i.diam{width:8px;height:8px;background:none;border:1.6px solid var(--c);transform:rotate(45deg)}
.glegend i.size{width:5px;height:5px;border-radius:50%;background:none;border:1.4px solid var(--c);margin-right:9px}
.glegend i.size::after{content:"";position:absolute;width:9px;height:9px;margin:-3px 0 0 3px;border-radius:50%;border:1.4px solid var(--c)}
.glegend .cut{margin-left:auto;color:var(--amber)}
.gfoot{margin:12px 0 0;font-size:12.5px;line-height:1.5;color:var(--dim-2)}
svg text.tk{font-family:var(--font-mono);font-size:11px;fill:var(--faint);font-variant-numeric:tabular-nums}
svg text.lab{font-family:var(--font-mono);font-size:11px;fill:var(--dim-2);paint-order:stroke;stroke:var(--surface);stroke-width:3px;stroke-linejoin:round}
svg text.ann{font-family:var(--font-mono);font-size:11px;fill:var(--ink-2);paint-order:stroke;stroke:var(--surface);stroke-width:3px;stroke-linejoin:round}
svg text.mini{font-family:var(--font-mono);font-size:11px;fill:var(--dim-2);paint-order:stroke;stroke:var(--surface);stroke-width:2.5px;stroke-linejoin:round}
svg text.val{font-family:var(--font-mono);font-size:13px;font-weight:700;fill:var(--ink);font-variant-numeric:tabular-nums}
svg text.big{font-family:var(--font-disp);font-size:16px;font-weight:700;letter-spacing:-.01em;fill:var(--ink);font-variant-numeric:tabular-nums}
svg text.delta{font-family:var(--font-disp);font-size:13px;font-weight:600}
svg text.pill{font-family:var(--font-mono);font-size:11px;font-weight:800;fill:var(--on-accent)}
svg text.note{font-family:var(--font-mono);font-size:11.5px;fill:var(--dim)}
svg text.stitle{font-family:var(--font-sans);font-size:13px;font-weight:600;fill:var(--ink)}
svg text.smeta{font-family:var(--font-mono);font-size:11px;fill:var(--dim-2)}
svg text.cname{font-family:var(--font-sans);font-size:12.5px}
svg text.csum{font-family:var(--font-sans);font-size:11.5px}
svg text.cmeta{font-family:var(--font-mono);font-size:10.5px;font-variant-numeric:tabular-nums}
svg rect.card{fill:var(--surface)}
svg line.gl,svg line.gv{stroke:var(--grid)}
svg line.base{stroke:var(--axis)}
svg path.ln{fill:none;stroke-linejoin:round;stroke-linecap:round}
svg path.ref,svg line.ref,svg path.brk{fill:none}
svg circle.ringdot,svg circle.ring2{fill:var(--surface)}
svg .glow{filter:var(--glow)}
svg .layer-off{opacity:.08;pointer-events:none}
.seg{display:inline-flex;padding:3px;border-radius:var(--r-ctl);background:var(--track);border:1px solid var(--line)}
.seg span,.seg button{padding:5px 12px;font:600 12px/1.2 var(--font-sans);color:var(--dim);border-radius:9px;border:1px solid transparent;background:transparent;cursor:pointer}
.seg .on{background:var(--accent-16);border-color:var(--accent-45);color:var(--ink)}
.pick{display:inline-flex;gap:6px}
.pick span{min-width:38px;height:34px;display:grid;place-items:center;border-radius:9px;border:1px solid var(--line-2);font:700 12px var(--font-mono);color:var(--dim)}
.pick .on{color:var(--on-accent);background:var(--accent);border-color:var(--accent)}
.pick .knee:not(.on){border-color:var(--accent-45);color:var(--ink)}
.readout{font-family:var(--font-mono);font-size:12.5px;color:var(--dim)}
.readout b{color:var(--ink);font-size:15px;font-weight:700}
.counters{display:grid;grid-template-columns:repeat(var(--n,4),minmax(0,1fr));gap:14px}
.ctr{position:relative;container-type:inline-size;padding:20px 22px 18px;border-radius:var(--r-card);min-width:0;
  background:linear-gradient(180deg,var(--surface),var(--surface-2)) padding-box,var(--edge) border-box;border:1px solid transparent;box-shadow:var(--shadow-card)}
.ctr::after{content:"";position:absolute;left:22px;right:22px;top:0;height:1px;background:var(--grad);opacity:.9}
.ctr-v{font-weight:600;font-size:min(32px,calc(88cqw/var(--em,4)));line-height:1.15;font-family:var(--font-disp);white-space:nowrap;letter-spacing:-.03em;background:var(--num-grad);-webkit-background-clip:text;background-clip:text;color:transparent;font-variant-numeric:tabular-nums}
.ctr-v small{font-size:.48em;color:var(--accent);-webkit-text-fill-color:var(--accent);margin-left:3px}
.ctr-l{margin-top:8px;font-size:13px;color:var(--dim);overflow-wrap:anywhere}
.ctr-l .dim{display:block;font-family:var(--font-mono);font-size:11.5px;margin-top:2px;color:var(--dim-2);overflow-wrap:anywhere}
.twrap{overflow-x:auto}
table.gt{width:100%;border-collapse:separate;border-spacing:0;font-size:13px}
.gt th{font-family:var(--font-mono);font-size:11px;font-weight:600;letter-spacing:.05em;color:var(--dim);text-align:left;padding:9px 10px;border-bottom:1px solid var(--line-2);white-space:nowrap}
.gt th.r{text-align:right}
.gt th.ours{color:var(--accent)}
.gt td{padding:8px 10px;text-align:left;font-family:var(--font-sans);font-size:13px;color:var(--ink-3);border-bottom:1px solid var(--line);white-space:nowrap}
.gt td.r{text-align:right;font-family:var(--font-mono);font-variant-numeric:tabular-nums}
.gt td:first-child{text-align:left;font-family:var(--font-sans);color:var(--ink);font-weight:500}
.gt td.ours{background:var(--accent-16)}
.gt tbody tr:not(.grp):hover td{background:var(--accent-16)}
.gt tr.grp td{font-family:var(--font-mono);font-size:11px;letter-spacing:.16em;color:var(--accent);padding-top:14px;text-align:left;background:none}
.gt .v{display:inline-block;padding:2px 8px;border-radius:7px}
.gt .v.first{color:var(--first-fg);background:var(--first-bg);font-weight:700}
.gt .v.second{color:var(--amber);box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--amber) 60%,transparent);font-weight:600}
.gt td.up{color:var(--good);font-weight:700}
.gt td.down{color:var(--coral);font-weight:700}
.gt td.even{color:var(--dim);font-weight:700}
.gt td.dim{color:var(--faint)}
.tbl-more{margin-top:10px;padding:5px 12px;border-radius:var(--r-ctl);border:1px solid var(--line-2);background:var(--track);color:var(--ink-2);font:600 12px var(--font-sans);cursor:pointer}
.gtools .tbl-more{margin-top:0}
.empty{padding:36px 12px;text-align:center;font-size:13px;color:var(--dim-2)}
.json{margin:0;padding:12px 14px;border-radius:var(--r-inner);background:var(--track);font:12px/1.55 var(--font-mono);color:var(--dim);white-space:pre-wrap;max-height:340px;overflow:auto}
.md{font-size:13px;line-height:1.6;color:var(--ink-2);overflow-wrap:anywhere}
.md p{margin:0 0 8px}
.md p:last-child,.md ul:last-child,.md ol:last-child,.md pre:last-child{margin-bottom:0}
.md h4{margin:6px 0 6px;font:600 14px/1.35 var(--font-disp);color:var(--ink)}
.md ul,.md ol{margin:0 0 8px;padding-left:20px}
.md li{margin:2px 0}
.md code{padding:1px 5px;border-radius:5px;background:var(--track);font:12px var(--font-mono);color:var(--ink)}
.md pre{margin:0 0 8px;padding:10px 12px;border-radius:12px;background:var(--track);font:12px/1.55 var(--font-mono);color:var(--ink-2);overflow:auto}
.md pre code{padding:0;background:none}
.md a{color:var(--accent);text-decoration:none}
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
    return f"{font_face_css(inline_base64=inline_fonts, font_url_prefix=font_url_prefix)}\n{TOKENS_CSS}\n{CHART_RULES_CSS}"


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
