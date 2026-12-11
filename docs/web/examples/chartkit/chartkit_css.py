"""Design tokens of the chart kit, as CSS variables (light by default, dark through [data-theme="dark"]).

Each value was read off evotrias.github.io on 2026-12-09 (stylesheet, the light-theme mapping block, and the numbers the
chart scripts draw with). Two Grove-side adjustments: the page background keeps Grove's own, and the card radius is a
token so a denser dashboard can lower it without touching any renderer.
"""

TOKENS = """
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
  --font-sans:"Inter","Segoe UI","Microsoft YaHei",system-ui,sans-serif;
  --font-disp:"Space Grotesk","Inter","Segoe UI","Microsoft YaHei",sans-serif;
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

RULES = """
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.55 var(--font-sans);-webkit-font-smoothing:antialiased}
.mono{font-family:var(--font-mono)}
.wrap{max-width:1360px;margin:0 auto;padding:32px 40px 72px}
.page-h{display:flex;justify-content:space-between;align-items:flex-end;gap:24px;flex-wrap:wrap;margin:0 0 26px}
.page-h h1{margin:0;font:600 34px/1.1 var(--font-disp);letter-spacing:-.02em}
.page-h p{margin:6px 0 0;color:var(--dim);max-width:780px}
.ggrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:20px;align-items:start}
.gcard{position:relative;grid-column:span var(--span,1);padding:24px 28px 22px;border-radius:var(--r-card);min-width:0;
  background:linear-gradient(180deg,var(--surface),var(--surface-2)) padding-box,var(--edge) border-box;border:1px solid transparent;
  box-shadow:var(--shadow-card)}
