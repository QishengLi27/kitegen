"""Rule enforcement for the paper trader.

Every agent decision is untrusted LLM output: position caps, cash limits,
per-market trading hours, and the forced stop-loss sweep live here so the
agent can never violate hard constraints.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from examples.stock_assistant.paper import PaperAccount


@dataclass
class _TradeContext:
    """Everything a decision needs for rule enforcement.

    ``tradable`` is injected by the engine so the rules stay pure: no
    ambient wall-clock lookups inside enforcement, and tests control a
    single seam (``paper_engine.is_symbol_tradable``).
    """

    account: PaperAccount
    config: object
    prices: dict[str, float]
    equity: float
    today: date
    tradable: Callable[[str], tuple[bool, str]]


def _apply_decision(d, tctx: _TradeContext):
    """Validate one untrusted LLM decision and execute it.

    Returns ``(trade, None)`` on execution, ``(None, blocked_entry)`` when a
    rule blocks it, or ``(None, None)`` for a hold.
    """
    try:
        # TradeDecision is a typed object (pydantic/dataclass) -- attribute access
        symbol = str(d.symbol).upper().strip()
        action = str(d.action).lower()
        shares = int(d.shares or 0)
        reason = (d.reason or "").strip()[:200] or "agent decision"
    except (AttributeError, TypeError, ValueError) as e:
        return None, {"symbol": "?", "reason": f"malformed decision: {e}"}

    price = tctx.prices.get(symbol)
    if price is None or price <= 0:
        return None, {"symbol": symbol, "reason": f"invalid price {price}"}

    # Per-market trading hours: an A-share can't trade during US hours
    # even though the global tick gate saw "some market open"
    tradable, why_not = tctx.tradable(symbol)
    if not tradable:
        return None, {"symbol": symbol, "reason": why_not}

    try:
        if action == "buy":
            return _apply_buy(symbol, shares, price, reason, tctx)
        if action == "sell":
            trade = tctx.account.sell(
                symbol,
                shares,
                price,
                reason,
                tctx.config.fee_rate,
                t_plus_1=tctx.config.t_plus_1,
                today=tctx.today,
            )
            return trade, None
        return None, None  # hold
    except ValueError as e:
        return None, {"symbol": symbol, "reason": str(e)}


def _apply_buy(symbol: str, shares: int, price: float, reason: str, tctx: _TradeContext):
    """Enforce position cap and cash limit, then buy (or report the block)."""
    if shares <= 0:
        return None, {"symbol": symbol, "reason": "invalid share count"}

    # Position cap: value after buy <= max_position_pct * equity
    cap_value = tctx.config.max_position_pct * tctx.equity
    current_value = (
        tctx.account.positions[symbol].shares * price if symbol in tctx.account.positions else 0.0
    )
    affordable = int(tctx.account.cash / (price * (1 + tctx.config.fee_rate)))
    shares = min(shares, affordable)
    allowed = int((cap_value - current_value) / price)
    shares = min(shares, allowed)
    if shares <= 0:
        return None, {
            "symbol": symbol,
            "reason": f"position cap {tctx.config.max_position_pct:.0%} or cash limit",
        }
    return tctx.account.buy(symbol, shares, price, reason, tctx.config.fee_rate), None


def _forced_stop_losses(tctx: _TradeContext, executed: list, blocked: list[dict]) -> None:
    """Sell positions that breached their stop-loss (agent-independent).

    A stop can only execute when the symbol's own market is open -- a 2 AM
    forced sell of an A-share is not possible in reality, so it's skipped
    and remains armed for the next session.
    """
    for symbol, pos in list(tctx.account.positions.items()):
        price = tctx.prices.get(symbol)
        if price is None:
            continue

        tradable, _ = tctx.tradable(symbol)
        if not tradable:
            continue  # market closed -- the stop stays armed

        if price <= pos.cost_basis * (1 - tctx.config.stop_loss_pct):
            try:
                trade = tctx.account.sell(
                    symbol,
                    0,
                    price,
                    f"forced stop-loss: price {price} below "
                    f"{pos.cost_basis * (1 - tctx.config.stop_loss_pct):.2f}",
                    tctx.config.fee_rate,
                    t_plus_1=tctx.config.t_plus_1,
                    today=tctx.today,
                )
                executed.append(trade)
            except ValueError as e:
                blocked.append({"symbol": symbol, "reason": f"forced stop blocked: {e}"})
