"""HTTP routes: pages, client bundles and APIs, served by FastAPI.

Pages and client bundles come from /frontend; the terminal's scripts are concatenated into one
bundle in the order of client/orderblock/index.js. Fonts and GSAP come from public CDNs.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse

ROOT = Path(__file__).resolve().parent.parent.parent / "frontend"
WEB = Path(__file__).resolve().parent.parent.parent / "web"   # the app's own pages (chart, journal, engine, ...)
PUBLIC = ROOT / "public"
OB = ROOT / "client" / "orderblock"
SETTINGS_DIR = ROOT / "client" / "settings"
DARK_CSS = ["core-stage.css", "mobile-stack.css", "shell-ui.css"]
STAGE_JS = ["math-and-model.js", "stage-funnel.js", "tiles-tickets.js", "fx-inspector.js",
            "mobile-stack.js", "controls-boot.js"]
FONTS_CSS = ("@import url('https://fonts.googleapis.com/css2?family=Inter+Tight:wght@400;500;600;700"
             "&family=JetBrains+Mono:wght@400;500;600;700&display=swap');\n")
GSAP = "https://cdn.jsdelivr.net/npm/gsap@3.15.1/dist/gsap.min.js"
NO_CACHE = {"Cache-Control": "public, max-age=0, must-revalidate"}


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


# CSS fix: the phone layout (#stack) stayed on screen over the desktop
# stage after the window grew from phone width back to desktop width.
CSS_FIXES = """
/* === edgeline fixes === */
html:not(.stacked) #stack{display:none}
/* phone sector chips: the base styles only cover the desktop #chips copy, so these fell back to plain
   grey buttons. Same look as the desktop chips: dark tile, name, change, advancers/decliners strip. */
#stack .schips{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}
#stack .schips .chip{position:relative;display:block;width:100%;height:38px;padding:7px 9px 0;text-align:left;
  border-radius:6px;border:1px solid rgba(26,36,51,.9);background:rgba(4,6,10,.8);cursor:pointer;
  box-sizing:border-box;transition:border-color .14s,background .14s}
#stack .schips .chip:active{background:rgba(14,20,30,.95)}
#stack .schips .chip.up{border-color:rgba(30,158,110,.32)}
#stack .schips .chip.dn{border-color:rgba(194,58,82,.28)}
#stack .schips .chip .r1{display:flex;justify-content:space-between;align-items:baseline;gap:6px;line-height:1;overflow:hidden}
#stack .schips .chip .r1 .cap{font:600 10px/1 var(--f-ui);letter-spacing:.1em;text-transform:uppercase;
  color:rgba(154,168,189,.8);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#stack .schips .chip .r1 .v{font:500 11px/1 var(--f-num);font-variant-numeric:tabular-nums;white-space:nowrap}