.gh{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;flex-wrap:wrap;margin-bottom:12px}
.ov{font-family:var(--font-mono);font-size:11px;letter-spacing:.24em;text-transform:uppercase;color:var(--accent);margin-bottom:6px}
.ov::before{content:"";display:inline-block;width:26px;height:1px;background:var(--accent);vertical-align:middle;margin-right:12px}
.gh h3{margin:0;font:600 21px/1.2 var(--font-disp);letter-spacing:-.01em}
.gtools{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.gplot{position:relative;width:100%}
.gplot svg{width:100%;height:auto;display:block;overflow:visible}
.glegend{display:flex;flex-wrap:wrap;gap:8px 14px;margin-top:10px}
.glegend.top{margin:0 0 8px}
.glegend span{display:inline-flex;align-items:center;gap:7px;font-size:12.5px;color:var(--ink-3)}
.glegend .primary{color:var(--ink);font-weight:700}
.glegend i{flex:none;display:inline-block;width:16px;height:3px;border-radius:2px;background:var(--c)}
.glegend i.dash{background:repeating-linear-gradient(90deg,var(--c) 0 3px,transparent 3px 6px)}
.glegend i.square{width:10px;height:10px;border-radius:2px}
.glegend i.ring{width:9px;height:9px;border-radius:50%;background:var(--surface);border:1.6px solid var(--c)}
.glegend i.ring2{width:12px;height:12px;border-radius:50%;background:var(--surface);border:1.1px solid var(--c);box-shadow:inset 0 0 0 2px var(--surface),inset 0 0 0 3px var(--c)}
.glegend i.dot{width:9px;height:9px;border-radius:50%}
.glegend i.band{width:12px;height:12px;border-radius:3px;opacity:.16}
.glegend i.diam{width:8px;height:8px;background:none;border:1.6px solid var(--c);transform:rotate(45deg)}
.glegend i.size{width:5px;height:5px;border-radius:50%;background:none;border:1.4px solid var(--c);margin-right:9px}
.glegend i.size::after{content:"";position:absolute;width:9px;height:9px;margin:-3px 0 0 3px;border-radius:50%;border:1.4px solid var(--c)}
.gfoot{margin:14px 0 0;font-size:13.5px;color:var(--dim-2)}
/* ---- SVG: fonts and fills only; strokes are written inline from the same variables ---- */
svg text.tk{font-family:var(--font-mono);font-size:11px;fill:var(--faint)}
svg text.lab{font-family:var(--font-mono);font-size:11px;fill:var(--dim-2);paint-order:stroke;stroke:var(--surface);stroke-width:3px;stroke-linejoin:round}
svg text.ann{font-family:var(--font-mono);font-size:11.5px;fill:var(--ink-2)}
svg text.mini{font-family:var(--font-mono);font-size:10.5px;fill:var(--dim-2)}
svg text.val{font-family:var(--font-mono);font-size:14px;font-weight:700;fill:var(--ink)}
svg text.big{font-family:var(--font-disp);font-size:16px;font-weight:700;letter-spacing:-.01em;fill:var(--ink)}
svg text.delta{font-family:var(--font-disp);font-size:15px;font-weight:600}
svg text.pill{font-family:var(--font-mono);font-size:12px;font-weight:800;fill:var(--on-accent)}
svg text.note{font-family:var(--font-mono);font-size:12.5px}
svg line.gl,svg line.gv{stroke:var(--grid)}
svg line.base{stroke:var(--axis)}
svg path.ln{fill:none;stroke-linejoin:round;stroke-linecap:round}
svg path.ref,svg line.ref,svg path.brk{fill:none}
svg circle.ringdot,svg circle.ring2{fill:var(--surface)}
svg .ghost{opacity:.14}
svg .glow{filter:var(--glow)}
/* ---- controls ---- */
.seg{display:inline-flex;padding:4px;border-radius:var(--r-ctl);background:var(--track);border:1px solid var(--line)}
.seg span{padding:6px 13px;font-size:13px;font-weight:600;color:var(--dim);border-radius:9px;border:1px solid transparent}
.seg .on{background:var(--accent-16);border-color:var(--accent-45);color:var(--ink)}
.pick{display:inline-flex;gap:6px}
.pick span{min-width:44px;height:40px;display:grid;place-items:center;border-radius:10px;border:1px solid var(--line-2);font-family:var(--font-mono);font-weight:700;color:var(--dim)}
.pick .on{color:var(--on-accent);background:var(--accent);border-color:var(--accent)}
.pick .knee:not(.on){border-color:var(--accent-45);color:var(--ink)}
.readout{font-family:var(--font-mono);font-size:13px;color:var(--dim)}
.readout b{color:var(--ink);font-size:17px;font-weight:700}
/* ---- stats ---- */
.counters{display:grid;grid-template-columns:repeat(var(--n,4),minmax(0,1fr));gap:16px}
.ctr{position:relative;overflow:hidden;container-type:inline-size;padding:26px 26px 24px;border-radius:var(--r-card);
  background:linear-gradient(180deg,var(--surface),var(--surface-2)) padding-box,var(--edge) border-box;border:1px solid transparent;box-shadow:var(--shadow-card)}
.ctr::after{content:"";position:absolute;left:24px;right:24px;top:0;height:1px;background:var(--grad);opacity:.9}
.ctr-v{font-weight:600;font-size:min(40px,calc(92cqw/var(--em,4)));line-height:1.1;font-family:var(--font-disp);white-space:nowrap;letter-spacing:-.04em;background:var(--num-grad);-webkit-background-clip:text;background-clip:text;color:transparent}
.ctr-v small{font-size:.45em;color:var(--accent);-webkit-text-fill-color:var(--accent);margin-left:3px}
.ctr-l{margin-top:10px;font-size:14.5px;color:var(--dim)}
.ctr-l .dim{display:block;font-family:var(--font-mono);font-size:12px;margin-top:2px;color:var(--dim-2)}
/* ---- table ---- */
.twrap{overflow-x:auto}
table.gt{width:100%;border-collapse:separate;border-spacing:0;font-size:14px}
.gt th{font-family:var(--font-mono);font-size:11.5px;font-weight:600;letter-spacing:.06em;color:var(--dim);text-align:right;padding:10px;border-bottom:1px solid var(--line-2);white-space:nowrap}
.gt th:first-child{text-align:left}
.gt th.ours{color:var(--accent)}
.gt td{padding:9px 10px;text-align:right;font-family:var(--font-mono);font-size:13.5px;color:var(--ink-3);border-bottom:1px solid var(--line);white-space:nowrap}
.gt td:first-child{text-align:left;font-family:var(--font-sans);color:var(--ink);font-weight:500}
.gt td.ours{background:var(--accent-16)}
.gt tbody tr:not(.grp):hover td{background:var(--accent-16)}
.gt tr.grp td{font-family:var(--font-mono);font-size:11px;letter-spacing:.2em;color:var(--accent);padding-top:16px;text-align:left;background:none}
.gt .v{display:inline-block;padding:2px 8px;border-radius:7px}
.gt .v.first{color:var(--first-fg);background:var(--first-bg);font-weight:700}
.gt .v.second{color:var(--amber);box-shadow:inset 0 0 0 1px var(--accent-45);box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--amber) 60%,transparent)}
.gt td.up{color:var(--good);font-weight:700}
.gt td.down{color:var(--coral);font-weight:700}
.gt td.even{color:var(--dim);font-weight:700}
/* ---- replay ---- */
.rp-head{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:2px}
.rp-title{display:flex;align-items:center;gap:10px;font-family:var(--font-mono);font-size:12.5px;color:var(--dim)}
.rp-title::before{content:"";width:9px;height:9px;border-radius:50%;background:var(--good);box-shadow:0 0 0 4px color-mix(in srgb,var(--good) 18%,transparent)}
.rp-stats{display:flex;gap:18px;font-family:var(--font-mono);font-size:13px;color:var(--dim)}
.rp-stats b{color:var(--ink);font-weight:700}
.rp-stats b.acc{color:var(--accent)}
.rp{display:flex;align-items:center;gap:16px;flex-wrap:wrap;margin-top:6px}
.rp-btns{display:flex;gap:8px}
.rp-btns i{width:36px;height:36px;border-radius:50%;display:grid;place-items:center;border:1px solid var(--line-2);color:var(--dim);font:700 13px var(--font-mono);font-style:normal}
.rp-btns i.play{width:42px;height:42px;background:var(--accent-16);border-color:var(--accent-45);color:var(--accent)}
.rp-track{position:relative;flex:1;min-width:160px;height:22px}
.rp-track::before{content:"";position:absolute;left:0;right:0;top:10px;height:2px;border-radius:2px;background:var(--track)}
.rp-fill{position:absolute;left:0;top:10px;height:2px;border-radius:2px;background:var(--grad)}
.rp-knob{position:absolute;top:4px;width:14px;height:14px;margin-left:-7px;border-radius:50%;background:var(--accent);border:2px solid var(--surface)}
.rp-legend{display:flex;gap:14px;flex-wrap:wrap;font:11px var(--font-mono);color:var(--dim);margin-top:8px}
.rp-legend span{display:inline-flex;align-items:center;gap:6px;position:relative}
.rp-legend i{display:inline-block;width:10px;height:10px;border-radius:50%}
/* ---- detail cards ---- */
.cap{padding:15px 18px 14px;border-radius:var(--r-card);background:linear-gradient(180deg,var(--surface),var(--surface-2)) padding-box,var(--edge) border-box;border:1px solid transparent;box-shadow:var(--shadow-card)}
.cap-h{display:flex;justify-content:space-between;font-family:var(--font-mono);font-size:11px;letter-spacing:.2em;color:var(--dim)}
.cap-h span{color:var(--accent);font-family:var(--font-disp);font-size:18px;letter-spacing:0}
.cap-t{font:600 25px/1.2 var(--font-disp);margin:2px 0 6px}
.cap-row{display:flex;justify-content:space-between;gap:12px;padding:5px 0;border-top:1px dashed var(--line-2)}
.cap-row span{color:var(--dim);font-family:var(--font-mono);font-size:12px;white-space:nowrap}
.cap-row b{font-family:var(--font-mono);font-size:12.5px;font-weight:600;color:var(--ink);text-align:right}
.cap-phase{display:inline-block;margin-top:8px;padding:4px 10px;border-radius:999px;border:1px solid var(--accent-45);background:var(--accent-16);color:var(--accent);font-family:var(--font-mono);font-size:11px;letter-spacing:.08em}
.evc{position:relative;padding:12px 14px 11px 17px;border-radius:var(--r-inner);background:var(--surface-2);border:1px solid var(--line)}
.evc::before{content:"";position:absolute;left:0;top:0;bottom:0;width:3px;border-radius:3px;background:var(--k)}
.evc-k{font-family:var(--font-mono);font-size:10.5px;letter-spacing:.14em;text-transform:uppercase;color:var(--k)}
.evc-t{font-size:13.5px;font-weight:600;color:var(--ink);margin:3px 0}
.evc-b{font-size:12px;line-height:1.42;color:var(--dim)}
.side{display:flex;flex-direction:column;gap:12px;min-width:0}
.lin{display:grid;grid-template-columns:minmax(0,1fr) 300px;gap:18px;align-items:start}
.lin-main{min-width:0}

