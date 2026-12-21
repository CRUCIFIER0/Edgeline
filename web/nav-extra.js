/* ZoneBoard addition: X-Ray, Journal and Edge links in the terminal's side rail (every page). */
(function () {
  "use strict";
  var ITEMS = [
    { href: "/app/xray", ic: "◎", lbl: "Market X-Ray", tip: "Market X-Ray" },
    { href: "/app/paper", ic: "◈", lbl: "Paper Trading", tip: "Paper Trading" },
    { href: "/app/auto", ic: "⟳", lbl: "Auto Paper", tip: "Auto paper trading (suggested trades)" },
    { href: "/app/engine", ic: "⚙", lbl: "Engine", tip: "Strategy engine: picks the strategy with a proven edge" },
    { href: "/app/journal", ic: "✎", lbl: "Journal", tip: "Trade Journal" },
    { href: "/app/edge", ic: "≋", lbl: "Edge", tip: "Edge report" },
  ];
  function add() {
    var top = document.querySelector("#obSideRail .rail-top");
    if (!top) return false;
    if (top.querySelector("[data-zb]")) return true;
    var path = location.pathname;
    ITEMS.forEach(function (it) {
      var a = document.createElement("a");
      a.href = it.href; a.className = "rail-item" + (path.indexOf(it.href) === 0 ? " active" : "");
      a.title = it.tip; a.setAttribute("data-tip", it.tip); a.setAttribute("data-zb", "1");
      if (path.indexOf(it.href) === 0) a.setAttribute("aria-current", "page");
      a.innerHTML = '<span class="rail-ic" aria-hidden="true">' + it.ic + '</span><span class="rail-lbl">' + it.lbl + "</span>";
      top.appendChild(a);
    });
    return true;
  }
  // the rail is in the terminal's HTML, or built by nav-rail.js on the other pages
  if (!add()) {
    var mo = new MutationObserver(function () { if (add()) mo.disconnect(); });
    mo.observe(document.documentElement, { childList: true, subtree: true });
    setTimeout(function () { mo.disconnect(); }, 10000);
  }
})();
