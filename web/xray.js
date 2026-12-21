/* Market X-Ray page. Data: /api/xray. */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const IST = 19800;
  const fmt = (v, d = 2) => (v == null || !isFinite(v) ? "—" : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }));
  const pct = (v) => (v == null ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(2)}%`);
  const cls = (v) => (v > 0 ? "up" : v < 0 ? "dn" : "");
  const hhmm = (sec) => new Date((sec + IST) * 1000).toISOString().slice(11, 16);
  const link = (s) => `<a href="/app/stock/${encodeURIComponent(s)}">${s}</a>`;
  let X = null;

  async function load() {
    X = await (await fetch("/api/xray", { cache: "no-store" })).json();
    if (!X.ready) { $("root").innerHTML = '<p class="empty">Waiting for the first scan of the F&amp;O list…</p>'; setTimeout(load, 4000); return; }
    $("asOf").textContent = `Session ${X.session} · as of ${X.asOf ? hhmm(X.asOf / 1000) : "—"} IST${X.marketOpen ? " · live" : " · market closed"}`;
    render();
  }

  function render() {
    const b = X.breadth, t = X.tone;
    const idxCard = (i) => i.ltp == null ? `<section class="card s3"><h2>${i.label}</h2><p class="empty">No data yet.</p></section>` : `
      <section class="card s3"><h2>${i.label}</h2>
        <div class="idx"><b>${fmt(i.ltp)}</b><span class="${cls(i.chgPct)}">${pct(i.chgPct)}</span></div>
        <div class="idx-meta"><span>gap ${pct(i.gapPct)}</span><span>from open ${pct(i.fromOpenPct)}</span>
          <span>${i.orState ? "15-min range: " + i.orState : ""}</span></div>
        <canvas class="spark" data-idx="${i.name}"></canvas></section>`;
    const mini = (rows, cols) => rows.length ? `<table class="mini">${rows.map((r) => `<tr>${cols.map((c) => `<td>${c(r)}</td>`).join("")}</tr>`).join("")}</table>` : '<p class="empty">None.</p>';
    const stChip = (s) => `<span class="chip ${s === "holding" ? "ok" : s === "filled" ? "warn" : ""}">${s}</span>`;
    const mix = X.oi.mix, mixT = Object.values(mix).reduce((a, v) => a + v, 0) || 1;
    const MIXC = { "LONG BUILD-UP": "#19E58C", "SHORT COVERING": "#7CFFC4", "SHORT BUILD-UP": "#FF3B5C", "LONG UNWINDING": "#FF9AA8" };
    const maxAbs = Math.max(0.5, ...X.sectors.map((s) => Math.abs(s.chg)));

    $("root").innerHTML = `
      <div class="tone ${t.cls}"><div class="k">Market tone</div><div class="h">${t.label}</div><p>${t.text}</p></div>
      <div class="grid xr">
        ${X.indices.map(idxCard).join("")}
        <section class="card s6"><h2>Breadth <small>${b.n} F&amp;O stocks · median ${pct(b.medianChg)}</small></h2>
          <div class="bd"><span class="up">${b.adv} up</span><span class="muted">${b.unch} flat</span><span class="dn">${b.dec} down</span></div>
          <div class="bar"><i class="b" style="width:${(100 * b.adv) / b.n}%"></i><i class="g" style="width:${(100 * b.unch) / b.n}%"></i><i class="r" style="width:${(100 * b.dec) / b.n}%"></i></div>
          <div class="bd" style="margin-top:12px"><span>Above VWAP <b>${Math.round((100 * b.aboveVwap) / b.n)}%</b></span>
            <span>Flow <span class="up">${b.sides.BULL} bull</span> · <span class="dn">${b.sides.BEAR} bear</span> · <span class="muted">${b.sides.FLAT} mixed</span></span></div>
          <canvas id="breadth"></canvas></section>

        <section class="card s8"><h2>Setups the alerts would fire on <small>flow ≥ ${X.minAgree} checks and price in the order block or within ${X.proximity}% of it</small></h2>
          <div class="tw">${X.setups.length ? `<table class="t"><tr><th>Stock</th><th>Side</th><th>Flow</th><th>Block</th><th>Zone</th><th>Quality</th><th>Today</th><th>Notes</th></tr>
            ${X.setups.map((s) => `<tr><td><a class="sym" href="/app/stock/${encodeURIComponent(s.symbol)}">${s.symbol}</a></td>
              <td><span class="chip ${s.side === "BULL" ? "bull" : "bear"}">${s.side === "BULL" ? "LONG" : "SHORT"}</span></td><td>${s.agree}/${s.of}</td>
              <td><span class="chip ${s.status === "IN_ZONE" ? "hot" : ""}">${s.status === "IN_ZONE" ? "IN ZONE" : s.distPct + "% away"}</span></td>
              <td>₹${fmt(s.zone[0])}–${fmt(s.zone[1])}</td><td>${s.quality}${s.clean ? ' <span class="chip ok">clean</span>' : ""}</td>
              <td class="${cls(s.chgPct)}">${pct(s.chgPct)}</td><td class="muted">${s.notes.join(", ")}</td></tr>`).join("")}</table>`
            : '<p class="empty">No stock meets the alert rules right now.</p>'}</div></section>

        <section class="card s4"><h2>Sectors <small>avg change · up / total</small></h2>
          ${X.sectors.map((s) => `<div class="secrow"><span class="nm">${s.sector}</span>
            <span class="track"><span class="mid"></span><i style="${s.chg >= 0 ? `left:50%;width:${(50 * s.chg) / maxAbs}%;background:var(--bullc)` : `right:50%;width:${(50 * -s.chg) / maxAbs}%;background:var(--bearc)`}"></i></span>
            <span class="v ${cls(s.chg)}">${pct(s.chg)}</span><span class="a">${s.adv}/${s.total}</span></div>`).join("")}</section>

        <section class="card s4"><h2>Opening gaps <small>${X.gaps.count} stocks opened ≥1% away</small></h2>
          <div class="two"><div><h3 class="up">Gap up</h3>${mini(X.gaps.up, [(r) => link(r.symbol), (r) => `<span class="up">${pct(r.gapPct)}</span>`, (r) => stChip(r.state)])}</div>
          <div><h3 class="dn">Gap down</h3>${mini(X.gaps.down, [(r) => link(r.symbol), (r) => `<span class="dn">${pct(r.gapPct)}</span>`, (r) => stChip(r.state)])}</div></div></section>

        <section class="card s4"><h2>15-minute range breaks <small>with flow on the same side</small></h2>
          <div class="two"><div><h3 class="up">Above the range</h3>${mini(X.orb.up, [(r) => link(r.symbol), (r) => `+${r.beyondPct}%`, (r) => `${r.agree}/${r.of}`])}</div>
          <div><h3 class="dn">Below the range</h3>${mini(X.orb.down, [(r) => link(r.symbol), (r) => `−${r.beyondPct}%`, (r) => `${r.agree}/${r.of}`])}</div></div></section>

        <section class="card s4"><h2>Futures OI build-up</h2>
          <div class="bar" style="height:12px">${Object.entries(mix).map(([k, v]) => `<i style="width:${(100 * v) / mixT}%;background:${MIXC[k] || "#3A4658"}" title="${k}: ${v}"></i>`).join("")}</div>
          <div class="idx-meta" style="margin-top:8px">${Object.entries(mix).map(([k, v]) => `<span><i style="display:inline-block;width:8px;height:8px;border-radius:2px;background:${MIXC[k]}"></i> ${k.toLowerCase()} ${v}</span>`).join("")}</div>
          <div class="two"><div><h3 class="up">Long build-up</h3>${mini(X.oi.long, [(r) => link(r.symbol), (r) => `OI ${pct(r.oiChgPct)}`, (r) => `<span class="${cls(r.chgPct)}">${pct(r.chgPct)}</span>`])}</div>
          <div><h3 class="dn">Short build-up</h3>${mini(X.oi.short, [(r) => link(r.symbol), (r) => `OI ${pct(r.oiChgPct)}`, (r) => `<span class="${cls(r.chgPct)}">${pct(r.chgPct)}</span>`])}</div></div></section>

        <section class="card s4"><h2>Top movers</h2>
          <div class="two"><div><h3 class="up">Gainers</h3>${mini(X.movers.up, [(r) => link(r.symbol), (r) => `<span class="up">${pct(r.chgPct)}</span>`])}</div>
          <div><h3 class="dn">Losers</h3>${mini(X.movers.down, [(r) => link(r.symbol), (r) => `<span class="dn">${pct(r.chgPct)}</span>`])}</div></div></section>

        <section class="card s4"><h2>Most traded <small>₹ crore today</small></h2>
          ${mini(X.turnover, [(r) => link(r.symbol), (r) => "₹" + fmt(r.tvCr, 0) + " Cr", (r) => `<span class="${cls(r.chgPct)}">${pct(r.chgPct)}</span>`])}</section>
      </div>`;
    drawSparks();
    drawBreadth();
  }

  function canvas(cv) {
    const dpr = window.devicePixelRatio || 1, w = cv.clientWidth, h = cv.clientHeight;
    cv.width = w * dpr; cv.height = h * dpr;
    const ctx = cv.getContext("2d"); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.font = "10px JetBrains Mono, Menlo, monospace";
    return { ctx, w, h };
  }

  function drawSparks() {
    document.querySelectorAll("canvas.spark").forEach((cv) => {
      const i = X.indices.find((x) => x.name === cv.dataset.idx);
      if (!i || !i.path || i.path.length < 2) return;
      const { ctx, w, h } = canvas(cv);
      const vals = i.path.map((p) => p[1]).concat([i.prev, i.orh, i.orl].filter((v) => v));
      const lo = Math.min(...vals), hi = Math.max(...vals);
      const X0 = (k) => 2 + (k / 74) * (w - 46), Y = (v) => 4 + ((hi - v) / (hi - lo || 1)) * (h - 16);
      const t0 = i.path[0][0];
      const hline = (v, col, label, dash) => { if (!v) return; ctx.setLineDash(dash); ctx.strokeStyle = col; ctx.beginPath(); ctx.moveTo(0, Y(v)); ctx.lineTo(w - 44, Y(v)); ctx.stroke(); ctx.setLineDash([]); ctx.fillStyle = col; ctx.fillText(label, w - 40, Y(v) + 3); };
      hline(i.prev, "#5E6C82", "prev", [3, 3]);
      hline(i.orh, "rgba(255,176,32,.7)", "15m H", [1, 2]);
      hline(i.orl, "rgba(255,176,32,.7)", "15m L", [1, 2]);
      const col = i.chgPct >= 0 ? "#19E58C" : "#FF3B5C";
      ctx.beginPath();
      i.path.forEach((p, k) => { const x = X0((p[0] - t0) / 300), y = Y(p[1]); k ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
      ctx.strokeStyle = col; ctx.lineWidth = 1.6; ctx.stroke(); ctx.lineWidth = 1;
      ctx.fillStyle = "#5E6C82"; ctx.fillText("09:15", 2, h - 2);
    });
  }

  function drawBreadth() {
    const cv = $("breadth"), p = X.breadth.path;
    if (!cv) return;
    const { ctx, w, h } = canvas(cv);
    if (p.length < 2) { ctx.fillStyle = "#5E6C82"; ctx.fillText("Breadth through the day appears after the first few minutes.", 4, h / 2); return; }
    const t0 = p[0][0], mid = h / 2;
    const X0 = (t) => 30 + ((t - t0) / (375 * 60)) * (w - 34), Y = (v) => mid - v * (mid - 8);
    ctx.strokeStyle = "#1A2433"; ctx.beginPath(); ctx.moveTo(30, mid); ctx.lineTo(w, mid); ctx.stroke();
    ctx.fillStyle = "#5E6C82"; ctx.fillText("more up", 0, 10); ctx.fillText("more dn", 0, h - 2);
    ctx.beginPath();
    p.forEach((r, k) => { const v = (r[1] - r[2]) / (r[1] + r[2] || 1); const x = X0(r[0]), y = Y(v); k ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
    const last = p.at(-1), col = last[1] >= last[2] ? "#19E58C" : "#FF3B5C";
    ctx.strokeStyle = col; ctx.lineWidth = 1.6; ctx.stroke(); ctx.lineWidth = 1;
    ctx.fillStyle = "#5E6C82"; ctx.fillText(hhmm(t0), 30, h - 2); ctx.textAlign = "right"; ctx.fillText(hhmm(last[0]), w, h - 2); ctx.textAlign = "left";
  }

  document.addEventListener("DOMContentLoaded", () => {
    load();
    setInterval(() => { if (!document.hidden && X && X.marketOpen) load(); }, 60000);
    let tm; window.addEventListener("resize", () => { clearTimeout(tm); tm = setTimeout(() => X && X.ready && render(), 150); });
  });
})();