/* ---- style sheet page ---- */
.sw{display:flex;flex-wrap:wrap;gap:10px 14px;margin:8px 0 12px}
.sw span{display:inline-flex;align-items:center;gap:8px;font-size:12.5px;color:var(--dim)}
.sw i{width:44px;height:18px;border-radius:6px;display:inline-block;box-shadow:inset 0 0 0 1px rgba(0,0,0,.06)}
.sw code{font-family:var(--font-mono);font-size:12px}
.spec{display:flex;flex-wrap:wrap;gap:12px 36px;margin-top:6px}
.spec>div{min-width:240px}
.spec .ov{margin-bottom:6px}
.sp-disp{margin:0;font:600 30px/1.2 var(--font-disp)}
.sp-sans{margin:0;font-size:16px}
.sp-mono{margin:0;font:13px var(--font-mono);color:var(--dim-2)}
.sp-lines{display:flex;align-items:center;gap:12px;margin:0;height:24px}
.sp-lines i{display:inline-block;width:44px;height:3px;border-radius:2px}
.sp-lines i.o{width:12px;height:12px;border-radius:50%;border:1.6px solid;background:var(--surface)!important}
.sp-lines i.d{width:10px;height:10px;border-radius:50%}
.sp-lines i.dm{width:9px;height:9px;background:none!important;border:1.6px solid;transform:rotate(45deg)}
.sp-box{margin:0;padding:12px 14px;border-radius:16px;background:linear-gradient(180deg,var(--surface),var(--surface-2)) padding-box,var(--edge) border-box;border:1px solid transparent;box-shadow:var(--shadow-card);font-size:13.5px;color:var(--dim)}
/* ---- states and the plain types ---- */
.empty{padding:48px 0;text-align:center;font-size:14px;color:var(--dim-2)}
.json{margin:0;padding:14px 16px;border-radius:var(--r-inner);background:var(--track);font:12px/1.6 var(--font-mono);color:var(--dim);white-space:pre-wrap;max-height:360px;overflow:auto}
.md p{margin:0 0 10px;font-size:14px;color:var(--ink-2)}
.md h4{margin:6px 0 8px;font:600 15px/1.4 var(--font-disp);color:var(--ink)}
.md pre{margin:0 0 10px;padding:12px 14px;border-radius:12px;background:var(--track);font:12.5px/1.6 var(--font-mono);color:var(--ink-2);overflow:auto}
table.gt td.dim{color:var(--faint)}
.glegend .cut{margin-left:auto;color:var(--amber)}
/* ---- entry page ---- */
.ix-nav{display:flex;gap:10px;flex-wrap:wrap;margin:0 0 22px}
.ix-link{display:inline-flex;align-items:center;padding:8px 16px;border-radius:var(--r-ctl);background:var(--accent-16);border:1px solid var(--accent-45);color:var(--ink);font-weight:600;text-decoration:none}
.ix-h{margin:30px 0 12px;font:600 20px/1.3 var(--font-disp)}
.ix-fig{margin:0 0 18px}
.ix-fig img{display:block;width:100%;height:auto;border-radius:16px;border:1px solid var(--line)}
.ix-fig figcaption{margin-top:6px;font:12px var(--font-mono);color:var(--dim-2)}
"""
