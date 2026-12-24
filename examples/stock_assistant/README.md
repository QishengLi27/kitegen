# Stock Analyst Demo

A personal stock analyst built on kitegen — the framework's flagship example and primary test vehicle.

> ⚠️ This is an analysis and decision-support tool, **not financial advice** and not a brokerage.

## What it does

Ask questions about any stock (US / HK / China A-share, in Chinese or English). Each question runs a **3-agent pipeline**:

```
🔎 Research (market_researcher)  →  🎯 Strategy (trading_strategist)  →  💼 Advice (portfolio_analyst)
   price + fundamentals + techs      trading plan with levels            personalized to YOUR positions
```

Every answer follows a mandatory bidirectional structure: **exit scenario** (stop-loss / take-profit), **add-on scenario** (trigger conditions + computed position size), and **do-nothing zone**.

On top of chat:

| Feature | What it does |
|---------|-------------|
| **Portfolio** | Record positions in natural language ("I bought 2500 shares of 000725.SZ at 6.043"), persisted to `data/` |
| **Stop-loss / take-profit** | Set per-position levels via chat; the agent suggests levels from technicals |
| **Market monitor** | Background worker checks stops, take-profits, and ±5% daily moves |
| **Daily briefing** | Auto-generated after 08:50 each day (or on demand) — full portfolio table with signals |
| **Streaming UI** | Stage-by-stage progress, real markdown rendering, stop button, alerts panel |

## Setup

```bash
cd kitegen                      # repo root
python -m venv venv && source venv/bin/activate
pip install -e .                # the framework
pip install -r examples/stock_assistant/requirements.txt
cp examples/stock_assistant/.env.example examples/stock_assistant/.env  # add your API key + model
```

`.env` configuration:

```bash
LLM_API_KEY=sk-...                    # DeepSeek or any OpenAI-compatible key
LLM_API_BASE=https://api.deepseek.com
LLM_MODEL=deepseek-v4-flash           # query options: curl $LLM_API_BASE/models -H "Authorization: Bearer $LLM_API_KEY"

# Monitor (all optional)
MONITOR_INTERVAL=300                  # check every 5 min
MONITOR_MOVE_THRESHOLD=5              # daily-move alert %
MONITOR_BRIEFING_TIME=08:50           # briefing time
WEBHOOK_URL=...                       # alerts also POST here (DingTalk/Feishu/ServerChan/…)
```

## Run

```bash
# Terminal 1 — backend (FastAPI + monitor worker)
PYTHONPATH=. python -m uvicorn examples.stock_assistant.backend:app --port 8000

# Terminal 2 — frontend
cd examples/stock_assistant/frontend && npm install && npm run dev
# open http://localhost:5173
```

## Data sources

| Market | Source | Notes |
|--------|--------|-------|
| US | YahooQuery | falls back to Tencent (`usAAPL.OQ`) when Yahoo is unreachable |
| HK / A-share | Tencent free APIs | quotes + 260-day history + smartbox name search |
| Company names | Tencent smartbox | company names resolve to symbols (BOE Technology → 000725.SZ) |

Symbol resolution order: direct code → static name map → smartbox search.

## API

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/chat` | POST | Stream the 3-agent pipeline via SSE: `{"message": "...", "thread_id": "..."}` |
| `/portfolio` | GET | Positions with live prices and P&L |
| `/portfolio/positions` | POST | Add/update a position |
| `/portfolio/positions/{symbol}` | DELETE | Remove a position |
| `/alerts` | GET | Monitor alerts, unacknowledged first |
| `/alerts/{id}/ack` | POST | Acknowledge an alert |
| `/briefing` | GET | Latest briefing |
| `/briefing` | POST | Generate now (`?force=1` to regenerate) |
| `/reset` | POST | Reset a chat session's history |
| `/usage` | GET | Token/cost totals from the LLM tracker |
| `/paper` | GET | Paper-trading account: positions, equity curve, trades |
| `/paper/tick` | POST | Run one check-and-trade pass now (`{"force": true}` bypasses hours) |
| `/paper/config` | POST | Update paper-trading config (risk mode, intervals, caps) |
| `/paper/reset` | POST | Reset the paper account to initial capital |

## Project structure

```
examples/stock_assistant/
  agents.py      LLM setup + 3 agent factories (analyst/researcher/strategist)
  prompts.py     risk-mode instructions + mandatory advice structure
  pipeline.py    research → strategy → advice graph, per-mode cache
  portfolio_tools.py position-management @tools (record/remove/stop/target)
  tools.py       @tool facade: lookup, fundamentals, technicals, signals, sizing
  market_data.py quote/history fetching (Tencent/yahooquery, China-first)
  symbols.py     name/code resolution (static map + Tencent smartbox)
  indicators.py  RSI/MACD/ATR/Bollinger math + OHLC history
  risk.py        risk-mode profiles and per-request context
  portfolio.py   Portfolio/Position models, JSON persistence
  monitor.py     alert checks, dedup, daily briefing, kg.to_worker loop
  paper.py       paper-trading config/account/models (caps, T+1, stop-loss)
  paper_engine.py paper tick orchestration + background worker
  paper_research.py research digests for the decision prompt (shared cache)
  paper_rules.py rule enforcement: caps, cash limits, forced stop-loss
  cache.py       shared research-report cache (chat + paper trader)
  backend.py     app assembly + alerts/usage/briefing/portfolio endpoints
  chat.py        /chat SSE + /reset endpoints (APIRouter)
  paper_routes.py /paper/* endpoints (APIRouter)
  session_store.py chat sessions + usage persistence
  data/          personal portfolio + alerts (gitignored)
  frontend/      React app (Vite) — streaming chat, stage stepper, alerts panel
  static/        legacy static frontend (reference)
```

## Framework features exercised

- `Agent` with tool-calling loop (all three agents)
- `@tool` decorator with type-hint schema inference
- `Graph` composing agents as nodes, streaming with cancel, checkpoint merge semantics
- `stream_event()` for stage outputs, `to_worker()` for the monitor
- `interrupt()`/`resume()` available for human-in-the-loop nodes
