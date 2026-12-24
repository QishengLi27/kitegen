"""Portfolio-management @tools for the kitegen stock analyst demo.

Position CRUD and stop/target setters used by the portfolio analyst
agent. Persisted via portfolio.py's JSON store.
"""

from __future__ import annotations

import kitegen as kg
from examples.stock_assistant.portfolio import Position, load_portfolio
from examples.stock_assistant.tools import resolve_symbol


def _normalize_symbol(symbol: str) -> str:
    """Normalize a symbol to portfolio format (000725/BOE -> 000725.SZ)."""
    s = str(symbol).upper().strip()
    portfolio = load_portfolio("default")
    if s in portfolio.positions:
        return s
    return resolve_symbol(s) or s


def _get_position_summary(symbol: str, portfolio_id: str = "default") -> str:
    """Return a formatted summary of the user's position in a symbol."""
    sym = _normalize_symbol(symbol)
    portfolio = load_portfolio(portfolio_id)
    position = portfolio.positions.get(sym)
    if not position:
        return f"You do not currently hold a position in {symbol}."

    return (
        f"Your position in {sym}:\n"
        f"Shares: {position.shares}\n"
        f"Cost basis: {position.cost_basis}\n"
        f"Stop loss: {position.stop_loss}\n"
        f"Take profit: {position.take_profit}\n"
        f"Target allocation: {position.target_allocation * 100}%\n"
        f"Tags: {position.tags}"
    )


@kg.tool(domain="portfolio", cost="cheap")
def get_my_position(symbol: str) -> str:
    """Get the user's current position (shares, cost basis, targets) for a symbol.

    Use whenever the user asks about a stock they own.
    """
    return _get_position_summary(_normalize_symbol(symbol))


@kg.tool(domain="portfolio", cost="cheap")
def list_my_positions() -> str:
    """List all positions in the user's portfolio.

    Use for portfolio-level questions ('my positions', 'what do I own',
    'how is my portfolio doing'). For one stock's holding details
    (shares, cost basis, stop-loss), use get_my_position instead.
    """
    portfolio = load_portfolio("default")
    if not portfolio.positions:
        return "Your portfolio is currently empty."
    lines = ["Your portfolio:"]
    for symbol, pos in portfolio.positions.items():
        lines.append(f"- {symbol}: {pos.shares} shares @ {pos.cost_basis} cost basis")
    return "\n".join(lines)


@kg.tool(domain="portfolio", cost="cheap", side_effect=True)
def record_position(symbol: str, shares: float, cost_basis: float) -> str:
    """Record or update the user's stock position.

    Call this IMMEDIATELY when the user says they bought, hold, or own shares.
    Do NOT wait for further instructions.

    Examples:
        "I bought 100 AAPL at $180" -> record_position("AAPL", 100, 180)
        "I hold 50 shares of 600519.SS at 1600 cost" -> record_position("600519.SS", 50, 1600)
        "Bought 200 shares of Tencent 0700.HK at 375" -> record_position("0700.HK", 200, 375)
    """
    from examples.stock_assistant.portfolio import load_portfolio, save_portfolio

    symbol = _normalize_symbol(symbol)
    if shares <= 0 or cost_basis <= 0:
        return "Shares and cost basis must be positive numbers."

    portfolio = load_portfolio("default")
    portfolio.positions[symbol] = Position(
        symbol=symbol,
        shares=float(shares),
        cost_basis=float(cost_basis),
    )
    save_portfolio(portfolio, "default")
    return f"Recorded: {shares} shares of {symbol} at cost basis {cost_basis}."


@kg.tool(domain="portfolio", cost="cheap", side_effect=True)
def remove_position(symbol: str) -> str:
    """Remove a symbol from the user's portfolio. Use when they sold out.

    Examples:
        "I sold all my AAPL" -> remove_position("AAPL")
        "Sold out of NVDA" -> remove_position("NVDA")
    """
    from examples.stock_assistant.portfolio import load_portfolio, save_portfolio

    symbol = _normalize_symbol(symbol)
    portfolio = load_portfolio("default")
    if symbol in portfolio.positions:
        del portfolio.positions[symbol]
        save_portfolio(portfolio, "default")
        return f"Removed {symbol} from your portfolio."
    return f"You did not hold {symbol}."


@kg.tool(domain="portfolio", cost="cheap", side_effect=True)
def set_stop_loss(symbol: str, price: float) -> str:
    """Set a stop-loss price for a position.

    Call when the user asks to set a stop (stop loss / stop price).

    Examples:
        "Set AAPL stop at 180" -> set_stop_loss("AAPL", 180)
        "Set a 1250 stop loss on Moutai" -> set_stop_loss("600519.SS", 1250)
    """
    from examples.stock_assistant.portfolio import load_portfolio, save_portfolio

    symbol = _normalize_symbol(symbol)
    portfolio = load_portfolio("default")
    if symbol not in portfolio.positions:
        return f"You do not hold {symbol}. Record the position first with record_position."

    if price <= 0:
        return "Stop-loss price must be positive."

    portfolio.positions[symbol].stop_loss = float(price)
    save_portfolio(portfolio, "default")
    return f"Stop loss for {symbol} set at {price}."


@kg.tool(domain="portfolio", cost="cheap", side_effect=True)
def set_take_profit(symbol: str, price: float) -> str:
    """Set a take-profit target price for a position.

    Call when the user asks to set a target (take profit / target price).

    Examples:
        "NVDA target 250" -> set_take_profit("NVDA", 250)
        "Take profit on Tencent at 500" -> set_take_profit("0700.HK", 500)
    """
    from examples.stock_assistant.portfolio import load_portfolio, save_portfolio

    symbol = _normalize_symbol(symbol)
    portfolio = load_portfolio("default")
    if symbol not in portfolio.positions:
        return f"You do not hold {symbol}. Record the position first with record_position."

    if price <= 0:
        return "Take-profit price must be positive."

    portfolio.positions[symbol].take_profit = float(price)
    save_portfolio(portfolio, "default")
    return f"Take profit for {symbol} set at {price}."
