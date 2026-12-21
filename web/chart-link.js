/* ZoneBoard addition to the Order Block Terminal: clicking (or tapping) a stock card opens its
   chart page (/app/stock/SYMBOL). ⌘/Ctrl+click still opens Upstox.
   Runs in the capture phase, so the terminal's own "copy symbol" click handler never sees it. */
(function () {
  "use strict";
  var CARD = ".ticket, .tile, .anom";
  function symOf(el) {
    var card = el && el.closest ? el.closest(CARD) : null;
    var k = card && card.dataset ? card.dataset.k : null;
    return k && !/^_/.test(k) ? k : null;
  }
  function open(sym) { location.href = "/app/stock/" + encodeURIComponent(sym); }

  // desktop: click
  document.addEventListener("click", function (e) {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var sym = symOf(e.target);
    if (!sym) return;
    e.stopPropagation(); e.preventDefault();
    open(sym);
  }, true);

  // phone: the stacked layout acts on pointerup; a tap (no scroll) on a card opens the chart
  var down = null;
  document.addEventListener("pointerdown", function (e) {
    down = symOf(e.target) && document.documentElement.classList.contains("stacked")
      ? { x: e.clientX, y: e.clientY, t: Date.now(), sym: symOf(e.target) } : null;
  }, true);
  document.addEventListener("pointerup", function (e) {
    if (!down) return;
    var d = down; down = null;
    if (Math.abs(e.clientX - d.x) > 10 || Math.abs(e.clientY - d.y) > 10 || Date.now() - d.t > 600) return;
    if (symOf(e.target) !== d.sym) return;
    e.stopPropagation();
    open(d.sym);
  }, true);

  // the cards' tooltips: say what a click does now
  document.addEventListener("mouseover", function (e) {
    var card = e.target && e.target.closest ? e.target.closest(CARD) : null;
    if (card && card.title && card.title.indexOf("Click to copy code") >= 0) {
      card.title = card.title.replace("Click to copy code", "Click to open chart");
    }
  }, true);
})();
