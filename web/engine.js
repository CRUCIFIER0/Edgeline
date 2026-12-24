/* Strategy engine page. Data: /api/engine. */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const IST = 19800;
  const fmt = (v, d = 2) => (v == null || !isFinite(v) ? "—" : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }));
  const pct = (v, d = 1) => (v == null || !isFinite(v) ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(d)}%`);
  const rs = (v) => (v == null ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : ""}₹${fmt(Math.abs(v))}`);
  const cls = (v) => (v > 0 ? "up" : v < 0 ? "dn" : "");
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const when = (ms) => { if (!ms) return "—"; const d = new Date(ms + IST * 1000).toISOString(); return d.slice(5, 10).replace("-", "/") + " " + d.slice(11, 16); };
  const symLink = (s) => (s === "NIFTY" ? "NIFTY" : `<a class="sym" href="/app/stock/${encodeURIComponent(s)}">${esc(s)}</a>`);
  const KIND = { swing: "SWING", intraday: "INTRADAY" };
  let S = null, formDirty = false;

  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) throw new Error(j.error || `request failed (${r.status})`);
    return j;
  }
  async function load() { S = await (await fetch("/api/engine", { cache: "no-store" })).json(); render(); }

  function spark(curve) {
    if (!curve || curve.length < 2) return "";
    const w = 110, h = 26, lo = Math.min(...curve), hi = Math.max(...curve), span = hi - lo || 1;
    const pts = curve.map((v, i) => `${(i / (curve.length - 1)) * w},${h - 2 - ((v - lo) / span) * (h - 4)}`).join(" ");
    const up = curve[curve.length - 1] >= curve[0];
    return `<svg class="spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true"><polyline fill="none" stroke="${up ? "var(--bullc)" : "var(--bearc)"}" stroke-width="1.5" points="${pts}"/></svg>`;
  }

  function render() {
    const st = S.settings, on = st.enabled;
    const byId = Object.fromEntries(S.strategies.map((s) => [s.id, s]));
    const pick = S.pick && byId[S.pick];
    $("power").classList.toggle("on", on);
    $("powerT").textContent = on ? "Engine ON" : "Engine OFF";
    $("powerS").textContent = !on ? "Books are paused; nothing trades." : S.marketOpen ? "Books are trading live." : `Market closed: next actions in the ${S.session === S.eodDone ? "next" : "current"} session.`;
    const b = $("banner");
    const msgs = [];
    if (S.data.busy.update || S.data.updating) msgs.push(`Updating market data… ${S.data.progress || ""}`);
    if (S.data.busy.backtest) msgs.push("Re-running backtests…");
    if (S.data.error) msgs.push(`Data update problem: ${S.data.error}`);
    b.hidden = !msgs.length; b.textContent = msgs.join(" · ");

    // KPIs
    const ret = (S.equity / S.capital - 1) * 100;
    const nret = S.nifty.start && S.nifty.now ? (S.nifty.now / S.nifty.start - 1) * 100 : null;
    const k = (l, v, c = "", sub = "") => `<div class="kpi"><label>${l}</label><b class="${c}">${v}</b>${sub ? `<small>${sub}</small>` : ""}</div>`;
    const dec = S.decisions[0];
    $("kpis").innerHTML =
      k("Engine equity", "₹" + fmt(S.equity, 0), "", `started ₹${fmt(S.capital, 0)}`) +
      k("Return", pct(ret, 2), cls(ret), "since the engine started") +
      k("NIFTY", pct(nret, 2), cls(nret), "same period") +
      k("Current pick", pick ? pick.name : "Cash", "", pick ? KIND[pick.kind] : "no proven edge") +
      k("Last review", dec ? when(dec.ts) : "—", "", dec ? dec.session : "") +
      k("Data to", S.data.daily_last || "—", "", `${S.data.symbols} symbols`);

    // pick card
    $("pick").textContent = pick ? pick.name : "Cash";
    $("pick").className = "pick" + (pick ? "" : " cash");
    $("why").textContent = dec ? dec.reason.replace(/^[^:]+:\s*/, "") : "Waiting for the first backtests.";

    // settings form
    if (!formDirty) { const f = $("rules"); f.confidence.value = st.confidence; f.window.value = st.window; f.switchMargin.value = st.switchMargin; }
    $("sens").textContent = "Stricter (higher confidence, shorter window) means more time in cash; looser means more chance of following luck.";

    // data card
    const d = S.data;
    $("dataS").innerHTML = `Daily candles to <b>${esc(d.daily_last || "—")}</b>, NIFTY 3-minute bars to <b>${esc(d.n3_last || "—")}</b>, ` +
      `stock 3-minute bars to <b>${esc(d.s3_last || "—")}</b>. ` +
      `Backtests last run ${d.scoredAt ? when(d.scoredAt) : "—"}. Data tops up after each close (about two requests per stock).`;

    // leaderboard
    const rows = S.strategies.map((s) => {
      const m = s.score || {};
      const picked = s.id === S.pick;
      const status = picked ? '<span class="chip ok">PICKED</span>'
        : !s.tradable ? '<span class="chip">EVIDENCE ONLY</span>'
        : (m.n || 0) < S.minDays ? '<span class="chip warn">TOO LITTLE DATA</span>'
        : m.eligible ? '<span class="chip bull">HAS AN EDGE</span>' : '<span class="chip">NO PROVEN EDGE</span>';
      const ev = m.n ? `${m.n} days<br><small class="muted">${esc(m.from)} → ${esc(m.to)}</small>` : `<span class="muted">${s.tradable ? "—" : "no live trades yet"}</span>`;
      return `<tr class="${picked ? "picked" : ""}">
        <td class="name wrap" title="Source: ${esc(s.source)}"><b>${esc(s.name)}</b><span class="chip">${KIND[s.kind]}</span> ${status}<br><small>${esc(s.summary)}</small></td>
        <td class="num ${cls(m.score)}"><b>${pct(m.score)}</b></td>
        <td class="num ${cls(m.alpha)}">${pct(m.alpha)}</td>
        <td class="num">${m.t == null ? "—" : m.t.toFixed(2)}</td>
        <td class="num">${m.beta == null ? "—" : m.beta.toFixed(2)}</td>
        <td class="num ${cls(m.cagr)}">${pct(m.cagr)}</td>
        <td class="num">${m.maxDD == null ? "—" : "−" + m.maxDD.toFixed(1) + "%"}</td>
        <td class="num ${cls(m.last12)}">${pct(m.last12)}</td>
        <td>${ev}</td>
        <td>${spark(m.curve)}</td></tr>`;
    }).join("");
    $("board").innerHTML = `<thead><tr><th>Strategy</th><th class="num" title="The yearly alpha we are confident of at the chosen level. Must be above zero to be picked.">Score</th><th class="num" title="Yearly return beyond what its beta explains">Alpha/yr</th><th class="num" title="Alpha divided by its standard error">t</th><th class="num" title="How much it moves with its benchmark">Beta</th><th class="num" title="Compound yearly return of its book in the window">Return/yr</th><th class="num">Max DD</th><th class="num">Last 12m</th><th>Evidence</th><th>Window</th></tr></thead><tbody>${rows}</tbody>`;

    // books
    $("books").innerHTML = S.strategies.filter((s) => s.book).map((s) => {
      const bk = s.book, chg = (bk.equity / bk.capital - 1) * 100;
      const pos = bk.positions.length ? `<div class="tw"><table class="t"><thead><tr><th>Symbol</th><th class="num">Qty</th><th class="num">Avg</th><th class="num">LTP</th><th class="num">Stop</th><th class="num">P&amp;L</th><th>Since</th></tr></thead><tbody>${
        bk.positions.map((p) => `<tr><td>${symLink(p.sym)}</td><td class="num">${fmt(p.qty, p.sym === "NIFTY" ? 3 : 0)}</td><td class="num">${fmt(p.avg)}</td><td class="num">${fmt(p.ltp)}</td><td class="num">${p.meta && p.meta.stop ? fmt(p.meta.stop) : "—"}</td><td class="num ${cls(p.pnl)}">${rs(p.pnl)}</td><td class="muted">${esc(p.since)}</td></tr>`).join("")
      }</tbody></table></div>` : '<p class="muted" style="margin:6px 0">No open positions.</p>';
      const tr = bk.trades.length ? `<div class="tw"><table class="t"><thead><tr><th>When</th><th>Symbol</th><th>Side</th><th class="num">Qty</th><th class="num">Price</th><th class="num">Cost</th><th class="num">P&amp;L</th><th>Why</th></tr></thead><tbody>${
        bk.trades.slice(0, 25).map((t) => `<tr><td class="muted">${when(t.ts)}</td><td>${symLink(t.sym)}</td><td>${esc(t.side)}</td><td class="num">${fmt(t.qty, t.sym === "NIFTY" ? 3 : 0)}</td><td class="num">${fmt(t.price)}</td><td class="num">${fmt(t.cost)}</td><td class="num ${cls(t.pnl)}">${t.pnl == null ? "—" : rs(t.pnl)}</td><td class="wrap muted">${esc(t.reason)}</td></tr>`).join("")
      }</tbody></table></div>` : '<p class="muted" style="margin:6px 0">No trades yet.</p>';
      return `<details class="book"${s.id === S.pick ? " open" : ""}><summary>${esc(s.name)} <small>₹${fmt(bk.equity, 0)} · <span class="${cls(chg)}">${pct(chg, 2)}</span> · ${bk.positions.length} open${s.error ? ` · <span class="dn">error: ${esc(s.error)}</span>` : ""}</small></summary>
        <ul class="rules">${s.rules.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>${pos}<h3 style="font:600 12px var(--f-ui);margin:10px 0 4px">Recent trades</h3>${tr}</details>`;
    }).join("");

    // engine equity
    const eq = S.equitySeries.slice().reverse().slice(0, 30);
    $("eqT").innerHTML = eq.length ? `<thead><tr><th>Session</th><th>Following</th><th class="num">Day</th><th class="num">Equity</th></tr></thead><tbody>${
      eq.map((e) => `<tr><td>${esc(e.date)}</td><td>${esc(byId[e.pick] ? byId[e.pick].name : "Cash")}</td><td class="num ${cls(e.ret)}">${pct(e.ret, 2)}</td><td class="num">₹${fmt(e.equity, 0)}</td></tr>`).join("")
    }</tbody>` : '<tr><td class="empty">The first entry is written after the next close.</td></tr>';

    $("rejT").innerHTML = `<tbody>${S.rejected.map((r) => `<tr><td class="wrap"><b>${esc(r.name)}</b><br><small class="muted">${esc(r.why)}</small></td></tr>`).join("")}</tbody>`;

    $("decT").innerHTML = S.decisions.length ? `<thead><tr><th>When</th><th>Pick</th><th>Why</th></tr></thead><tbody>${
      S.decisions.map((x) => `<tr><td class="muted">${when(x.ts)}</td><td><b>${esc(byId[x.pick] ? byId[x.pick].name : "Cash")}</b>${x.prev && x.prev !== x.pick ? `<br><small class="muted">was ${esc(byId[x.prev] ? byId[x.prev].name : "Cash")}</small>` : ""}</td><td class="wrap">${esc(x.reason)}</td></tr>`).join("")
    }</tbody>` : '<tr><td class="empty">No decisions yet.</td></tr>';
  }

  async function act(fn, okMsg) {
    try { await fn(); if (okMsg) { $("rMsg").className = "msg ok"; $("rMsg").textContent = okMsg; setTimeout(() => ($("rMsg").textContent = ""), 4000); } }
    catch (err) { alert(err.message); }
    load();
  }

  document.addEventListener("DOMContentLoaded", async () => {
    $("power").addEventListener("click", () => act(() => post("/api/engine/settings", { enabled: !S.settings.enabled })));
    $("review").addEventListener("click", () => act(() => post("/api/engine/review")));
    $("rebuild").addEventListener("click", () => act(() => post("/api/engine/rebuild")));
    $("update").addEventListener("click", () => act(() => post("/api/engine/update")));
    $("rules").addEventListener("input", () => (formDirty = true));
    $("rules").addEventListener("submit", (e) => {
      e.preventDefault();
      const f = e.target;
      act(async () => {
        await post("/api/engine/settings", { confidence: Number(f.confidence.value), window: Number(f.window.value), switchMargin: Number(f.switchMargin.value) });
        formDirty = false;
      }, "Saved. Scores updated; press Review now to apply them to the pick.");
    });
    $("resetForm").addEventListener("submit", (e) => {
      e.preventDefault();
      const cap = Number(e.target.capital.value);
      if (!confirm(`Reset the engine and every strategy book to ₹${fmt(cap, 0)}? Their positions, trades and history are deleted.`)) return;
      act(() => post("/api/engine/reset", { capital: cap }));
    });
    await load();
    setInterval(() => { if (!document.hidden) load(); }, S && S.marketOpen ? 3000 : 15000);
  });
})();
