"""Personal Stock Analyst -- kitegen demo.

The agent reads your portfolio, fetches price/fundamental/technical data,
and gives trading suggestions for the coming days and weeks.

Setup:
    cp examples/stock_assistant/.env.example demo/.env   # add your API keys
    pip install -r examples/stock_assistant/requirements.txt

Run:
    PYTHONPATH=. python -m uvicorn demo.backend:app --port 8000
"""

# Load .env before anything else
from pathlib import Path as _Path

try:
    from dotenv import load_dotenv as _load_dotenv

    _env = _Path(__file__).parent / ".env"
    if _env.exists():
        _load_dotenv(_env)
except ImportError:
    pass

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from examples.stock_assistant.agents import llm_tracker
from examples.stock_assistant.chat import _chat_event_stream  # noqa: F401 — compat re-export
from examples.stock_assistant.chat import router as chat_router

# Market monitoring
from examples.stock_assistant.monitor import DATA_DIR, _save_json, load_alerts, start_monitor
from examples.stock_assistant.paper_routes import router as paper_router
from examples.stock_assistant.paper_routes import update_paper_config  # noqa: F401
from examples.stock_assistant.portfolio import (
    Position,
    ensure_sample_portfolio,
    load_portfolio,
    save_portfolio,
)
from examples.stock_assistant.session_store import (
    Session,  # noqa: F401
    _autosave_usage,
)

# Enable kitegen debug logs
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(message)s",
    datefmt="%H:%M:%S",
)
logging.getLogger("kitegen").setLevel(logging.DEBUG)

# Ensure a sample portfolio exists for first-time users
ensure_sample_portfolio("default")

# -- FastAPI ---------------------------------------------------------------


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Start background workers (alerts, briefing, paper trader); cancel on shutdown."""
    tasks = [
        asyncio.create_task(start_monitor()),
        asyncio.create_task(_autosave_usage()),
    ]
    try:
        from examples.stock_assistant.paper_engine import start_paper_trader

        tasks.append(asyncio.create_task(start_paper_trader()))
    except Exception:
        logging.getLogger("kitegen").exception("[paper] failed to start paper trader")
    yield
    for task in tasks:
        task.cancel()


app = FastAPI(title="Personal Stock Analyst", version="0.4.0", lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:3000"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(chat_router)
app.include_router(paper_router)


# -- Alerts endpoints ------------------------------------------------------


@app.get("/alerts")
async def get_alerts():
    """Recent alerts, unacknowledged first."""
    alerts = load_alerts()
    unacked = sorted(
        (a for a in alerts if not a.get("acknowledged")),
        key=lambda a: a.get("timestamp", ""),
        reverse=True,
    )
    acked = [a for a in alerts if a.get("acknowledged")]
    return {"alerts": unacked + acked}


@app.post("/alerts/{alert_id}/ack")
async def ack_alert(alert_id: str):
    """Acknowledge (mark read) one alert."""
    alerts = load_alerts()
    for alert in alerts:
        if alert.get("id") == alert_id:
            alert["acknowledged"] = True
            break
    _save_json(DATA_DIR / "alerts.json", alerts)
    return {"status": "ok"}


@app.get("/usage")
async def get_usage():
    """Aggregate LLM token usage and cost across the whole pipeline."""
    summary = llm_tracker.summary()
    return {
        **summary,
        "calls": len(llm_tracker._records),
    }


@app.get("/briefing")
async def get_latest_briefing():
    """Return the latest market briefing (full content)."""
    alerts = load_alerts()
    for alert in alerts:
        if alert.get("kind") == "briefing":
            return alert
    return {"status": "not_found"}


@app.post("/briefing")
async def trigger_briefing(force: bool = False):
    """Generate a market briefing on demand (shared with the scheduled job).

    Returns the existing briefing if already generated today; ?force=1 regenerates.
    """
    from examples.stock_assistant.monitor import generate_briefing

    try:
        alert = await generate_briefing(force=force)
        if alert is None:
            # Already generated -- return today's existing briefing
            for existing in load_alerts():
                if existing.get("kind") == "briefing":
                    return {
                        "status": "already_generated",
                        "id": existing["id"],
                        "message": existing["message"],
                    }
            return {"status": "not_found"}
        return {"status": "ok", "id": alert.id, "message": alert.message}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.get("/health")
async def health():
    return {"status": "ok"}


# -- Portfolio endpoints ---------------------------------------------------


@app.get("/portfolio")
async def get_portfolio():
    """Return the current portfolio with live prices."""
    from examples.stock_assistant.monitor import _fetch_all  # parallel + per-symbol timeout

    portfolio = load_portfolio("default")
    fetched = _fetch_all(list(portfolio.positions.keys()))
    prices = {symbol: (data["price"] if data else 0.0) for symbol, data in fetched.items()}

    pnls = portfolio.all_pnl(prices)
    return {
        "cash": portfolio.cash,
        "equity": portfolio.equity(prices),
        "positions": [
            {
                "symbol": symbol,
                "shares": p.shares,
                "cost_basis": p.cost_basis,
                "current_price": prices.get(symbol, 0),
                "stop_loss": p.stop_loss,
                "take_profit": p.take_profit,
                **pnls.get(symbol, {}),
            }
            for symbol, p in portfolio.positions.items()
        ],
    }


@app.post("/portfolio/positions")
async def add_position(request: Request):
    """Add or update a position. Body: {symbol, shares, cost_basis}."""
    data = await request.json()
    symbol = str(data.get("symbol", "")).upper().strip()
    shares = float(data.get("shares", 0))
    cost_basis = float(data.get("cost_basis", 0))
    stop_loss = data.get("stop_loss")
    take_profit = data.get("take_profit")

    if not symbol or shares <= 0 or cost_basis <= 0:
        return {"status": "error", "message": "Invalid position data"}

    portfolio = load_portfolio("default")
    portfolio.positions[symbol] = Position(
        symbol=symbol,
        shares=shares,
        cost_basis=cost_basis,
        stop_loss=float(stop_loss) if stop_loss not in (None, "") else None,
        take_profit=float(take_profit) if take_profit not in (None, "") else None,
    )
    save_portfolio(portfolio, "default")
    return {"status": "ok", "symbol": symbol}


@app.delete("/portfolio/positions/{symbol}")
async def remove_position(symbol: str):
    """Remove a position from the portfolio."""
    portfolio = load_portfolio("default")
    if symbol in portfolio.positions:
        del portfolio.positions[symbol]
        save_portfolio(portfolio, "default")
    return {"status": "ok"}


# Static files are served by Nginx via docker-compose; the backend no longer
# mounts /static. Keep this section empty so the commented block below stays
# available for local development without the StaticFiles import.
# To re-enable backend static serving, add back:
#   from fastapi.staticfiles import StaticFiles
# and uncomment the following lines.
# static_dir = _os.path.join(_os.path.dirname(__file__), "static")
# if _os.path.isdir(static_dir):
#     app.mount("/static", StaticFiles(directory=static_dir, html=True), name="static")
