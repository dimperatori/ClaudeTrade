# Trading App — Project Brief

## What this is
A semi-automatic day trading app for US equities.
Broker: E*TRADE (API connected, Python).
Goal: progress from human-assisted to fully automated.

## Developer profile
- Intermediate trader (1-3 years), Python in PyCharm/Antigravity on macOS
- Budget: see TRADING_BUDGET in .env (currently $8,000)
- Style: 1 stock at a time, day trading only, all positions closed EOD
- LLM preference: Claude Opus for analysis, Claude Sonnet for live trading

## Architecture (4 phases)
```
Phase 1 — Morning Scanner    (pre-market, picks top 5 candidates)
Phase 2 — Strategy Engine    (how to trade each candidate)
Phase 3 — Live Trading Loop  (execute, monitor, dynamic stops)
Phase 4 — Full Automation    (future)
```

## Money management rules (ALL driven by .env — never hardcode)
- Budget: cfg.budget (default $8,000)
- Max risk per trade: cfg.max_risk_pct = 1% → cfg.max_loss_per_trade = $80
- Max position size: cfg.max_position_pct = 25% → cfg.max_position_usd = $2,000
- Max simultaneous positions: cfg.max_positions = 1
- Dynamic stops:
  - Initial stop: -$80 (1% budget) → hard exit
  - Breakeven: move stop to entry when up +$40 (0.5%)
  - Trailing: trail at 50% of gain when up +$80 (1%)
- Daily loss warnings (warn only — user always decides):
  - Yellow: cfg.warn_yellow_usd = -$160 (2%)
  - Orange: cfg.warn_orange_usd = -$240 (3%)
  - Red:    cfg.warn_red_usd    = -$400 (5%)
- Hard EOD close: 15:45 ET soft start, 15:55 ET force market order

## Morning scanner (runs 07:00–09:30 ET)
### Phase 1 — Hard filters (eliminate fast):
- Price: $1.00–$40.00 (fits $2,000 max position)
- Avg daily volume > 500,000
- Pre-market volume > 50,000
- Bid/ask spread < $0.05
- Relative volume (RVOL) > 1.5x 30-day average
- Exclude: earnings day, gap up >40%, gap down >30%

### Phase 2 — Scoring engine (0–100 points):
- Volume strength:  25 pts (RVOL, pre-market volume)
- Price setup:      20 pts (gap quality, VWAP position, key levels)
- Catalyst quality: 20 pts (news type: earnings/FDA/merger/technical)
- Risk/reward:      20 pts (min 1.5:1, ideal 3:1+)
- Momentum:         15 pts (EMA stack alignment, RSI zone)

### Phase 3 — Claude analysis:
- Web search for news/catalyst per ticker
- Assign catalyst score
- Check broader market context (SPY direction, sector ETF)
- Flag red flags (dilution, reverse splits, halt history)
- Output ranked top 5 with entry zone, stop, target

### Output format per candidate:
```
#1  TICKER  $X.XX  Score: 87/100
    Catalyst : [description]
    Setup    : [description]
    RVOL     : Xx average
    Entry    : $X.XX – $X.XX
    Stop     : $X.XX  (-$80 max loss = NNN shares)
    Target   : $X.XX  (X:1 risk/reward)
    ⚠️  Watch : [key level or risk]
```

## Technical indicators used
- VWAP (Volume Weighted Average Price) — intraday bias
- EMA 9, 20, 50 — trend and momentum
- RSI 14 — overbought/oversold
- RVOL — relative volume vs 30-day average at same time of day
- ATR 14 — volatility for stop sizing
- Candlestick patterns — entry confirmation

## LLM usage
- Morning analysis:  claude-opus-4-20250514  (smarter, no latency pressure)
- Live monitoring:   claude-sonnet-4-20250514 (fast, low latency)
- Max tokens live:   500 (keep latency low)
- Max tokens analysis: 2000
- All model names and keys stored in .env / config.py

## Tech stack
- Python 3.11+, macOS
- E*TRADE API via pyetrade (sandbox first, then live)
- Streamlit for dashboard
- SQLite for trade logging
- python-dotenv for config
- ta library for technical indicators
- schedule for job scheduling
- rich for terminal output
- pytz for ET timezone handling
- twilio for optional SMS alerts

