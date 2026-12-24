/* Auto paper trading page. Data: /api/auto; settings: /api/auto/settings. */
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
  const KIND = { IN_ZONE: "🎯 In zone", APPROACHING_OB: "⚡ Approaching", FLOW_FLIP: "⚠️ Flow flip", ENGINE: "⚙ Engine" };
  let S = null, formDirty = false;
  const FIELDS = ["riskRs", "targetR", "maxOpen", "maxPerDay", "dailyLossRs", "noNewAfter", "pendingTimeoutMin", "minQuality",
    "beAtR", "trailAfterR", "trailR"];

  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) throw new Error(j.error || `request failed (${r.status})`);
    return j;
  }
  async function load() { S = await (await fetch("/api/auto", { cache: "no-store" })).json(); render(); }

  function stats(list) {
    const n = list.length, w = list.filter((o) => o.pnl > 0).length;
    const pnl = list.reduce((a, o) => a + (o.pnl || 0), 0);
    const rs_ = list.filter((o) => o.r != null).map((o) => o.r);
    return { n, w, win: n ? (w / n) * 100 : null, pnl, avgR: rs_.length ? rs_.reduce((a, b) => a + b, 0) / rs_.length : null };
  }

  function render() {
    const a = S.account, st = S.settings, on = st.enabled;
    $("power").classList.toggle("on", on);
    $("powerT").innerHTML = `<span class="dot ${on && S.marketOpen ? "live" : ""}"></span>${on ? "Auto trading ON" : "Auto trading OFF"}`;
    const eng = st.mode === "engine", E_ = S.engine;
    $("powerS").textContent = !on ? (eng ? "Paused: engine positions are held but not changed." : "Suggestions are logged but not traded.")
      : eng ? `Following the engine: ${E_ ? [E_.name, ...alsoNames()].join(" + ") : "—"}.` : S.marketOpen ? "Watching suggestions live." : `Market closed: starts with the ${a.session} session.`;
    const b = $("banner");
    b.hidden = S.marketOpen;
    b.textContent = S.marketOpen ? "" : eng ? `NSE is closed. The account follows the engine's pick (${E_ ? [E_.name, ...alsoNames()].join(" + ") : "—"}) again from 09:15 on ${a.session}.`
      : `NSE is closed. Suggestions start arriving after 09:15 on ${a.session}, once flow and order blocks line up.`;
    const ep = $("engPick");
    ep.hidden = !E_;
    if (E_) ep.innerHTML = `Engine's pick now: <b>${esc(E_.name)}</b>${E_.kind ? ` (${esc(E_.kind)})` : ""}. ${esc(E_.summary)} <a href="/app/engine">Why →</a>` +
      (alsoNames().length ? `<br>Also copying: <b>${alsoNames().map(esc).join(", ")}</b>.` : "");
    $("howEngine").hidden = !eng; $("howOB").hidden = eng;
    $("rules").classList.toggle("engine-mode", eng);

    const closed = S.orders.filter((o) => o.status === "CLOSED");
    const all = stats(closed);
    const k = (l, v, c = "", sub = "") => `<div class="kpi"><label>${l}</label><b class="${c}">${v}</b>${sub ? `<small>${sub}</small>` : ""}</div>`;
    $("kpis").innerHTML =
      k("Equity", "₹" + fmt(a.equity, 0), "", `started ₹${fmt(a.capital, 0)}`) +
      k("Total P&L", rs(a.equity - a.capital), cls(a.equity - a.capital), `${(((a.equity - a.capital) / a.capital) * 100).toFixed(2)}%`) +
      k("Today", rs(a.today), cls(a.today)) +
      k("Trades", all.n, "", `${all.w} won`) +
      k("Win rate", all.win == null ? "—" : all.win.toFixed(0) + "%") +
      k("Avg result", rr(all.avgR), cls(all.avgR), "per trade, after charges") +
      k("Free margin", "₹" + fmt(a.free, 0));

    if (!formDirty) fillForm(st);

    const open = S.orders.filter((o) => o.status === "OPEN"), pend = S.orders.filter((o) => o.status === "PENDING");
    $("nOpen").textContent = open.length || ""; $("nPend").textContent = pend.length || "";
    const sideCell = (o) => `<td class="${o.side === "LONG" ? "up" : "dn"}">${o.side}</td>`;
    const kindCell = (o) => `<td class="muted">${o.kind === "ENGINE" && o.note && o.note.startsWith("engine · ")
      ? "⚙ " + esc(o.note.slice(9)) : KIND[o.kind] || "—"}</td>`;
    // what an engine trade would make after charges if its stop were hit now
    const atStop = (o) => (o.engineStop - o.fill_price) * (o.side === "LONG" ? 1 : -1) * o.qty - (o.estCharges || 0);
    const stopCell = (o) => !o.product ? fmt(o.stop_price) : o.engineStop
      ? `<span title="Follows the best price and only ever tightens. If hit now: about ${rs(atStop(o))} after charges">${fmt(o.engineStop)}${
        atStop(o) > 0 ? ` <small class="up">locks ₹${fmt(atStop(o), 0)}</small>` : ""}</span>`
      : '<span class="muted" title="No stop: closed when the strategy exits">none</span>';
    $("openT").innerHTML = open.length
      ? `<tr><th>Symbol</th><th>From</th><th>Side</th><th>Qty</th><th>Filled</th><th>LTP</th><th>Stop</th><th>Target</th><th>P&amp;L (net)</th><th>R</th><th>Since</th><th></th></tr>` +
        open.map((o) => `<tr><td>${symLink(o.symbol)}</td>${kindCell(o)}${sideCell(o)}<td>${o.qty}</td><td>${fmt(o.fill_price)}</td><td>${fmt(o.ltp)}</td>
          <td>${stopCell(o)}</td><td>${fmt(o.target_price)}</td><td class="${cls(o.pnl)}">${rs(o.pnl)}</td><td class="${cls(o.r)}">${rr(o.r)}</td>
          <td class="muted">${when(o.filled_at)}</td><td><button class="btn sm" data-close="${o.id}">Close at market</button></td></tr>`).join("")
      : '<tr><td class="empty">No open positions.</td></tr>';
    $("pendT").innerHTML = pend.length
      ? `<tr><th>Symbol</th><th>From</th><th>Side</th><th>Qty</th><th>Limit</th><th>LTP</th><th>Stop</th><th>Target</th><th>Placed</th><th></th></tr>` +
        pend.map((o) => `<tr><td>${symLink(o.symbol)}</td>${kindCell(o)}${sideCell(o)}<td>${o.qty}</td><td>${fmt(o.limit_price)}</td><td>${fmt(o.ltp)}</td>
          <td>${fmt(o.stop_price)}</td><td>${fmt(o.target_price)}</td><td class="muted">${when(o.created_at)}</td>
          <td><button class="btn sm ghost danger" data-cancel="${o.id}">Cancel</button></td></tr>`).join("")
      : '<tr><td class="empty">No orders waiting to fill.</td></tr>';

    const group = (keyFn) => { const m = new Map(); for (const o of closed) { const k_ = keyFn(o); if (!m.has(k_)) m.set(k_, []); m.get(k_).push(o); } return m; };
    const statRow = (label, s) => `<tr><td>${label}</td><td>${s.n}</td><td>${s.win == null ? "—" : s.win.toFixed(0) + "%"}</td><td class="${cls(s.avgR)}">${rr(s.avgR)}</td><td class="${cls(s.pnl)}">${rs(s.pnl)}</td></tr>`;
    const head = (l) => `<tr><th>${l}</th><th>Trades</th><th>Win</th><th>Avg</th><th>P&amp;L</th></tr>`;
    const byKind = group((o) => o.kind || "—");
    $("kindT").innerHTML = closed.length ? head("Suggestion") + [...byKind].map(([k_, l]) => statRow(KIND[k_] || k_, stats(l))).join("") : '<tr><td class="empty">No closed trades yet.</td></tr>';
    const byDay = [...group((o) => o.session)].sort((x, y) => (x[0] < y[0] ? 1 : -1)).slice(0, 10);
    $("dayT").innerHTML = closed.length ? head("Session") + byDay.map(([d, l]) => statRow(d, stats(l))).join("") : '<tr><td class="empty">No closed trades yet.</td></tr>';

    $("logT").innerHTML = S.decisions.length
      ? `<tr><th>Time</th><th>Symbol</th><th>Suggestion</th><th>Side</th><th>Robot</th><th>Detail</th></tr>` +
        S.decisions.slice(0, 120).map((d) => `<tr><td class="muted">${when(d.at)}</td><td>${symLink(d.symbol)}</td><td class="muted">${KIND[d.kind] || "—"}</td>
          <td class="${d.side === "LONG" ? "up" : d.side === "SHORT" ? "dn" : ""}">${d.side || "—"}</td>
          <td><span class="act ${d.action}">${d.action}</span></td><td class="why">${esc(d.reason)}</td></tr>`).join("")
      : '<tr><td class="empty">Nothing yet. Each suggestion will show here with what the robot did.</td></tr>';

    const hist = S.orders.filter((o) => !["OPEN", "PENDING"].includes(o.status));
    const RC = { TARGET: "up", "PROFIT LOCK": "up", STOP: "dn", MANUAL: "", ENGINE: "", "SQUARE-OFF 15:20": "amb" };
    $("histT").innerHTML = hist.length
      ? `<tr><th>Symbol</th><th>From</th><th>Side</th><th>Qty</th><th>Entry</th><th>Exit</th><th>How</th><th>Charges</th><th>P&amp;L (net)</th><th>R</th><th>Session</th></tr>` +
        hist.map((o) => `<tr class="${o.status !== "CLOSED" ? "thin" : ""}"><td>${symLink(o.symbol)}</td>${kindCell(o)}${sideCell(o)}<td>${o.qty}</td>
          <td>${fmt(o.fill_price)}</td><td>${fmt(o.exit_price)}</td>
          <td><span class="reason ${RC[o.exit_reason] ?? "muted"}">${o.status === "CLOSED" ? esc(o.exit_reason) : o.status + (o.exit_reason ? " · " + esc(o.exit_reason) : "")}</span></td>
          <td>${o.charges == null ? "—" : "₹" + fmt(o.charges)}</td>
          <td class="${cls(o.pnl)}">${o.status === "CLOSED" ? rs(o.pnl) : "—"}</td><td class="${cls(o.r)}">${o.status === "CLOSED" ? rr(o.r) : "—"}</td>
          <td class="muted">${o.session}</td></tr>`).join("")
      : '<tr><td class="empty">No trades yet.</td></tr>';
  }

  function alsoNames() {
    const E_ = S.engine; if (!E_) return [];
    return (S.settings.alsoCopy || []).filter((id) => id !== E_.pick)
      .map((id) => ((E_.choices || []).find((c) => c.id === id) || { name: id }).name);
  }

  function fillAlso(st) {
    const box = $("alsoBox"), E_ = S.engine;
    box.hidden = !E_;
    if (!E_) return;
    const sc = (v) => v == null ? "—" : (v > 0 ? "+" : "") + Number(v).toFixed(1);
    // the current pick is listed too: ticked, it stays copied after the engine drops it (never twice)
    const ch = E_.choices || [];
    box.innerHTML = `<span class="muted" style="font:600 10px var(--f-ui);letter-spacing:.1em;text-transform:uppercase">Also copy</span>` +
      ch.map((c) => `<label><input type="checkbox" name="also" value="${esc(c.id)}"${(st.alsoCopy || []).includes(c.id) ? " checked" : ""}> ${esc(c.name)}
        <span class="muted">· ${esc(c.kind)} · score ${sc(c.score)}${c.id === E_.pick ? " · pick now" : ""}</span></label>`).join("") +
      `<p class="warn">Copied at full size on top of the pick, whatever the engine thinks of it. Tick the current pick to keep it if the engine drops it (it is never copied twice). A negative score means its backtest loses after costs.</p>`;
  }

  function fillForm(st) {
    const f = $("rules");
    fillAlso(st);
    for (const k of FIELDS) f[k].value = st[k];
    for (const r of f.mode) r.checked = r.value === st.mode;
    f.t_IN_ZONE.checked = st.types.includes("IN_ZONE");
    f.t_APPROACHING_OB.checked = st.types.includes("APPROACHING_OB");
    f.skipCaution.checked = st.skipCaution; f.cancelOnFlip.checked = st.cancelOnFlip;
  }

  async function save(e) {
    e.preventDefault();
    const f = $("rules"), body = {};
    for (const k of FIELDS) body[k] = f[k].value;
    body.mode = f.mode.value;
    if (S.engine) body.alsoCopy = [...f.querySelectorAll('input[name="also"]:checked')].map((x) => x.value);
    body.types = [f.t_IN_ZONE.checked && "IN_ZONE", f.t_APPROACHING_OB.checked && "APPROACHING_OB"].filter(Boolean);
    body.skipCaution = f.skipCaution.checked; body.cancelOnFlip = f.cancelOnFlip.checked;
    try { await post("/api/auto/settings", body); $("rMsg").className = "msg ok"; $("rMsg").textContent = "Saved"; formDirty = false; }
    catch (err) { $("rMsg").className = "msg err"; $("rMsg").textContent = err.message; }
    setTimeout(() => ($("rMsg").textContent = ""), 4000);
    load();
  }

  document.addEventListener("click", async (e) => {
    const b = e.target.closest("button"); if (!b) return;
    try {
      if (b.id === "power") { await post("/api/auto/settings", { enabled: !S.settings.enabled }); load(); }
      if (b.dataset.cancel) { await post(`/api/auto/orders/${b.dataset.cancel}/cancel`); load(); }
      if (b.dataset.close) {
        const o = S.orders.find((x) => x.id === Number(b.dataset.close));
        if (!confirm(`Close ${o.symbol} ${o.side} ${o.qty} at the live price (₹${fmt(o.ltp)})?`)) return;
        await post(`/api/auto/orders/${o.id}/close`); load();
      }
    } catch (err) { alert(err.message); }
  });

  document.addEventListener("DOMContentLoaded", async () => {
    $("rules").addEventListener("submit", save);
    $("rules").addEventListener("input", () => (formDirty = true));
    $("resetForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const cap = Number(e.target.capital.value);
      if (!confirm(`Reset the auto paper account to ₹${fmt(cap, 0)}? Its orders and robot log are deleted (trades already in the journal stay there).`)) return;
      try { await post("/api/auto/reset", { capital: cap }); load(); } catch (err) { alert(err.message); }
    });
    await load();
    setInterval(() => { if (!document.hidden) load(); }, S && S.marketOpen ? 2000 : 15000);
  });
})();
