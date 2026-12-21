"""Order Block Terminal server: the terminal pages and APIs, fed by Upstox.

Run:  .venv/bin/uvicorn app.main:app --port 8000
Pages: /app/orderblock (terminal), /app/stock/SYMBOL (chart), /app/xray, /app/journal, /app/paper,
/app/auto,
/app/engine, /app/edge, /app/settings
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI  # noqa: E402

from .engine.core import StrategyEngine  # noqa: E402
from .terminal.autotrade import AutoTrader  # noqa: E402
from .terminal.edge import EdgeService  # noqa: E402
from .terminal.journal import Journal  # noqa: E402
from .terminal.paper import PaperBroker  # noqa: E402
from .terminal.routes import make_router  # noqa: E402
from .terminal.service import TerminalService  # noqa: E402
from .upstox import UpstoxFeed  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)

feed = UpstoxFeed()
edge_svc = EdgeService(feed)
terminal = TerminalService(feed, edge_svc)
journal = Journal()
paper = PaperBroker(feed, terminal, journal)
auto = AutoTrader(feed, terminal, journal)
edge_svc.listeners.append(auto.on_alert)
engine = StrategyEngine(feed, auto)
auto.engine = engine


@asynccontextmanager
async def lifespan(_: FastAPI):
    feed.start()
    terminal.start()
    paper.start()
    auto.start()
    engine.start()
    yield


app = FastAPI(title="Order Block Terminal", lifespan=lifespan)
app.include_router(make_router(terminal, edge_svc, journal, paper, auto, engine))