## Project file structure
```
trading_app/
├── CLAUDE.md                    ← this file
├── .env                         ← your secrets (never commit)
├── .env.example                 ← template (commit this)
├── config.py                    ← central config, loads .env
├── requirements.txt
├── main.py                      ← orchestrator, entry point
├── scanner/
│   ├── __init__.py
│   ├── filters.py               ← Phase 1: hard universe filters
│   ├── scoring.py               ← Phase 2: scoring engine (0-100)
│   └── claude_analysis.py       ← Phase 3: Claude news + catalyst
├── trading/
│   ├── __init__.py
│   ├── etrade_client.py         ← E*TRADE API wrapper
│   ├── money_manager.py         ← position sizing, stop logic, P&L
│   ├── trade_monitor.py         ← live loop, dynamic stops, EOD close
│   └── order_manager.py         ← place, cancel, modify orders
├── strategy/
│   ├── __init__.py
│   ├── signals.py               ← VWAP, EMA, RSI, RVOL calculations
│   └── patterns.py              ← candlestick pattern detection
├── dashboard/
│   ├── __init__.py
│   └── app.py                   ← Streamlit UI
├── data/
│   ├── __init__.py
│   └── store.py                 ← SQLite trade log and daily P&L
├── notifications/
│   ├── __init__.py
│   └── alerts.py                ← desktop + SMS alerts
├── utils/
│   ├── __init__.py
│   ├── logger.py                ← logging setup
│   └── market_hours.py          ← market open/close, ET timezone
└── tests/
    ├── __init__.py
    ├── test_config.py
    ├── test_money_manager.py
    ├── test_filters.py
    └── test_etrade_client.py
```

## Files already built
- config.py         — central config, loads .env, position sizer
- .env.example      — all environment variables documented
- convert_to_md.py  — converts trading books PDF/EPUB to markdown

## Build order
1. etrade_client.py     — E*TRADE API wrapper (quotes, L2, orders)
2. scanner/filters.py   — Phase 1 hard filters
3. scanner/scoring.py   — Phase 2 scoring engine
4. scanner/claude_analysis.py — Phase 3 Claude news analysis
5. trading/money_manager.py   — position sizing, stop logic, daily P&L
6. trading/trade_monitor.py   — live loop, dynamic stops, EOD close
7. dashboard/app.py           — Streamlit UI
8. main.py                    — orchestrator

## Daily workflow timeline (ET)
```
07:00  Pre-market scanner starts (scanner/filters.py)
09:15  Finalize watchlist, Claude analysis (scanner/claude_analysis.py)
09:25  Display top 5 in dashboard (dashboard/app.py)
09:30  Market opens — monitor for entry signals
       Live monitoring loop (trading/trade_monitor.py)
15:45  Begin soft EOD close
15:55  Force close all positions (market orders)
16:00  Generate daily P&L report (data/store.py)
```

## Coding standards
- Type hints on ALL functions
- Docstrings on ALL classes and public methods
- All financial values from cfg (config.py) — NEVER hardcode numbers
- Sandbox mode by default (cfg.is_sandbox) — never touch live without flag
- Logging via Python logging module, level from cfg.log_level
- Use rich library for terminal output where appropriate
- Every module must be independently testable

## Key config values (from cfg object — see config.py)
```python
cfg.budget                # 8000.0
cfg.max_loss_per_trade    # 80.0
cfg.max_position_usd      # 2000.0
cfg.max_positions         # 1
cfg.warn_yellow_usd       # 160.0
cfg.warn_orange_usd       # 240.0
cfg.warn_red_usd          # 400.0
cfg.is_sandbox            # True (default)
cfg.llm_analysis_model    # claude-opus-4-20250514
cfg.llm_realtime_model    # claude-sonnet-4-20250514
cfg.etrade_consumer_key   # from .env
cfg.etrade_consumer_secret # from .env
cfg.etrade_account_id     # from .env
cfg.position_size(entry, stop)  # returns dict with shares, cost, risk
```

## Important warnings
- NEVER place live orders without explicit cfg.is_sandbox == False check
- NEVER hardcode API keys, budgets, or thresholds
- ALWAYS close all positions before 15:55 ET
- ALWAYS log every trade action to SQLite via data/store.py
- The 1% risk rule is sacred — never size a position larger than cfg.max_loss_per_trade allows
