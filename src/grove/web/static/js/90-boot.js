/* Grove dashboard, part 5 of 5: start. The page reads its address, draws itself with what it has, then asks
   for the rest; on a run's page the drawings are asked for again at the width the page really turned out to have. */
(function (G) {
  "use strict";
  async function boot() {
    G.initTheme();
    await G.renderRoute();
    if (!G.ARCHIVE) {
      G.measureLayout();
      // The first drawings were asked for from an estimate of the column: ask again at its real width
      if (G.layout.used !== `${G.layout.full}x${G.layout.half}`) await G.renderRoute();
      // The poll's first read comes at its delay: the page has just read everything (a tick at once read the
      // list and the run a second time on every load)
      G.poll.start();
    }
  }
  boot();
})(window.Grove);
