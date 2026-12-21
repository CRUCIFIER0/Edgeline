# Edgeline

Find out whether a strategy really has an edge before you trade it.

Edgeline is a local, personal-use terminal for NSE F&O stocks, fed by your Upstox account: a live
funnel of the stocks with the strongest order flow and their order blocks, a stock chart page with
the day's order blocks and reference trade levels, a trade journal, paper trading, and a strategy
engine that backtests, scores and paper-trades candidate strategies.

> **Disclaimer:** an educational, personal project. Everything here is paper trading; nothing places
> real orders, and nothing is investment advice. Backtest and research numbers are historical
> simulations with assumed costs and can be wrong. No market data is included: the app downloads it
> with your own Upstox token, for your own use (Upstox's terms don't allow redistributing it).

## Run

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env        # then put your Upstox token in it (or save it later in Settings)
.venv/bin/uvicorn app.main:app --port 8000
```

Open http://localhost:8000. The first start of a day downloads each stock's 1-minute candles
(about 2 minutes); restarts the same day use `data/upstox-day-cache.json` and make no history calls.

## Pages

- **`/app/orderblock` — Terminal**: every F&O stock's path since 9:15, the bullish/bearish funnel,
  volume-at-price tiles and tickets, 5 order-flow checks, futures OI build-up. Click a stock for its chart.
- **`/app/stock/SYMBOL` — Chart**: the session's candles (1/3/5/15 min) with every order block,
  the suggested zone, entry / stop / targets, position size, and the setup checked against the
  backtested rules. ⌘/Ctrl+click on a stock in the terminal opens Upstox instead.
- **`/app/xray` — Market X-Ray**: market tone in one line, Nifty / Bank Nifty with their first
  15 minutes, breadth through the day, sectors, opening gaps (holding / fading / filled), 15-minute
  range breaks, futures OI build-up, the setups the alerts would fire on, movers and turnover.
- **`/app/journal` — Trade Journal**: log trades (or "Log this trade" on a chart page); each saves a
  snapshot of the setup (flow, order block, backtested rules). Live P&L on open trades, then win
  rate, P&L, R and "what works for you" grouped by the setup at entry. Stored in `data/journal.db`.
- **`/app/paper` — Paper Trading**: simulated intraday orders on live prices (no real money):
  market or limit entries with a stop and target, fills checked every second against the live
  price, stop-before-target, auto square-off at 15:20, estimated charges, 5× intraday margin on a
  paper account you can reset. "Paper trade this setup" on a chart page opens a prefilled ticket.
  Finished paper trades go to the journal tagged "paper" (filter All / Real / Paper there).
- **`/app/auto` — Auto Paper**: an automatic paper account with two modes.
  - **Follow the strategy engine:** it copies the picked strategy's paper book at live prices, scaled to
    its own equity, and holds overnight when the strategy does.
  - **Order-block suggestions:** every suggested trade (🎯 in-zone and ⚡ approaching alerts) is paper
    traded automatically in its own account: a limit at the block's edge, stop at the invalidation,
    target at your R multiple, sized from risk per trade. Rules (on/off, max open, trades per day,
    daily loss stop, no new trades after, cancel unfilled, skip caution setups, optional breakeven and
    trailing stop).
  - Both modes keep a robot log of what was done and why, and closed trades go to the journal tagged
    "paper auto".
- **`/app/engine` — Strategy Engine**: keeps a set of candidate strategies, intraday and swing, under test:
  - **12-1 momentum** (monthly, shares);
  - **RSI-2 pullbacks** (stock futures);
  - **55-day breakouts** with a 3-ATR trailing stop (stock futures);
  - **NIFTY noise-area momentum** (intraday, index futures);
  - **Top/bottom-10 movers** (intraday, stock futures): the same band rule on the day's 10 strongest and
    10 weakest F&O stocks, ranked live at each check. It's tracked for comparison; research found it
    loses about 0.07% a trade after costs;
  - the order-block setup, judged on Auto Paper's live results.

  How it works:
  - **Backtests:** each strategy is backtested on up to 10 years of Upstox data, re-run after every
    close, with the same costs its live paper book pays.
  - **Score:** the yearly edge over its benchmark (an equal-weight F&O basket or NIFTY) at the chosen
    confidence, the "cautious alpha".
  - **Pick:** the engine follows the highest score above zero, or holds cash if none qualifies.
    Picks are reviewed monthly, with a switch margin.
  - **Live books:** every strategy also trades its own live paper book.
- **`/app/edge` — Edge**: week-by-week results of each order-block rule (90-day backtest on 3-minute
  candles, rebuilt after each close) and how live alerts did.
- **`/app/settings` — Settings**: Upstox token and terminal rules.

## Data

Upstox is free with an account. Generate an **Analytics Token** (read-only, valid for a year) at
https://account.upstox.com/developer/apps → Analytics, and set `UPSTOX_ACCESS_TOKEN` in `.env`.
During market hours the live data comes over Upstox's WebSocket feed (one connection, ~650
stocks and futures in "full" mode; Upstox allows 2 connections and 2,000 instruments). If the
socket drops it reconnects after 45 s, 90 s, 180 s, then every 5 min, and quotes are polled over
REST every 5 s until it is back. The terminal's header shows WS LIVE while ticks are flowing. Data from your account is for
your own use; showing it to others needs an exchange licence, and selling signals needs SEBI
registration.

## Code

- `app/upstox.py` — Upstox feed: F&O list, session 1-minute candles, WebSocket ticks (REST quotes
  as fallback), futures OI.
- `app/proto/` — Upstox's Market Data Feed V3 message format and its generated Python decoder.
- `app/terminal/engine.py` — analytics engine: flow checks and strength, order blocks, ranking,
  lane paths, tape flow, OI build-up, aggressor split, market hours.
- `app/terminal/service.py` — poll cycle and `/api/ob/live/snapshot`; stock chart data.
- `app/terminal/edge.py` — alerts (`data/alerts.db`), alert outcomes, edge report, rule-trend backtest.
- `app/terminal/journal.py`, `app/terminal/xray.py`, `app/terminal/paper.py` — trade journal, Market
  X-Ray, paper broker (`data/paper.db`); `app/terminal/autotrade.py` — auto paper trader
  (`data/auto-paper.db`), following the strategy engine or each new alert.
- `app/engine/` — strategy engine:
  - `data.py`: daily history, NIFTY 3-minute bars and compact per-stock 3-minute rows in `data/engine/`,
    topped up after each close;
  - `book.py`: paper books and the cost model;
  - `strategies.py`: the candidates, each with its backtest and live rules;
  - `core.py`: scoring, selection and the loop, stored in `data/engine.db`.
- `app/terminal/routes.py` — pages, bundles and API routes, plus two small CSS fixes for the phone layout.
- `frontend/` — the terminal's pages, client scripts and styles.
- `web/` — the chart, journal, X-Ray and paper trading pages, the click hook that opens charts, and the extra
  side-rail links.
- `research/` — offline strategy research: a year of 3-minute candles (`fetch.py`), a conservative
  trade simulator (`lib.py`), strategy ideas (`strategies.py`) and runners; round 2 adds 10+ years of
  daily candles and 5 years of NIFTY/BANKNIFTY 3-minute bars (`fetch_more.py`), published intraday
  index ideas (`index_intraday.py`) and swing / daily ideas (`daily.py`). Results are in
  `research/RESULTS.md`.

Research only, not investment advice. A one-year backtest (`research/RESULTS.md`) shows the
order-block retest losing about 0.23R per trade after costs in every month, and none of the other
intraday ideas tested beat costs either; treat the zones as a map, not a signal.

## License

MIT, see [LICENSE](LICENSE). Parts of `frontend/` and `app/terminal/` are adapted from MIT-licensed
code by another author; their notice is in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
