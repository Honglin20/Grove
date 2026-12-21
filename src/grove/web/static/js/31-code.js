/* Grove dashboard: coloured code.
   What language a file is in, what highlight.js has coloured once and keeps, and the colouring of the code in
   Markdown panels before a redraw puts them on screen. The reading view and the diff both colour with this. */
/* global hljs */
(function (G) {
  "use strict";
  const { esc } = G;
  const detail = G.detail;

  // File extensions highlight.js does not know by itself, and the language each is written in
  const EXTRA_LANG = { pyi: "python", cfg: "ini", htm: "xml", vue: "xml", rmd: "markdown" };

  // The language highlight.js colours a file in, from its name. It knows its own extensions and short names
  // (``py``, ``js``, ``yml``, ``h``, ``ps1``…); these few are added, and a name that says nothing is plain text.
  function langOf(path) {
    const name = String(path).split("/").pop();
    const lower = name.toLowerCase();
    if (lower === "makefile") return "makefile";
    if (lower.startsWith("dockerfile")) return "dockerfile";
    const ext = name.includes(".") ? name.split(".").pop().toLowerCase() : "";
    return (hljs.getLanguage(ext) && ext) || EXTRA_LANG[ext] || "plaintext";
  }

  // highlight.js (``vendor/``) colours code and gives it back as HTML, escaped. A text is coloured once:
  // the page is drawn again and again for the same text, and what was coloured is kept.
  const coloured = new Map();
  function highlight(code, lang) {
    const text = String(code ?? "");
    if (!text) return "";
    const key = `${lang}\n${text}`;
    let html = coloured.get(key);
    if (html === undefined) {
      const language = window.hljs && hljs.getLanguage(lang) ? lang : "plaintext";
      try {
        html = hljs.highlight(text, { language, ignoreIllegals: true }).value;
      } catch {
        html = esc(text);
      }
      if (coloured.size >= 5000) coloured.clear();
      coloured.set(key, html);
    }
    return html;
  }

  // The code in a Markdown panel comes from the server as plain text in a ``pre``. The page colours it on the
  // markup of every redraw before the markup is drawn, with the colours of the reading view.
  const PANEL_CODE = ".gcard[data-panel-type='markdown'] .md pre > code";
  function colourPanelCode(box) {
    box.querySelectorAll(PANEL_CODE).forEach((code) => {
      const lang = (/\blanguage-([\w#+.-]+)/.exec(code.className) || [])[1] || "plaintext";
      const colouredHtml = highlight(code.textContent, lang);
      if (colouredHtml) code.innerHTML = colouredHtml;
    });
  }
  G.finishMarkup(colourPanelCode);

  // What language a file is in, and how a text is coloured: for the tests, and for any part that needs them
  detail.langOf = langOf;
  detail.highlight = highlight;
})(window.Grove);