#stack .schips .chip .strip{position:absolute;left:9px;right:9px;bottom:6px;height:5px;display:flex;gap:1px;opacity:.7}
#stack .schips .chip .strip i{flex:1 1 0;height:100%;border-radius:1px}
html[data-theme="light"] #stack .schips .chip{background:#fff;border-color:rgba(20,30,50,.12)}
html[data-theme="light"] #stack .schips .chip .r1 .cap{color:rgba(40,50,70,.75)}
"""


def css_bundle() -> str:
    return "\n".join(f"/* === {n} === */\n{_read(OB / 'css' / n)}" for n in DARK_CSS) + CSS_FIXES


def js_bundle() -> str:
    s1 = _read(OB / "js" / "theme-canvas.js")
    s2 = _read(OB / "js" / "live-feed.js")
    body = "\n".join(f"/* === {n} === */\n{_read(OB / 'js' / n)}" for n in STAGE_JS)
    s3 = f'(function(){{\n"use strict";\n{body}\n}})();\n'
    return (f"/* === theme-canvas.js === */\n{s1}\n/* === live-feed.js === */\n{s2}\n"
            f"/* === Stage engine === */\n{s3}")


VT_OPT_IN = ("<style>@media (prefers-reduced-motion: no-preference){@view-transition{navigation:auto}}"
             "</style>")


def _page(name: str) -> Response:
    """The page as shipped, with the cross-page transition opt-in declared in <head> so every
    page has it at first render (otherwise the browser aborts the transition and logs
    'ViewTransition opt-in disabled')."""
    extra = VT_OPT_IN + '\n<script defer src="/web/nav-extra.js"></script>' + \
        ('\n<script defer src="/web/chart-link.js"></script>' if name == "orderblock.html" else "")
    html = _read(PUBLIC / name).replace("</head>", extra + "\n</head>", 1)
    return Response(html, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


def make_router(svc, edge=None, journal=None, paper=None, auto=None, engine=None) -> APIRouter:
    r = APIRouter()

    # ---------- pages ----------
    @r.get("/")
    @r.get("/app")
    @r.get("/app/orderblock")
    def page_terminal():
        return _page("orderblock.html")

    @r.get("/edge")
    @r.get("/app/edge")
    def page_edge():
        return _page("edge.html")

    @r.get("/settings")
    @r.get("/app/settings")
    def page_settings():
        return _page("settings.html")

    # ---------- bundles + vendor ----------
    @r.get("/static/ob/orderblock.css")
    def ob_css():
        return Response(css_bundle(), media_type="text/css; charset=utf-8", headers=NO_CACHE)

    @r.get("/static/ob/orderblock-light.css")
    def ob_light():
        return Response(f"/* === light-theme.css === */\n{_read(OB / 'css' / 'light-theme.css')}",
                        media_type="text/css; charset=utf-8", headers=NO_CACHE)

    @r.get("/static/ob/orderblock.js")
    def ob_js():
        return Response(js_bundle(), media_type="application/javascript; charset=utf-8", headers=NO_CACHE)

    @r.get("/static/settings/settings.css")
    def settings_css():
        return FileResponse(SETTINGS_DIR / "settings.css")

    @r.get("/settings.js")
    @r.get("/static/settings/settings-controller.js")
    def settings_js():
        return FileResponse(SETTINGS_DIR / "settings-controller.js", media_type="application/javascript")

    @r.get("/market-hours.js")
    def hours_js():
        return FileResponse(ROOT / "market-hours.js", media_type="application/javascript")

    @r.get("/theme-ob.css")
    def theme_css():
        return FileResponse(PUBLIC / "theme-ob.css")

    @r.get("/nav-rail.js")
    def nav_js():
        return FileResponse(PUBLIC / "nav-rail.js", media_type="application/javascript")

    @r.get("/vendor/fonts.css")
    def fonts():
        return Response(FONTS_CSS, media_type="text/css; charset=utf-8")

    @r.get("/vendor/gsap.min.js")
    def gsap():
        return RedirectResponse(GSAP)

    # ---------- data ----------
    @r.get("/api/ob/live/snapshot")
    @r.get("/api/ob/sample/snapshot")
    def snapshot(sector: str = "ALL", side: str = "ALL", sort: str = "MAX_GAINS"):
        return JSONResponse(svc.snapshot(sector, side, sort), headers={"Cache-Control": "private, no-cache"})

    @r.get("/api/ob/stock/{symbol}")
    def stock_api(symbol: str):
        from .service import stock_detail
        d = stock_detail(svc, symbol)
        if not d:
            raise HTTPException(404, f"{symbol.upper()} is not in the current snapshot")
        if paper is not None:
            d["paper"] = [o for o in paper.orders(d["symbol"], 20) if o["status"] in ("PENDING", "OPEN")]
        if auto is not None:
            d["paper"] += [{**o, "auto": True} for o in auto.broker.orders(d["symbol"], 20)
                           if o["status"] in ("PENDING", "OPEN")]
        return JSONResponse(d, headers={"Cache-Control": "no-store"})

    @r.get("/app/stock/{symbol}")
    def stock_page(symbol: str):
        html = (WEB / "stock.html").read_text(encoding="utf-8")
        return Response(html, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})

    # ---------- trade journal ----------
    from .journal import Journal, clean_trade

    def own_page(name):
        return Response((WEB / name).read_text(encoding="utf-8"), media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "no-cache"})

    @r.get("/app/journal")
    def journal_page():
        return own_page("journal.html")

    @r.get("/api/journal")
    def journal_list(mode: str = "all"):
        return JSONResponse(journal.report(svc, mode), headers={"Cache-Control": "no-store"})

    @r.post("/api/journal")
    async def journal_add(request: Request):
        try:
            t = clean_trade(await request.json())
        except ValueError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        tid = journal.add(t, Journal.snapshot(svc, t["symbol"]))
        return {"ok": True, "id": tid}

    @r.patch("/api/journal/{tid}")
    async def journal_edit(tid: int, request: Request):
        body = await request.json()
        try:
            if "exit_price" in body and body["exit_price"] not in (None, ""):
                body["exit_price"] = float(body["exit_price"])
                if body["exit_price"] <= 0:
                    raise ValueError("exit price must be above 0")
            elif "exit_price" in body:
                body["exit_price"] = None
            for k in ("qty", "entry_price", "stop_price", "target_price", "charges"):
                if k in body and body[k] not in (None, ""):
                    body[k] = float(body[k])
        except (TypeError, ValueError) as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        if not journal.update(tid, body):
            raise HTTPException(404, "trade not found")
        return {"ok": True}

    @r.delete("/api/journal/{tid}")
    def journal_delete(tid: int):
        if not journal.delete(tid):
            raise HTTPException(404, "trade not found")
        return {"ok": True}

    # ---------- paper trading ----------
    @r.get("/app/paper")
    def paper_page():
        return own_page("paper.html")

    @r.get("/api/paper")
    def paper_state():
        return JSONResponse({"account": paper.account(), "orders": paper.orders()}, headers={"Cache-Control": "no-store"})

    @r.post("/api/paper/orders")
    async def paper_place(request: Request):
        try:
            return {"ok": True, **paper.place(await request.json())}
        except ValueError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    @r.post("/api/paper/orders/{oid}/cancel")
    def paper_cancel(oid: int):
        if not paper.cancel(oid):
            return JSONResponse({"ok": False, "error": "only a pending order can be cancelled"}, status_code=400)
        return {"ok": True}

    @r.post("/api/paper/orders/{oid}/close")
    def paper_close(oid: int):
        try:
            if not paper.close(oid):
                return JSONResponse({"ok": False, "error": "only an open position can be closed"}, status_code=400)
        except ValueError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        return {"ok": True}

    @r.patch("/api/paper/orders/{oid}")
    async def paper_modify(oid: int, request: Request):
        try:
            if not paper.modify(oid, await request.json()):
                return JSONResponse({"ok": False, "error": "nothing to change"}, status_code=400)
        except (TypeError, ValueError) as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        return {"ok": True}

    @r.post("/api/paper/reset")
    async def paper_reset(request: Request):
        try:
            paper.reset(float((await request.json()).get("capital") or 0))
        except (TypeError, ValueError) as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        return {"ok": True}

    # ---------- auto paper trading ----------
    def _err(e):
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    @r.get("/app/auto")
    def auto_page():
        return own_page("auto.html")

    @r.get("/api/auto")
    def auto_state():
        return JSONResponse(auto.state(), headers={"Cache-Control": "no-store"})

    @r.post("/api/auto/settings")
    async def auto_settings(request: Request):
        try:
            return {"ok": True, "settings": auto.update_settings(await request.json())}
        except (TypeError, ValueError) as e:
            return _err(e)

    @r.post("/api/auto/orders/{oid}/cancel")
    def auto_cancel(oid: int):
        if not auto.broker.cancel(oid, "cancelled by you"):
            return _err("only a pending order can be cancelled")
        return {"ok": True}

    @r.post("/api/auto/orders/{oid}/close")
    def auto_close(oid: int):
        try:
            if not auto.broker.close(oid):
                return _err("only an open position can be closed")
        except ValueError as e:
            return _err(e)
        return {"ok": True}

    @r.post("/api/auto/reset")
    async def auto_reset(request: Request):
        try:
            auto.reset(float((await request.json()).get("capital") or 0))
        except (TypeError, ValueError) as e:
            return _err(e)
        return {"ok": True}

    # ---------- strategy engine ----------
    @r.get("/app/engine")
    def engine_page():
        return own_page("engine.html")

    @r.get("/api/engine")
    def engine_state():
        return JSONResponse(engine.state(), headers={"Cache-Control": "no-store"})

    @r.post("/api/engine/settings")
    async def engine_settings(request: Request):
        try:
            return {"ok": True, "settings": engine.update_settings(await request.json())}
        except (TypeError, ValueError) as e:
            return _err(e)

    @r.post("/api/engine/review")
    def engine_review():
        if not engine.scores:
            return _err("backtests haven't run yet")
        return {"ok": True, **engine.review("manual review")}

    @r.post("/api/engine/rebuild")
    def engine_rebuild():
        if engine.busy["backtest"]:
            return _err("backtests are already running")
        engine.scored_version = -1
        return {"ok": True}

    @r.post("/api/engine/update")
    def engine_update():
        if engine.busy["update"]:
            return _err("a data update is already running")
        if not engine.feed.token:
            return _err("no Upstox token: add it in Settings")
        engine._update_try = 0.0
        return {"ok": True}

    @r.post("/api/engine/reset")
    async def engine_reset(request: Request):
        try:
            engine.reset(float((await request.json()).get("capital") or 0))
        except (TypeError, ValueError) as e:
            return _err(e)
        return {"ok": True}

    # ---------- market x-ray ----------
    @r.get("/app/xray")
    def xray_page():
        return own_page("xray.html")

    @r.get("/api/xray")
    def xray_api():
        from .xray import build
        return JSONResponse(build(svc), headers={"Cache-Control": "no-store"})

    @r.get("/web/{name}")
    def web_file(name: str):
        f = WEB / name
        if not f.is_file() or f.suffix not in (".js", ".css"):
            raise HTTPException(404)
        return FileResponse(f, headers={"Cache-Control": "no-cache"})

    @r.get("/api/state")
    def state():
        return JSONResponse(svc.public_state(), headers={"Cache-Control": "no-store"})

    @r.get("/api/events")
    async def events(request: Request):
        async def gen():
            last = None
            yield f"event: state\ndata: {json.dumps(svc.live_state())}\n\n"
            while not await request.is_disconnected():
                await asyncio.sleep(2)
                st = svc.live_state()
                key = (st["lastPollAt"], st["broker"]["lastTickAt"])
                if key != last:
                    last = key
                    yield f"event: state\ndata: {json.dumps(st)}\n\n"
                else:
                    yield ": keep-alive\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache, no-transform", "Connection": "keep-alive"})

    @r.post("/api/poll")
    def poll():
        res = svc.run_poll()
        return {"ok": True, **res, "state": svc.public_state()}

    @r.post("/api/settings")
    async def settings(request: Request):
        try:
            cfg = svc.update_config(await request.json() or {})
        except ValueError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        return {"ok": True, "config": cfg}

    @r.get("/api/upstox/status")
    def upstox_status():
        return {"ok": True, "status": svc.broker_status()}

    @r.post("/api/provider")
    def provider():
        return {"ok": True, "provider": "upstox", "state": svc.public_state()}

    @r.post("/api/upstox/token")
    async def upstox_token(request: Request):
        """Verify a pasted token with one quote request, then save it to .env and use it now."""
        import base64, re, time as _t
        import httpx
        body = await request.json()
        tok = str(body.get("token") or "").strip().removeprefix("Bearer ").strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]{20,}", tok):
            return JSONResponse({"ok": False, "error": "That does not look like an Upstox token."}, status_code=400)
        try:
            rq = httpx.get("https://api.upstox.com/v2/market-quote/ltp",
                           params={"instrument_key": "NSE_INDEX|Nifty 50"},
                           headers={"Accept": "application/json", "Authorization": f"Bearer {tok}"}, timeout=15)
        except Exception as e:
            return JSONResponse({"ok": False, "error": f"Could not reach Upstox: {e}"}, status_code=502)
        if rq.status_code != 200:
            return JSONResponse({"ok": False, "error": f"Upstox rejected the token (HTTP {rq.status_code})."}, status_code=400)
        env = Path(__file__).resolve().parent.parent.parent / ".env"
        lines = env.read_text().splitlines() if env.exists() else []
        lines = [ln for ln in lines if not ln.startswith("UPSTOX_ACCESS_TOKEN=")] + [f"UPSTOX_ACCESS_TOKEN={tok}"]
        env.write_text("\n".join(lines) + "\n")
        env.chmod(0o600)
        svc.provider.set_token(tok)
        days = None
        try:
            claims = json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "=="))
            days = max(0, int((claims["exp"] - _t.time()) // 86400))
        except Exception:
            pass
        return {"ok": True, "status": {**svc.broker_status(), "connected": True, "expiresInDays": days}}

    @r.post("/api/upstox/config")
    @r.post("/api/upstox/disconnect")
    @r.get("/api/zerodha/status")
    @r.post("/api/zerodha/config")
    @r.post("/api/zerodha/login")
    @r.post("/api/zerodha/token")
    @r.post("/api/zerodha/disconnect")
    def not_here():
        return JSONResponse({"ok": False, "error": "Set UPSTOX_ACCESS_TOKEN in Edgeline's .env and restart; "
                                                    "Zerodha MCP is not part of this port."}, status_code=400)

    @r.get("/api/edge-report")
    def edge_report(days: int = 30):
        if edge is None:
            raise HTTPException(404)
        return edge.report(days)

    @r.get("/api/edge/ob-rules")
    def ob_rules():
        if edge is None:
            return {"ok": False, "error": "No rule trend yet"}
        return edge.ob_rules()

    return r
