/* Stock chart page: the session's candles with every order block, the suggested zone and its
   reference levels, and a rule-by-rule check of the setup. Data: /api/ob/stock/:symbol. */
(function () {
  "use strict";
  const IST = 19800;
  const SYM = decodeURIComponent(location.pathname.split("/").pop() || "").toUpperCase();
  const $ = (id) => document.getElementById(id);
  const fmt = (v, d = 2) => (v == null || !isFinite(v) ? "—" : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }));
  const pct = (v) => (v == null ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(2) + "%");
  const cls = (v) => (v > 0 ? "up" : v < 0 ? "dn" : "");
  const hhmm = (t) => new Date((t + IST) * 1000).toISOString().slice(11, 16);
  const COL = { bull: "#19E58C", bear: "#FF3B5C", amb: "#FFB020", vw: "#6FA3FF", ink3: "#5E6C82" };
  const rgba = (hex, a) => { const n = parseInt(hex.slice(1), 16); return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`; };
  const STORE_RISK = "zb-risk-rs";

  let D = null, tf = Number(localStorage.getItem("zb-tf") || 3), chart = null, candle = null, vol = null, lines = [], bars = [];
  document.title = `${SYM} · Chart · Order Block`;

  /* ---------------- data ---------------- */
  async function load() {
    const r = await fetch("/api/ob/stock/" + encodeURIComponent(SYM), { cache: "no-store" });
    if (!r.ok) {
      $("plan").innerHTML = `<div class="verdict none"><div class="k">Not found</div><div class="h">${SYM}</div><p>This stock is not in the current snapshot. Go back to the Order Block terminal and pick a stock.</p></div>`;
      return;
    }
    D = await r.json();
    renderHead();
    renderChart();
    renderPlan();
    renderTable();
  }

  function aggregate(m1, minutes) {
    const out = [];
    for (const c of m1) {
      const d = new Date((c[0] + IST) * 1000);
      const m = d.getUTCHours() * 60 + d.getUTCMinutes() - 555;
      const start = c[0] - (((m % minutes) + minutes) % minutes) * 60;
      const b = out[out.length - 1];
      if (b && b[0] === start) { b[2] = Math.max(b[2], c[2]); b[3] = Math.min(b[3], c[3]); b[4] = c[4]; b[5] += c[5]; }
      else out.push([start, c[1], c[2], c[3], c[4], c[5]]);
    }
    return out;
  }

  /* the setup the page suggests: the actionable block on the flow's side */
  function setup() {
    const side = D.side, ob = D.primaryOB, plan = D.plan;
    if (!ob || !plan || (side !== "BULL" && side !== "BEAR")) return null;
    const bull = ob.bull;
    const entry = bull ? ob.top : ob.bot;                 // limit at the zone's near edge (as backtested)
    const stop = plan.invalidation;
    const risk = Math.abs(entry - stop);
    if (!(risk > 0)) return null;
    const t15 = bull ? entry + 1.5 * risk : entry - 1.5 * risk;
    const rr = (t) => (t == null ? null : Math.abs(t - entry) / risk);
    return { bull, ob, entry, stop, risk, t1: plan.target1, t2: plan.target2, t15, rr1: rr(plan.target1), rr2: rr(plan.target2), rr15: 1.5 };
  }

  /* ---------------- header ---------------- */
  function renderHead() {
    $("sym").textContent = D.symbol;
    $("name").textContent = `${D.name || ""} · ${D.sector || ""}`;
    const tag = $("sideTag");
    tag.className = "sk-tag " + (D.side === "BULL" ? "bull" : D.side === "BEAR" ? "bear" : "flat");
    tag.textContent = D.side === "FLAT" ? "MIXED FLOW" : D.tag || D.side;
    $("ltp").textContent = "₹" + fmt(D.ltp);
    $("chg").className = cls(D.chgPct);
    $("chg").textContent = `${D.ltp && D.prev ? (D.ltp - D.prev > 0 ? "+" : "") + fmt(D.ltp - D.prev) : ""}  ${pct(D.chgPct)}`;
    const chip = (k, v, c = "") => `<span class="sk-chip">${k} <b class="${c}">${v}</b></span>`;
    $("chips").innerHTML =
      chip("FLOW", `${D.agree ?? "—"}/${D.totalChecks ?? "—"}`) +
      chip("STRENGTH", D.strength ?? "—") +
      chip("SETUP", D.setupScore ?? "—") +
      (D.buildup ? chip(D.oiKind === "LIVE" ? "OI live" : "OI", `${D.oiChgPct == null ? "" : pct(D.oiChgPct) + " · "}${D.buildup}`, /LONG BUILD|SHORT COVER/.test(D.buildup) ? "up" : "dn") : "") +
      chip("BUY", D.buyPct == null ? "—" : D.buyPct.toFixed(1) + "%") +
      chip("CVD", (D.cvdCr > 0 ? "+" : "") + fmt(D.cvdCr) + " Cr", cls(D.cvdCr)) +
      chip("VWAP", fmt(D.vwap));
    $("upstoxBtn").href = "https://pro.upstox.com/";
  }

  /* ---------------- chart ---------------- */
  function renderChart() {
    bars = aggregate(D.candles1m || [], tf);
    $("chartEmpty").hidden = bars.length > 1;
    if (!chart) {
      const el = $("chart");
      const light = document.documentElement.getAttribute("data-theme") === "light";
      chart = LightweightCharts.createChart(el, {
        autoSize: true,
        layout: { background: { color: "transparent" }, textColor: light ? "#4a5568" : "#9AA8BD", fontFamily: "JetBrains Mono, Menlo, monospace", fontSize: 11 },
        grid: { vertLines: { color: light ? "#eef1f5" : "#0F1622" }, horzLines: { color: light ? "#eef1f5" : "#0F1622" } },
        rightPriceScale: { borderColor: light ? "#dde3ec" : "#1A2433", scaleMargins: { top: 0.08, bottom: 0.18 } },
        timeScale: { borderColor: light ? "#dde3ec" : "#1A2433", timeVisible: true, secondsVisible: false, rightOffset: el.clientWidth < 600 ? 5 : 14 },
        crosshair: { mode: 0 },
      });
      candle = chart.addCandlestickSeries({ upColor: COL.bull, downColor: COL.bear, borderVisible: false, wickUpColor: COL.bull, wickDownColor: COL.bear, priceLineVisible: false });
      vol = chart.addHistogramSeries({ priceScaleId: "v", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
      chart.priceScale("v").applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
      chart.timeScale().subscribeVisibleLogicalRangeChange(drawBoxes);
      new ResizeObserver(drawBoxes).observe(el);
    }
    candle.setData(bars.map((b) => ({ time: b[0] + IST, open: b[1], high: b[2], low: b[3], close: b[4] })));
    vol.setData(bars.map((b) => ({ time: b[0] + IST, value: b[5], color: b[4] >= b[1] ? rgba(COL.bull, 0.28) : rgba(COL.bear, 0.28) })));
    for (const l of lines) candle.removePriceLine(l);
    lines = [];
    const line = (price, title, color, style, width = 1) => {
      if (price == null || !isFinite(price)) return;
      lines.push(candle.createPriceLine({ price, title, color, lineStyle: style, lineWidth: width, axisLabelVisible: true }));
    };
    line(D.prev, "prev close", COL.ink3, 2);
    line(D.vwap, "VWAP", COL.vw, 1);
    line(D.poc, "POC", "#d7dde8", 0);
    const s = setup();
    if (s) {
      line(s.entry, s.bull ? "BUY limit" : "SELL limit", "#ffffff", 0, 2);
      line(s.stop, "stop", COL.amb, 0, 2);
      const tc = s.bull ? COL.bull : COL.bear;
      line(s.t15, "1.5R", tc, 2);
      if (s.t1 != null) line(s.t1, "T1", tc, 2);
      if (s.t2 != null) line(s.t2, "T2", tc, 2);
    }
    for (const o of D.paper || []) {
      const px = o.fill_price || o.limit_price;
      if (px) line(px, `${o.auto ? "auto " : ""}paper ${o.side === "LONG" ? "buy" : "sell"} ${o.qty}${o.status === "OPEN" ? " (open)" : ""}`, "#B388FF", 0, 2);
      if (o.stop_price) line(o.stop_price, o.auto ? "auto stop" : "paper stop", "#B388FF", 2);
      if (o.target_price) line(o.target_price, o.auto ? "auto target" : "paper target", "#B388FF", 2);
    }
    if (!renderChart.fitted) { chart.timeScale().fitContent(); renderChart.fitted = true; }
    requestAnimationFrame(drawBoxes);
  }

  /* order blocks as boxes from their candle to now, the suggested one outlined in white */
  function drawBoxes() {
    const cv = $("obLayer");
    if (!chart || !D) return;
    const dpr = window.devicePixelRatio || 1;
    const w = cv.clientWidth, h = cv.clientHeight;
    cv.width = w * dpr; cv.height = h * dpr;
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    if (!bars.length) return;
    const ts = chart.timeScale();
    const plotW = w - chart.priceScale("right").width();
    const snap = (t) => { const b = bars.find((x) => x[0] + tf * 60 > t) || bars[bars.length - 1]; return b[0] + IST; };
    const key = D.primaryOB;
    const isK = (b) => Boolean(key && b.t === key.t && b.bull === key.bull);
    const blocks = [...(D.blocks || [])].sort((a, b) => isK(a) - isK(b));   // suggested block drawn last (on top)
    ctx.font = "600 10px JetBrains Mono, Menlo, monospace";
    for (const b of blocks) {
      const isKey = key && b.t === key.t && b.bull === key.bull;
      const x1 = ts.timeToCoordinate(snap(b.t));
      const yTop = candle.priceToCoordinate(b.top), yBot = candle.priceToCoordinate(b.bot);
      if (x1 == null || yTop == null || yBot == null) continue;
      const dead = b.invalidated || b.status === "MITIGATED";
      const c = b.bull ? COL.bull : COL.bear;
      const x = Math.max(0, x1), y = Math.min(yTop, yBot), hh = Math.max(2, Math.abs(yBot - yTop));
      const bw = Math.max(plotW - x, 4);
      // the block's own candle: a solid marker so you can see where the zone came from
      ctx.fillStyle = rgba(c, dead ? 0.08 : isKey ? 0.3 : 0.2);
      ctx.fillRect(x, y, bw, hh);
      ctx.fillStyle = rgba(c, dead ? 0.3 : 0.9);
      ctx.fillRect(x, y, 3, hh);
      ctx.setLineDash(dead ? [4, 3] : []);
      ctx.strokeStyle = isKey ? "#ffffff" : rgba(c, dead ? 0.4 : 0.9);
      ctx.lineWidth = isKey ? 2 : 1.2;
      ctx.strokeRect(x + 0.5, y + 0.5, bw - 1, hh - 1);
      ctx.setLineDash([]);
      const label = `${isKey ? "★ " : ""}${b.bull ? "BULL" : "BEAR"} OB ${b.timeIST || ""} · ${String(b.status || "").replace("_", " ")} · ${b.str}×`;
      const tw = ctx.measureText(label).width + 10;
      // below a bullish zone / above a bearish one; pulled left when it would run off the chart
      const lx = Math.max(2, Math.min(x + 4, plotW - tw - 4));
      const ly = b.bull ? y + hh + 14 : y - 5;
      ctx.fillStyle = "rgba(4,6,10,.88)";
      ctx.fillRect(lx, ly - 11, tw, 15);
      ctx.strokeStyle = isKey ? "#ffffff" : rgba(c, dead ? 0.4 : 0.8);
      ctx.lineWidth = 1;
      ctx.strokeRect(lx + 0.5, ly - 10.5, tw - 1, 14);
      ctx.fillStyle = isKey ? "#fff" : rgba(c, dead ? 0.6 : 1);
      ctx.fillText(label, lx + 5, ly);
    }
  }

  /* ---------------- trade suggestion ---------------- */
  function renderPlan() {
    const s = setup();
    const el = $("plan");
    const ob = D.primaryOB;
    let verdict;
    if (!s) {
      const why = D.side === "FLAT" ? "Order flow is mixed: the five checks do not agree on a side."
        : !ob ? `No fresh ${D.side === "BULL" ? "bullish" : "bearish"} order block within ${D.obRules.maxDistPct}% of price that is narrower than ${D.obRules.maxZoneAtr}× ATR.`
        : "No usable reference plan for this block.";
      verdict = `<div class="verdict none"><div class="k">Suggestion</div><div class="h">No setup now</div><p>${why} The blocks on the chart are for context; wait for one on the flow's side.</p></div>`;
    } else {
      const inZone = ob.status === "IN_ZONE";
      const caution = (ob.qualityNotes || []).filter((n) => n === "after 14:30" || n === "against VWAP");
      const weakFlow = (D.agree || 0) < 4;
      const dir = s.bull ? "Long" : "Short";
      const head = inZone ? `${dir} setup · price is in the zone` : `${dir} setup · wait for the zone`;
      const how = inZone
        ? `Price is trading inside the ${s.bull ? "bullish" : "bearish"} order block now.`
        : `Price is ${ob.distPct}% ${s.bull ? "above" : "below"} the ${ob.status === "UNTESTED" ? "untested" : "retested"} ${s.bull ? "bullish" : "bearish"} order block. Plan: a ${s.bull ? "buy" : "sell"} limit at ₹${fmt(s.entry)} if price comes back to it.`;
      const warn = [weakFlow ? `flow only ${D.agree}/${D.totalChecks} (alerts need 4)` : "", ...caution].filter(Boolean);
      verdict = `<div class="verdict ${s.bull ? "long" : "short"}"><div class="k">Suggestion</div><div class="h">${head}</div>
        <p>${how}${warn.length ? ` <span class="amb">Caution: ${warn.join(", ")}.</span>` : ""}</p></div>`;
    }

    let levels = "";
    if (s) {
      const pctOf = (v) => (v == null ? "" : `<small>${(((v - s.entry) / s.entry) * 100 * (s.bull ? 1 : -1)).toFixed(2)}%</small>`);
      levels = `<div><div class="sec-h">Reference levels</div><dl class="levels">
        <dt>Zone</dt><dd>₹${fmt(s.ob.bot)} – ${fmt(s.ob.top)}</dd>
        <dt>${s.bull ? "Buy" : "Sell"} limit</dt><dd><b>₹${fmt(s.entry)}</b></dd>
        <dt>Stop</dt><dd class="amb">₹${fmt(s.stop)} <small>risk ₹${fmt(s.risk)}/sh</small></dd>
        <dt>1.5R</dt><dd class="${s.bull ? "up" : "dn"}">₹${fmt(s.t15)} ${pctOf(s.t15)}</dd>
        <dt>T1</dt><dd class="${s.bull ? "up" : "dn"}">${s.t1 == null ? "—" : `₹${fmt(s.t1)} <small>1:${s.rr1.toFixed(1)}</small>`}</dd>
        <dt>T2</dt><dd class="${s.bull ? "up" : "dn"}">${s.t2 == null ? "—" : `₹${fmt(s.t2)} <small>1:${s.rr2.toFixed(1)}</small>`}</dd>
      </dl></div>
      <div class="sizer">Risk ₹ <input id="riskRs" type="number" min="0" step="100" value="${localStorage.getItem(STORE_RISK) || 1000}"> → <span id="qty"></span></div>
      <a class="sk-btn sk-log sk-paper" id="paperTrade" href="#">Paper trade this setup →</a>
      <a class="sk-btn sk-log" id="logTrade" href="#">Log this trade in the journal →</a>`;
    }

    const checkRow = (state, text, right = "") => `<li class="${state}"><span class="i">${state === "y" ? "✓" : state === "n" ? "✕" : "–"}</span><span>${text}</span>${right ? `<span class="r">${right}</span>` : ""}</li>`;
    const want = D.side === "BEAR" ? "BEAR" : "BULL";
    const flowRows = (D.checks || []).map((c) => checkRow(c.state === want ? "y" : c.state === "NEUTRAL" ? "z" : "n", c.label)).join("");

    // the block against each backtested rule, with that rule's 90-day verdict
    const R = D.rules || {}, B = D.obRules;
    const vchip = (id) => (R[id] ? `<span class="vchip ${R[id].verdict}">${R[id].verdict.toUpperCase()}</span>` : "");
    let ruleRows = "";
    if (ob) {
      const z = ob.zoneAtr, now = new Date(Date.now() + IST * 1000), mins = now.getUTCHours() * 60 + now.getUTCMinutes();
      const withVwap = D.vwap ? (ob.bull ? D.ltp > D.vwap : D.ltp < D.vwap) : null;
      ruleRows =
        checkRow(z == null ? "z" : z >= B.idealZoneAtr[0] && z < B.idealZoneAtr[1] ? "y" : "n", `Zone ${B.idealZoneAtr[0]}–${B.idealZoneAtr[1]}× ATR wide${vchip("zoneIdeal")}`, z == null ? "" : z.toFixed(2) + "×") +
        checkRow(ob.ageBars < B.staleBars ? "y" : "n", `Within ${B.staleBars} bars of the block${vchip("fresh")}`, `${ob.ageBars} bars`) +
        checkRow(ob.str < B.strongImpulse ? "y" : "n", `Impulse under ${B.strongImpulse}× range${vchip("impulse")}`, ob.str + "×") +
        checkRow(withVwap == null ? "z" : withVwap ? "y" : "n", `On the right side of VWAP${vchip("vwap")}`) +
        checkRow(mins < B.lateMinuteIST || !D.marketOpen ? "y" : "n", `Before 14:30${vchip("early")}`, D.marketOpen ? hhmm(Date.now() / 1000) : "closed") +
        checkRow(ob.quality >= 75 ? "y" : ob.quality >= 50 ? "z" : "n", "Block quality", `${ob.quality}/100`);
    }
    const o = R._overall;
    const stats = o && o.trades
      ? `<div class="stats">In the 90-day backtest (${o.from} → ${o.to}) this exact setup (first retest, stop 0.5× ATR past the zone, target 1.5R) won <b>${o.winPct}%</b> of <b>${o.trades.toLocaleString("en-IN")}</b> trades and averaged <b>${o.netR > 0 ? "+" : ""}${o.netR}R</b> per trade after a 0.05% cost. Treat the levels as a map, not a signal.</div>`
      : "";

    if (!s) levels = `<a class="sk-btn sk-log sk-paper" href="/app/paper?symbol=${encodeURIComponent(D.symbol)}">Paper trade ${D.symbol} →</a>` +
      `<a class="sk-btn sk-log" href="/app/journal?symbol=${encodeURIComponent(D.symbol)}">Log a trade in ${D.symbol} →</a>`;
    const live = (D.paper || []);
    if (live.length) levels += `<div class="sk-paperlist"><div class="sec-h">Your paper orders here</div>${live.map((o) =>
      `<div>${o.auto ? "AUTO " : ""}${o.status === "OPEN" ? "OPEN" : "PENDING"} ${o.side} ${o.qty} @ ${o.fill_price ? fmt(o.fill_price) : o.type === "MARKET" ? "market" : fmt(o.limit_price)}${o.pnl != null ? ` · <span class="${cls(o.pnl)}">${o.pnl > 0 ? "+" : ""}₹${fmt(o.pnl)}</span>` : ""} <a href="${o.auto ? "/app/auto" : "/app/paper"}">manage →</a></div>`).join("")}</div>`;
    el.innerHTML = verdict + levels +
      `<div><div class="sec-h">Order flow · ${D.agree ?? "—"}/${D.totalChecks ?? "—"} ${D.side}</div><ul class="checks">${flowRows || checkRow("z", "No flow data yet")}</ul></div>` +
      (ruleRows ? `<div><div class="sec-h">Block vs backtested rules</div><ul class="checks">${ruleRows}</ul></div>` : "") + stats;

    const inp = $("riskRs");
    if (inp && s) {
      const upd = () => {
        const rs = Math.max(0, Number(inp.value) || 0);
        localStorage.setItem(STORE_RISK, rs);
        const q = Math.floor(rs / s.risk);
        $("qty").innerHTML = q > 0 ? `<b>${q.toLocaleString("en-IN")}</b> shares · ₹${fmt(q * s.entry, 0)} position` : "risk too small for 1 share";
        const r2 = (v) => (v == null ? "" : Number(v).toFixed(2));
        const qs = { symbol: D.symbol, side: s.bull ? "LONG" : "SHORT", entry: r2(s.entry), stop: r2(s.stop), target: r2(s.t15), qty: q > 0 ? q : "" };
        $("logTrade").href = "/app/journal?" + new URLSearchParams(qs);
        $("paperTrade").href = "/app/paper?" + new URLSearchParams({ ...qs, type: "LIMIT" });
      };
      inp.addEventListener("input", upd); upd();
    }
  }

  /* ---------------- block table ---------------- */
  function renderTable() {
    const key = D.primaryOB;
    const rows = [...(D.blocks || [])].sort((a, b) => b.t - a.t);
    $("obCount").textContent = rows.length ? `${rows.length} found` : "";
    const st = (b) => {
      const s = String(b.status || "");
      return `<span class="pill ${s === "IN_ZONE" ? "in" : s === "UNTESTED" ? "fresh" : ""}">${s.replace("_", " ") || "—"}</span>`;
    };
    $("obTable").innerHTML = `<tr><th>Side</th><th>Formed</th><th>Zone</th><th>Impulse</th><th>Status</th><th>Distance</th><th>Quality</th><th>Notes</th></tr>` +
      (rows.map((b) => {
        const isKey = key && b.t === key.t && b.bull === key.bull;
        return `<tr class="${isKey ? "key" : ""} ${b.invalidated ? "dead" : ""}">
          <td class="${b.bull ? "up" : "dn"}">${isKey ? "★ " : ""}${b.bull ? "Bullish" : "Bearish"}</td>
          <td>${b.timeIST || hhmm(b.t)}</td><td>₹${fmt(b.bot)} – ${fmt(b.top)}</td><td>${b.str}×</td>
          <td>${st(b)}</td><td>${b.distPct == null ? "—" : b.distPct + "%"}</td>
          <td>${b.quality == null ? "—" : b.quality}</td><td class="muted">${(b.qualityNotes || []).join(", ") || (b.invalidated ? "closed through" : "")}</td></tr>`;
      }).join("") || `<tr><td colspan="8" class="muted">No order blocks on this session's 3-minute candles yet.</td></tr>`);
  }

  /* ---------------- controls ---------------- */
  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".sk-tf button").forEach((b) => {
      b.classList.toggle("on", Number(b.dataset.tf) === tf);
      b.addEventListener("click", () => {
        tf = Number(b.dataset.tf); localStorage.setItem("zb-tf", tf);
        document.querySelectorAll(".sk-tf button").forEach((x) => x.classList.toggle("on", x === b));
        renderChart.fitted = false; renderChart();
      });
    });
    $("copyBtn").addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(SYM); $("copyBtn").textContent = "Copied ✓"; } catch { $("copyBtn").textContent = "Copy failed"; }
      setTimeout(() => ($("copyBtn").textContent = "Copy"), 1400);
    });
    load();
    // live: refresh with the terminal's poll while NSE trades
    setInterval(() => { if (D && D.marketOpen && !document.hidden) load(); }, 20000);
  });
})();
