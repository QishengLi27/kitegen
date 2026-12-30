"""Paper-trading endpoints for the kitegen stock analyst demo."""

from __future__ import annotations

from fastapi import APIRouter, Request

router = APIRouter()

# -- Paper trading endpoints ------------------------------------------------


@router.get("/paper")
async def get_paper_account():
    """Paper account summary: equity curve, positions, recent trades."""
    from examples.stock_assistant.paper import PaperAccount, load_config

    account = PaperAccount.load()
    return {
        "cash": round(account.cash, 2),
        "positions": [
            {
                "symbol": p.symbol,
                "shares": p.shares,
                "cost_basis": p.cost_basis,
                "buy_date": p.buy_date,
            }
            for p in account.positions.values()
        ],
        "snapshots": account.snapshots[-100:],
        "trades": [t.__dict__ for t in account.trades[-50:]],
        "config": load_config().__dict__,
    }


@router.post("/paper/tick")
async def run_paper_tick(force: bool = False):
    """Manually trigger one paper trading tick (also runs on the schedule).

    With ?force=1, trading-hours restrictions are bypassed (for testing).
    """
    from examples.stock_assistant.paper_engine import paper_tick

    try:
        summary = await paper_tick(force=force)
        return summary
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.post("/paper/config")
async def update_paper_config(request: Request):
    """Update the paper trading config. Takes effect next tick.

    risk_mode may be sent alone; when it changes, the derived rule params
    (max_position_pct, stop_loss_pct) adopt the mode's recommended profile
    unless the request provides them explicitly.
    """
    from examples.stock_assistant.paper import load_config, save_config, update_config_from_dict

    data = await request.json()
    current = load_config()
    try:
        updated = update_config_from_dict(current, data)
    except (ValueError, TypeError) as e:
        return {"status": "error", "message": str(e)}

    # Validate ranges -- a bad config (interval=0, pct>1, negative capital)
    # would busy-loop the worker or break the money math
    errors = []
    if updated.initial_capital <= 0:
        errors.append("initial_capital must be positive")
    if updated.check_interval_min < 1:
        errors.append("check_interval_min must be >= 1")
    if not (0 < updated.max_position_pct <= 1):
        errors.append("max_position_pct must be in (0, 1]")
    if not (0 < updated.stop_loss_pct <= 1):
        errors.append("stop_loss_pct must be in (0, 1]")
    if not (0 <= updated.fee_rate < 0.1):
        errors.append("fee_rate must be in [0, 0.1)")
    if errors:
        return {"status": "error", "message": "; ".join(errors)}

    save_config(updated)
    return {"status": "ok", "config": updated.__dict__}


@router.post("/paper/reset")
async def reset_paper_account():
    """Reset the paper account to the configured initial capital."""
    from examples.stock_assistant.paper import PaperAccount

    account = PaperAccount.load()
    account.reset()
    return {"status": "ok"}


# -- Human-in-the-loop approvals ----------------------------------------------
# When config.require_approval is on, agent decisions park in a pending
# record until a human resolves them here. Stop-loss sweeps never wait.


@router.get("/paper/pending")
async def get_pending_approval():
    """The pending decision set awaiting human approval, or null."""
    from dataclasses import asdict

    from examples.stock_assistant.paper_approvals import load_pending

    pending = load_pending()
    return {"pending": asdict(pending) if pending is not None else None}


@router.post("/paper/approve")
async def approve_pending(request: Request):
    """Execute approved pending decisions at fresh prices.

    Body may be empty (approve all) or ``{"decisions": [index, ...]}`` to
    approve a subset; unlisted decisions are treated as rejected.
    """
    from examples.stock_assistant.paper_engine import resolve_pending

    body = await request.body()
    indices = None
    if body:
        data = await request.json()
        indices = data.get("decisions")
        if indices is not None and not isinstance(indices, list):
            return {"status": "error", "message": "decisions must be a list of indices"}
    return await resolve_pending(indices)


@router.post("/paper/reject")
async def reject_pending():
    """Discard the pending decision set without touching the account."""
    from examples.stock_assistant.paper_approvals import clear_pending, load_pending

    if load_pending() is None:
        return {"status": "no_pending"}
    clear_pending()
    return {"status": "rejected"}
