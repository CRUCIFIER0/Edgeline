/* Trade journal page. Data: /api/journal (GET/POST), /api/journal/:id (PATCH/DELETE). */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const IST = 19800;
  const fmt = (v, d = 2) => (v == null || !isFinite(v) ? "—" : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }));
  const rs = (v) => (v == null ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : ""}₹${fmt(Math.abs(v))}`);
  const rr = (v) => (v == null ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(2)}R`);
  const cls = (v) => (v > 0 ? "up" : v < 0 ? "dn" : "");
  const when = (ms) => { if (!ms) return "—"; const d = new Date(ms + IST * 1000); return d.toISOString().slice(5, 10).replace("-", "/") + " " + d.toISOString().slice(11, 16); };
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  let side = "LONG", editing = null, data = null;
  let mode = new URLSearchParams(location.search).get("mode") || "all";

  async function load() {
    data = await (await fetch("/api/journal?mode=" + mode, { cache: "no-store" })).json();
    document.querySelectorAll("#modeSeg button").forEach((b) => b.classList.toggle("on", b.dataset.mode === mode));
    renderKpis(); renderOpen(); renderClosed(); renderEquity(); renderGroups();
  }

  function renderKpis() {
    const s = data.stats || {};
    const k = (l, v, c = "", sub = "") => `<div class="kpi"><label>${l}</label><b class="${c}">${v}</b>${sub ? `<small>${sub}</small>` : ""}</div>`;
    $("kpis").innerHTML = !s.n
      ? k("Closed trades", 0, "", "log your first trade") + k("Open", data.open)
      : k("Closed trades", s.n, "", `${s.wins} won · ${s.losses} lost`) + k("Win rate", s.winPct + "%") +
        k("Net P&L", rs(s.pnl), cls(s.pnl)) + k("Avg R", rr(s.avgR), cls(s.avgR), s.nR < s.n ? `${s.nR} with a stop` : "") +
        k("Profit factor", s.pf ?? "—", s.pf >= 1 ? "up" : "dn") + k("Avg win / loss", `${rs(s.avgWin)}`, "up", rs(s.avgLoss)) +
        k("Best / worst", rs(s.best), "up", rs(s.worst)) + k("Avg hold", s.avgHoldMin == null ? "—" : s.avgHoldMin + " min") + k("Open", data.open);
  }

  function setupChips(st) {
    if (!st) return '<span class="muted">—</span>';
    const c = [];
    if (st.flowSide) c.push(`<span class="chip ${st.flowSide === "BULL" ? "bull" : st.flowSide === "BEAR" ? "bear" : ""}">${st.flowSide} ${st.agree ?? "?"}/${st.of ?? "?"}</span>`);
    if (st.ob) c.push(`<span class="chip ${st.ob.status === "IN_ZONE" ? "hot" : ""}">${String(st.ob.status).replace("_", " ")} q${st.ob.quality ?? "?"}</span>`);
    else c.push('<span class="chip">no block</span>');
    return `<div class="setupchips">${c.join("")}</div>`;
  }

  function renderOpen() {
    const rows = data.trades.filter((t) => t.status === "OPEN");
    $("openCount").textContent = rows.length ? rows.length : "";
    $("openTable").innerHTML = rows.length
      ? `<tr><th>Symbol</th><th>Side</th><th>Qty</th><th>Entry</th><th>Stop</th><th>Target</th><th>LTP</th><th>P&amp;L</th><th>R</th><th>Setup at entry</th><th>Since</th><th></th></tr>` +
        rows.map((t) => `<tr>
          <td><a class="sym" href="/app/stock/${encodeURIComponent(t.symbol)}">${esc(t.symbol)}</a></td>
          <td class="${t.side === "LONG" ? "up" : "dn"}">${t.side}</td><td>${fmt(t.qty, 0)}</td><td>${fmt(t.entry_price)}</td>
          <td class="amb">${fmt(t.stop_price)}</td><td>${fmt(t.target_price)}</td>
          <td>${fmt(t.ltp)}${t.stopHit ? '<span class="chip bear flag">STOP HIT</span>' : t.targetHit ? '<span class="chip bull flag">TARGET HIT</span>' : ""}</td>
          <td class="${cls(t.pnl)}">${rs(t.pnl)}</td><td class="${cls(t.r)}">${rr(t.r)}</td>
          <td>${setupChips(t.setup)}</td><td class="muted">${when(t.entry_at)}</td>
          <td><button class="btn sm" data-close="${t.id}">Close</button> <button class="btn sm ghost" data-edit="${t.id}">Edit</button> <button class="btn sm ghost danger" data-del="${t.id}">✕</button></td></tr>`).join("")
      : '<tr><td class="empty">No open trades. Log one on the left, or use "Log trade" on a stock\'s chart page.</td></tr>';
  }

  function renderClosed() {
    const rows = data.trades.filter((t) => t.status === "CLOSED");
    $("closedCount").textContent = rows.length ? rows.length : "";
    $("closedTable").innerHTML = rows.length
      ? `<tr><th>Symbol</th><th>Side</th><th>Qty</th><th>Entry</th><th>Exit</th><th>P&amp;L</th><th>R</th><th>%</th><th>Setup at entry</th><th>Entered</th><th>Held</th><th>Notes</th><th></th></tr>` +
        rows.map((t) => `<tr>
          <td><a class="sym" href="/app/stock/${encodeURIComponent(t.symbol)}">${esc(t.symbol)}</a>${/\bpaper\b/i.test(t.tags || "") ? ' <span class="chip" style="color:#D7C4FF;border-color:rgba(179,136,255,.5)">PAPER</span>' : ""}</td>
          <td class="${t.side === "LONG" ? "up" : "dn"}">${t.side}</td><td>${fmt(t.qty, 0)}</td><td>${fmt(t.entry_price)}</td><td>${fmt(t.exit_price)}</td>
          <td class="${cls(t.pnl)}">${rs(t.pnl)}</td><td class="${cls(t.r)}">${rr(t.r)}</td><td class="${cls(t.pct)}">${t.pct == null ? "—" : t.pct + "%"}</td>
          <td>${setupChips(t.setup)}</td><td class="muted">${when(t.entry_at)}</td>
          <td class="muted">${t.exit_at && t.entry_at ? Math.round((t.exit_at - t.entry_at) / 60000) + "m" : "—"}</td>
          <td><span class="note" title="${esc(t.notes)}">${esc(t.tags ? "#" + t.tags + " " : "")}${esc(t.notes || "")}</span></td>
          <td><button class="btn sm ghost" data-edit="${t.id}">Edit</button> <button class="btn sm ghost danger" data-del="${t.id}">✕</button></td></tr>`).join("")
      : '<tr><td class="empty">No closed trades yet.</td></tr>';
  }

  function renderEquity() {
    const cv = $("equity"), eq = data.equity || [];
    const dpr = window.devicePixelRatio || 1, w = cv.clientWidth, h = cv.clientHeight;
    cv.width = w * dpr; cv.height = h * dpr;
    const ctx = cv.getContext("2d"); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, w, h);
    ctx.font = "11px JetBrains Mono, Menlo, monospace"; ctx.fillStyle = "#5E6C82";
    if (eq.length < 2) { ctx.fillText(eq.length ? "One closed trade so far." : "Close a trade to start the curve.", 8, h / 2); return; }
    const pts = [[0, 0], ...eq.map((e, i) => [i + 1, e[1]])];
    const vals = pts.map((p) => p[1]), lo = Math.min(0, ...vals), hi = Math.max(0, ...vals);
    const pl = 70, pr = 10, pt = 10, pb = 18;
    const X = (i) => pl + (i / (pts.length - 1)) * (w - pl - pr), Y = (v) => pt + ((hi - v) / (hi - lo || 1)) * (h - pt - pb);
    ctx.strokeStyle = "#121A26";
    for (let k = 0; k <= 3; k++) { const v = lo + ((hi - lo) * k) / 3; ctx.beginPath(); ctx.moveTo(pl, Y(v)); ctx.lineTo(w - pr, Y(v)); ctx.stroke(); ctx.fillText(rs(v).replace(".00", ""), 2, Y(v) + 4); }
    ctx.strokeStyle = "rgba(255,255,255,.3)"; ctx.beginPath(); ctx.moveTo(pl, Y(0)); ctx.lineTo(w - pr, Y(0)); ctx.stroke();
    const col = vals.at(-1) >= 0 ? "#19E58C" : "#FF3B5C";
    ctx.beginPath(); pts.forEach((p, i) => (i ? ctx.lineTo(X(p[0]), Y(p[1])) : ctx.moveTo(X(p[0]), Y(p[1]))));
    ctx.strokeStyle = col; ctx.lineWidth = 2; ctx.stroke();
    pts.slice(1).forEach((p) => { ctx.fillStyle = col; ctx.beginPath(); ctx.arc(X(p[0]), Y(p[1]), 2.5, 0, 7); ctx.fill(); });
    ctx.fillStyle = "#5E6C82"; ctx.fillText("trade 1", pl, h - 4); ctx.textAlign = "right"; ctx.fillText(`trade ${eq.length}`, w - pr, h - 4); ctx.textAlign = "left";
  }

  function renderGroups() {
    const g = data.groups;
    if (!g || !(data.stats || {}).n) { $("groups").innerHTML = '<p class="empty">Appears once you have closed trades.</p>'; return; }
    const table = (title, rows, note = "") => `<div class="card"><h2>${title}${note ? ` <small>${note}</small>` : ""}</h2><table class="t">
      <tr><th></th><th>Trades</th><th>Win %</th><th>Net P&amp;L</th><th>Avg R</th></tr>
      ${rows.map((r) => `<tr class="${r.n < 5 ? "thin" : ""}"><td>${esc(r.key)}</td><td>${r.n}</td><td>${r.winPct}%</td><td class="${cls(r.pnl)}">${rs(r.pnl)}</td><td class="${cls(r.avgR)}">${rr(r.avgR)}</td></tr>`).join("")}</table></div>`;
    $("groups").innerHTML =
      table("Trading with the flow?", g.flow, "flow side at entry vs your side") +
      table("Flow checks agreeing", g.agree) + table("Order block at entry", g.obStatus) + table("Block quality", g.quality) +
      table("Time of entry", g.time) + table("Side", g.side) +
      g.rules.map((x) => table(`Rule: ${x.label}`, x.rows)).join("") + table("Sector", g.sector);
  }

  /* ---------------- form ---------------- */
  function setSide(s) {
    side = s;
    document.querySelectorAll(".seg button").forEach((b) => b.classList.toggle("on", b.dataset.side === s));
  }

  let pvTimer = null;
  async function preview() {
    const sym = $("f_symbol").value.trim().toUpperCase();
    if (!sym) { $("preview").textContent = "The setup (flow, order block, rules) is saved automatically with the trade."; return; }
    const r = await fetch("/api/ob/stock/" + encodeURIComponent(sym));
    if (!r.ok) { $("preview").innerHTML = `<span class="amb">${esc(sym)} is not in the F&amp;O list right now: the trade saves without a setup snapshot.</span>`; return; }
    const d = await r.json(), ob = d.primaryOB;
    const form = $("tradeForm");
    if (!form.entry_price.value && d.ltp) form.entry_price.placeholder = fmt(d.ltp);
    $("preview").innerHTML = `Saved with the trade: <b>${d.side} ${d.agree}/${d.totalChecks}</b> flow · ` +
      (ob ? `${ob.bull ? "bull" : "bear"} block ₹${fmt(ob.bot)}–${fmt(ob.top)} <b>${String(ob.status).replace("_", " ")}</b> q${ob.quality}` : "no actionable block") +
      ` · LTP ₹${fmt(d.ltp)} (${d.chgPct > 0 ? "+" : ""}${d.chgPct}%)`;
  }

  function fillForm(t) {
    const f = $("tradeForm");
    for (const k of ["qty", "entry_price", "stop_price", "target_price", "exit_price", "charges", "tags", "notes"]) f[k].value = t[k] ?? "";
    $("f_symbol").value = t.symbol || "";
    setSide(t.side || "LONG");
  }

  async function submit(e) {
    e.preventDefault();
    const f = $("tradeForm"), body = { side };
    for (const k of ["symbol", "qty", "entry_price", "stop_price", "target_price", "exit_price", "charges", "tags", "notes"]) body[k] = f[k].value;
    $("saveBtn").disabled = true;
    const r = editing
      ? await fetch("/api/journal/" + editing, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      : await fetch("/api/journal", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    $("saveBtn").disabled = false;
    if (!r.ok || !j.ok) { $("formMsg").className = "msg err"; $("formMsg").textContent = j.error || "Could not save"; return; }
    $("formMsg").className = "msg ok"; $("formMsg").textContent = editing ? "Updated" : "Saved";
    setTimeout(() => ($("formMsg").textContent = ""), 2000);
    endEdit(); f.reset(); setSide("LONG"); preview(); load();
  }

  function startEdit(id) {
    const t = data.trades.find((x) => x.id === id); if (!t) return;
    editing = id; fillForm(t);
    $("f_symbol").disabled = true; $("formTitle").textContent = `Edit ${t.symbol} trade`;
    $("saveBtn").textContent = "Update trade"; $("cancelEdit").hidden = false;
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
  function endEdit() {
    editing = null; $("f_symbol").disabled = false; $("formTitle").textContent = "Log a trade";
    $("saveBtn").textContent = "Save trade"; $("cancelEdit").hidden = true;
  }

  document.addEventListener("click", async (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.side) setSide(b.dataset.side);
    if (b.dataset.mode) { mode = b.dataset.mode; const u = new URL(location); u.searchParams.set("mode", mode); history.replaceState(null, "", u); load(); }
    if (b.dataset.edit) startEdit(Number(b.dataset.edit));
    if (b.dataset.close) {
      const t = data.trades.find((x) => x.id === Number(b.dataset.close));
      const px = prompt(`Exit price for ${t.symbol} (${t.side}, entry ₹${fmt(t.entry_price)}):`, t.ltp ?? "");
      if (px == null || px === "") return;
      const r = await fetch("/api/journal/" + t.id, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ exit_price: px }) });
      if (!r.ok) alert((await r.json().catch(() => ({}))).error || "Could not close"); else load();
    }
    if (b.dataset.del) {
      const t = data.trades.find((x) => x.id === Number(b.dataset.del));
      if (!confirm(`Delete the ${t.symbol} ${t.side} trade from ${when(t.entry_at)}? This cannot be undone.`)) return;
      await fetch("/api/journal/" + t.id, { method: "DELETE" }); load();
    }
  });

  document.addEventListener("DOMContentLoaded", async () => {
    $("tradeForm").addEventListener("submit", submit);
    $("cancelEdit").addEventListener("click", () => { endEdit(); $("tradeForm").reset(); setSide("LONG"); });
    $("f_symbol").addEventListener("input", () => { clearTimeout(pvTimer); pvTimer = setTimeout(preview, 350); });
    // prefill from the chart page's "Log trade" link
    const q = new URLSearchParams(location.search);
    if (q.get("symbol")) {
      fillForm({ symbol: q.get("symbol"), side: q.get("side") || "LONG", entry_price: q.get("entry"), stop_price: q.get("stop"),
                 target_price: q.get("target"), qty: q.get("qty") });
      preview();
    }
    // symbol suggestions from the terminal's list
    fetch("/api/ob/live/snapshot").then((r) => r.json()).then((s) => {
      $("symList").innerHTML = (s.stocks || []).map((x) => `<option value="${x.s}">`).join("");
    }).catch(() => {});
    await load();
    setInterval(() => { if (!document.hidden && data && data.open) load(); }, 15000);   // live P&L on open trades
    window.addEventListener("resize", renderEquity);
  });
})();
