/* Grove dashboard: the goal view.
   What a run is for and what it was started from, on a page of its own: the goal, the research note, the metric
   spec, the evaluator script and the configuration on the left; the document itself on the right, prose set out
   as a document and code coloured. */
(function (G) {
  "use strict";
  const { esc, route, icon, fmtBytes } = G;
  const views = G.views;
  const detail = G.detail;

  // 「← 返回」, then where this is: 目标与输入 › the document
  function goalBar(doc) {
    const name = doc
      ? `<span class="page-crumb">目标与输入</span><span class="ov-sep" aria-hidden="true">›</span><h1 class="page-title">${esc(doc.label)}</h1><span class="page-sub mono">${esc(doc.name)}</span>`
      : '<h1 class="page-title">目标与输入</h1>';
    return `${detail.backButton()}<div class="pagebar-main">${name}</div>`;
  }

  // The documents on the left: what the run is for, and each file it was started from
  function docList(shown) {
    const docs = (G.store.run && G.store.run.docs) || [];
    if (!docs.length) return '<div class="sec-empty">这次运行没有写下目标，也没有留下可读的输入文件。</div>';
    return docs
      .map((d) => {
        const on = Boolean(shown) && d.id === shown.id;
        return `<button type="button" class="read-item${on ? " on" : ""}" data-select-doc="${esc(d.id)}" aria-current="${on}"><span class="ri-name">${esc(d.label)}</span><span class="ri-note">${esc(d.name)}</span></button>`;
      })
      .join("");
  }

  // The document itself: prose set out as a document, anything else as code
  function docText(read) {
    if (read.lang === "markdown") return detail.markdownDocument(read.content);
    return `<pre class="code-full doc-code">${detail.highlight(read.content, detail.langOf(read.name))}</pre>`;
  }

  // What is read of the document on the right: its name, size and download link above it, then the text
  function docPane(doc) {
    if (!doc)
      return detail.readPad(`<div class="state state-in-card">${icon("file", 32)}<h2>没有可读的文档</h2></div>`);
    const read = detail.docOf(doc.id);
    if (!read) return detail.readPad(detail.skeleton(10, [70, 30]));
    const cut = read.truncated ? "<span>文件较长，只显示前面的一部分</span>" : "";
    const dlUrl = G.api.runDocDownloadUrl(doc.id);
    const dlName = doc.id === "goal" ? "goal.md" : read.name;
    const dl = dlUrl
      ? `<a class="btn-ctl nd-act-btn doc-head-act" href="${esc(dlUrl)}" download="${esc(dlName)}" data-doc-dl="${esc(doc.id)}" title="下载 ${esc(dlName)}">${icon("download", 13)}下载</a>`
      : "";
    const head = `<div class="doc-head"><span class="mono">${esc(read.name)}</span><span>${esc(fmtBytes(read.size))}</span>${cut}${dl}</div>`;
    return detail.readPad(`${head}${docText(read)}`);
  }

  function goalBody(r) {
    const doc = detail.docShown(r);
    return `<div class="doc-body" data-key="page:goal">
        <aside class="read-files" aria-label="目标与这次运行的输入">${docList(doc)}</aside>
        <div class="read-pane" id="read-pane">${docPane(doc)}</div>
      </div>`;
  }

  // The page, as ``20-run.js`` draws it: the list and the document fill the page, edge to edge
  views.opened.goal = {
    bar: () => goalBar(detail.docShown(route.current)),
    body: () => goalBody(route.current),
    flush: true,
  };

  // A document chosen on the left is shown on the right; the address says which, and it is the same page
  function selectDoc(el) {
    route.go(route.with({ doc: el.getAttribute("data-select-doc") }), { replace: true });
  }

  // The way into this view from the top bar of every page of the run. The link carries the address; the page
  // goes there itself, so the link's own following of it is not needed
  function openGoal(_el, _t, ev) {
    ev.preventDefault();
    const r = route.current;
    const project = r.project || (G.store.run && G.store.run.project_id) || null;
    route.go(route.build({ view: "goal", runId: r.runId }, { params: { project } }));
  }

  function openDocPill(el, _t, ev) {
    ev.preventDefault();
    const doc = el.getAttribute("data-open-doc") || null;
    const r = route.current;
    const project = r.project || (G.store.run && G.store.run.project_id) || null;
    route.go(route.build({ view: "goal", runId: r.runId }, { params: { project, doc } }), {
      replace: r.view === "goal",
    });
  }

  for (const [selector, action] of [
    ["[data-select-doc]", selectDoc],
    ["[data-open-goal]", openGoal],
    ["[data-open-doc]", openDocPill],
  ]) {
    G.onClick(selector, action);
  }
})(window.Grove);
