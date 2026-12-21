/* Paper trading page. Data: /api/paper; orders: /api/paper/orders[...]. */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const IST = 19800;
  const fmt = (v, d = 2) => (v == null || !isFinite(v) ? "—" : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }));
  const rs = (v) => (v == null ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : ""}₹${fmt(Math.abs(v))}`);
  const rr = (v) => (v == null ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(2)}R`);
  const cls = (v) => (v > 0 ? "up" : v < 0 ? "dn" : "");
  const when = (ms) => { if (!ms) return "—"; const d = new Date(ms + IST * 1000).toISOString(); return d.slice(5, 10).replace("-", "/") + " " + d.slice(11, 16); };
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const symLink = (s) => `<a class="sym" href="/app/stock/${encodeURIComponent(s)}">${esc(s)}</a>`;
  let S = null, side = "LONG", type = "LIMIT", ltp = null;

  async function post(url, body, method = "POST") {
    const r = await fetch(url, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) throw new Error(j.error || `request failed (${r.status})`);
    return j;
  }

  async function load() {
    S = await (await fetch("/api/paper", { cache: "no-store" })).json();
    render();
  }

  function render() {
    const a = S.account;
    $("lev").textContent = a.leverage;
    const b = $("banner");
    b.hidden = a.marketOpen;
    b.textContent = a.marketOpen ? "" : `NSE is closed. Orders placed now are for the ${a.session} session: they fill from 09:15 that day.`;
    const k = (l, v, c = "", sub = "") => `<div class="kpi"><label>${l}</label><b class="${c}">${v}</b>${sub ? `<small>${sub}</small>` : ""}</div>`;
    $("kpis").innerHTML =
      k("Equity", "₹" + fmt(a.equity, 0), "", `started ₹${fmt(a.capital, 0)}`) +
      k("Total P&L", rs(a.equity - a.capital), cls(a.equity - a.capital), `${(((a.equity - a.capital) / a.capital) * 100).toFixed(2)}%`) +
      k("Today", rs(a.today), cls(a.today)) + k("Unrealized", rs(a.unrealized), cls(a.unrealized)) +
      k("Free margin", "₹" + fmt(a.free, 0), "", `buying power ₹${fmt(a.free * a.leverage, 0)}`) + k("Margin used", "₹" + fmt(a.usedMargin, 0));

    const open = S.orders.filter((o) => o.status === "OPEN"), pend = S.orders.filter((o) => o.status === "PENDING");
    const hist = S.orders.filter((o) => !["OPEN", "PENDING"].includes(o.status));
    $("nOpen").textContent = open.length || ""; $("nPend").textContent = pend.length || "";
    const sideCell = (o) => `<td class="${o.side === "LONG" ? "up" : "dn"}">${o.side}</td>`;
    const lvl = (o, k) => `<input class="mini" data-oid="${o.id}" data-k="${k}" type="number" step="any" value="${o[k] ?? ""}" placeholder="—">`;

    $("openT").innerHTML = open.length
      ? `<tr><th>Symbol</th><th>Side</th><th>Qty</th><th>Filled</th><th>LTP</th><th>Stop</th><th>Target</th><th>P&amp;L (net)</th><th>R</th><th>Since</th><th></th></tr>` +
        open.map((o) => `<tr>${"<td>" + symLink(o.symbol) + "</td>"}${sideCell(o)}<td>${o.qty}</td><td>${fmt(o.fill_price)}</td><td>${fmt(o.ltp)}</td>
          <td>${lvl(o, "stop_price")}</td><td>${lvl(o, "target_price")}</td>
          <td class="${cls(o.pnl)}">${rs(o.pnl)}</td><td class="${cls(o.r)}">${rr(o.r)}</td><td class="muted">${when(o.filled_at)}</td>
          <td><button class="btn sm" data-close="${o.id}">Close at market</button></td></tr>`).join("")
      : '<tr><td class="empty">No open positions.</td></tr>';

    $("pendT").innerHTML = pend.length
      ? `<tr><th>Symbol</th><th>Side</th><th>Qty</th><th>Type</th><th>Limit</th><th>LTP</th><th>Stop</th><th>Target</th><th>Session</th><th>Placed</th><th></th></tr>` +
        pend.map((o) => `<tr><td>${symLink(o.symbol)}</td>${sideCell(o)}<td>${o.qty}</td><td>${o.type}</td>
          <td>${o.type === "LIMIT" ? lvl(o, "limit_price") : "market"}</td><td>${fmt(o.ltp)}</td>
          <td>${lvl(o, "stop_price")}</td><td>${lvl(o, "target_price")}</td><td class="muted">${o.session}</td><td class="muted">${when(o.created_at)}</td>
          <td><button class="btn sm ghost danger" data-cancel="${o.id}">Cancel</button></td></tr>`).join("")
      : '<tr><td class="empty">No pending orders.</td></tr>';

    const RC = { TARGET: "up", STOP: "dn", MANUAL: "", "SQUARE-OFF 15:20": "amb" };
    $("histT").innerHTML = hist.length
      ? `<tr><th>Symbol</th><th>Side</th><th>Qty</th><th>Entry</th><th>Exit</th><th>How</th><th>Charges</th><th>P&amp;L (net)</th><th>R</th><th>Session</th><th>Note</th></tr>` +
        hist.map((o) => `<tr class="${o.status !== "CLOSED" ? "thin" : ""}"><td>${symLink(o.symbol)}</td>${sideCell(o)}<td>${o.qty}</td>
          <td>${fmt(o.fill_price)}</td><td>${fmt(o.exit_price)}</td>
          <td><span class="reason ${RC[o.exit_reason] ?? "muted"}">${o.status === "CLOSED" ? esc(o.exit_reason) : o.status}</span></td>
          <td>${o.charges == null ? "—" : "₹" + fmt(o.charges)}</td>
          <td class="${cls(o.pnl)}">${o.status === "CLOSED" ? rs(o.pnl) : "—"}</td><td class="${cls(o.r)}">${o.status === "CLOSED" ? rr(o.r) : "—"}</td>
          <td class="muted">${o.session}</td><td class="muted">${esc(o.note || "")}</td></tr>`).join("")
      : '<tr><td class="empty">Nothing yet.</td></tr>';
  }

  /* ---------------- ticket ---------------- */
  function setSeg(attr, val) {
    document.querySelectorAll(`[data-${attr}]`).forEach((b) => b.classList.toggle("on", b.dataset[attr] === val));
  }
  function entryRef() {
    const f = $("ticket");
    return type === "LIMIT" ? Number(f.limit_price.value) || null : ltp;
  }
  function calc() {
    const f = $("ticket"), e = entryRef(), st = Number(f.stop_price.value) || null, tg = Number(f.target_price.value) || null;
    const risk = Number($("riskRs").value) || 0;
    if (risk > 0 && e && st && Math.abs(e - st) > 0) f.qty.value = Math.max(1, Math.floor(risk / Math.abs(e - st)));
    const q = Number(f.qty.value) || 0;
    const lines = [];
    if (e && q) lines.push(`Position <b>₹${fmt(e * q, 0)}</b> · margin <b>₹${fmt((e * q) / ((S && S.account.leverage) || 5), 0)}</b>`);
    if (e && q && st) lines.push(`Risk to stop <b class="dn">₹${fmt(Math.abs(e - st) * q, 0)}</b>`);
    if (e && q && tg) lines.push(`Reward to target <b class="up">₹${fmt(Math.abs(tg - e) * q, 0)}</b>${st ? ` · R:R <b>1:${(Math.abs(tg - e) / Math.abs(e - st)).toFixed(1)}</b>` : ""}`);
    $("calc").innerHTML = lines.join("<br>");
  }
  let lt = null;
  async function lookup() {
    const sym = $("t_symbol").value.trim().toUpperCase();
    ltp = null; $("t_ltp").textContent = "LTP —"; $("t_chart").hidden = true;
    if (!sym) return;
    const r = await fetch("/api/ob/stock/" + encodeURIComponent(sym));
    if (!r.ok) { $("t_ltp").textContent = `${sym}: not in the F&O list`; return; }
    const d = await r.json();
    ltp = d.ltp;
    $("t_ltp").innerHTML = `LTP <b>₹${fmt(d.ltp)}</b> <span class="${cls(d.chgPct)}">${d.chgPct > 0 ? "+" : ""}${d.chgPct}%</span> · flow ${d.side} ${d.agree}/${d.totalChecks}`;
    $("t_chart").href = "/app/stock/" + encodeURIComponent(sym); $("t_chart").hidden = false;
    calc();
  }

  async function place(e) {
    e.preventDefault();
    const f = $("ticket"), body = { side, type };
    for (const k of ["symbol", "qty", "limit_price", "stop_price", "target_price", "note"]) body[k] = f[k].value;
    if (type === "MARKET") body.limit_price = "";
    $("placeBtn").disabled = true;
    try {
      const j = await post("/api/paper/orders", body);
      $("tMsg").className = "msg ok"; $("tMsg").textContent = `Order #${j.id} placed`;
      f.reset(); $("riskRs").value = ""; setSide("LONG"); setType("LIMIT"); $("calc").innerHTML = ""; lookup();
    } catch (err) { $("tMsg").className = "msg err"; $("tMsg").textContent = err.message; }
    $("placeBtn").disabled = false;
    setTimeout(() => ($("tMsg").textContent = ""), 4000);
    load();
  }
  function setSide(s) { side = s; setSeg("side", s); document.querySelectorAll("#typeSeg button").forEach((b) => { b.classList.toggle("long", s === "LONG"); b.classList.toggle("short", s === "SHORT"); }); $("placeBtn").textContent = `Place paper ${s === "LONG" ? "buy" : "sell"}`; }
  function setType(t) { type = t; setSeg("type", t); $("limitWrap").style.display = t === "LIMIT" ? "" : "none"; calc(); }

  document.addEventListener("click", async (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.side) { setSide(b.dataset.side); calc(); }
    if (b.dataset.type) setType(b.dataset.type);
    try {
      if (b.dataset.cancel) { await post(`/api/paper/orders/${b.dataset.cancel}/cancel`); load(); }
      if (b.dataset.close) {
        const o = S.orders.find((x) => x.id === Number(b.dataset.close));
        if (!confirm(`Close ${o.symbol} ${o.side} ${o.qty} at the live price (₹${fmt(o.ltp)})?`)) return;
        await post(`/api/paper/orders/${o.id}/close`); load();
      }
    } catch (err) { alert(err.message); }
  });
  // edit stop / target / limit in place
  document.addEventListener("change", async (e) => {
    const i = e.target.closest("input.mini"); if (!i) return;
    try { await post(`/api/paper/orders/${i.dataset.oid}`, { [i.dataset.k]: i.value }, "PATCH"); i.style.borderColor = "#19E58C"; }
    catch (err) { alert(err.message); }
    load();
  });

  document.addEventListener("DOMContentLoaded", async () => {
    $("ticket").addEventListener("submit", place);
    $("ticket").addEventListener("input", (e) => { if (e.target.id !== "t_symbol") calc(); });
    $("t_symbol").addEventListener("input", () => { clearTimeout(lt); lt = setTimeout(lookup, 350); });
    $("resetForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const cap = Number(e.target.capital.value);
      if (!confirm(`Reset the paper account to ₹${fmt(cap, 0)}? Every paper order and position is deleted (paper trades already in the journal stay there).`)) return;
      try { await post("/api/paper/reset", { capital: cap }); load(); } catch (err) { alert(err.message); }
    });
    fetch("/api/ob/live/snapshot").then((r) => r.json()).then((s) => { $("symList").innerHTML = (s.stocks || []).map((x) => `<option value="${x.s}">`).join(""); }).catch(() => {});
    // prefill from the chart page
    const q = new URLSearchParams(location.search);
    if (q.get("symbol")) {
      const f = $("ticket");
      f.symbol.value = q.get("symbol"); setSide(q.get("side") || "LONG"); setType(q.get("type") || "LIMIT");
      for (const [k, p] of [["qty", "qty"], ["limit_price", "entry"], ["stop_price", "stop"], ["target_price", "target"]]) if (q.get(p)) f[k].value = q.get(p);
      lookup();
    } else { setSide("LONG"); setType("LIMIT"); }
    await load();
    setInterval(() => { if (!document.hidden) load(); }, S && S.account.marketOpen ? 2000 : 15000);
  });
})();
