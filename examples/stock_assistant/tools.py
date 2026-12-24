"""Stock data tools for the kitegen analyst demo.

Thin facade: the @kg.tool definitions live here; the implementation is
split across market_data (quotes), symbols (resolution), indicators
(technicals), and risk (risk-mode profiles). The re-exports below keep
``examples.stock_assistant.tools.<name>`` working for existing imports
and tests.
"""

from __future__ import annotations

import contextlib
from typing import Any

import kitegen as kg
from examples.stock_assistant.indicators import _compute_indicators, _get_history
from examples.stock_assistant.market_data import (
    _fetch_tencent,
    _format_stock_data,
    _to_tencent_code,
    fetch_stock,
)
from examples.stock_assistant.risk import (  # noqa: F401
    RISK_PROFILES,
    get_risk_mode,
    risk_profile,
    set_risk_mode,
)
from examples.stock_assistant.symbols import resolve_symbol  # noqa: F401


@kg.tool(domain="market_data", cost="cheap")
def lookup_stock(symbol: str) -> str:
    """Look up current stock data by symbol or company name.

    Examples: AAPL, 0700.HK, 600519.SS, Tencent, Moutai (Kweichow Moutai).

    Returns price, day range, and volume only -- no fundamentals (use
    get_fundamentals), no technical indicators (use get_technical_summary
    or compute_signal). This is the fast first stop to confirm a symbol
    resolves and get its current quote.
    """
    sym = resolve_symbol(symbol)
    if not sym:
        sym = symbol.upper().strip()
    data = fetch_stock(sym)
    if not data:
        return f"Could not fetch data for '{symbol}'. Try a valid symbol like AAPL, 0700.HK, or 600519.SS."
    return _format_stock_data(data)


@kg.tool(domain="market_data", cost="expensive")
def get_fundamentals(symbol: str) -> str:
    """Fetch fundamental data: revenue trend, earnings, margins, growth.

    Use to understand the company's financial health.

    Calls an external data provider -- slower than lookup_stock, and coverage
    is limited for A-shares/HK stocks (may return P/E only, or nothing).
    Not needed for short-term trading questions; use for 'is this company
    healthy / worth holding' questions. On failure it says so -- fall back
    to lookup_stock + get_technical_summary instead of retrying.
    """
    from yahooquery import Ticker

    sym = resolve_symbol(symbol) or symbol.upper().strip()

    # Tencent has PE for A-shares/HK; yahooquery covers most other metrics
    tencent_pe = None
    if _to_tencent_code(sym):
        with contextlib.suppress(Exception):
            tencent_pe = _fetch_tencent(sym).get("pe")

    try:
        t = Ticker(sym)
        info = t.price
        data = info.get(sym, {}) if isinstance(info, dict) else {}

        financial = t.financial_data
        fin = financial.get(sym, {}) if isinstance(financial, dict) else {}

        earnings = t.earnings_trend
        trend = earnings.get(sym, {}) if isinstance(earnings, dict) else {}

        pe = data.get("trailingPE") or tencent_pe
        return (
            f"Fundamentals for {sym} ({data.get('longName') or data.get('shortName') or sym}):\n"
            f"Sector: {data.get('sector', 'N/A')} | Industry: {data.get('industry', 'N/A')}\n"
            f"Trailing P/E: {pe} | Forward P/E: {data.get('forwardPE')}\n"
            f"Profit Margin: {fin.get('profitMargins')} | Revenue Growth: {fin.get('revenueGrowth')}\n"
            f"Debt/Equity: {fin.get('debtToEquity')} | ROE: {fin.get('returnOnEquity')}\n"
            f"Earnings trend: {trend}"
        )
    except Exception:
        if tencent_pe is not None:
            return (
                f"Fundamentals for {sym} (limited data):\n"
                f"Trailing P/E: {tencent_pe}\n"
                f"(Full fundamentals unavailable for this market via yahooquery)"
            )
        return (
            f"Fundamentals unavailable for {sym}. "
            f"Use lookup_stock and get_technical_summary instead."
        )


@kg.tool(domain="analysis", cost="moderate")
def calculate_position_size(
    symbol: str,
    entry: float,
    stop: float,
    risk_pct: float | None = None,
) -> str:
    """Calculate how many shares to add for a new position or add-on.

    Uses the risk-based formula:
        shares = (portfolio equity * risk_pct / 100) / (entry - stop)

    Args:
        symbol: Stock symbol.
        entry: Planned entry price.
        stop: Stop-loss price (must be below entry for a long position).
        risk_pct: Percent of portfolio equity to risk on this trade.
            Defaults to the active risk-mode profile (0.5% / 1.0% / 2.0%).
    """
    from examples.stock_assistant.portfolio import load_portfolio

    if entry <= stop:
        return "Invalid plan: stop must be below entry price for a long position."

    if risk_pct is None:
        risk_pct = risk_profile()["risk_pct"]

    portfolio = load_portfolio("default")
    prices: dict[str, float] = {}
    for s in portfolio.positions:
        data = fetch_stock(s)
        if data and data.get("price"):
            prices[s] = data["price"]
    equity = portfolio.equity(prices)

    risk_amount = equity * (risk_pct / 100.0)
    per_share_risk = entry - stop
    shares = int(risk_amount / per_share_risk)

    return (
        f"Position sizing for {symbol}:\n"
        f"Portfolio equity: {equity:.2f}\n"
        f"Risk budget ({risk_pct}%): {risk_amount:.2f}\n"
        f"Entry: {entry} | Stop: {stop} | Risk/share: {per_share_risk:.2f}\n"
        f"Suggested size: {shares} shares (cost ~ {shares * entry:.2f})\n"
        f"If stopped out, max loss ~ {shares * per_share_risk:.2f}"
    )


@kg.tool(domain="analysis", cost="moderate")
def get_technical_summary(symbol: str) -> str:
    """Compute RSI, moving averages, MACD, ATR, and Bollinger for a stock.

    Returns raw indicator values without a verdict. For a composite
    bullish/bearish signal with stop-loss/take-profit levels, prefer
    compute_signal; use this when the analysis needs the raw numbers
    themselves (e.g. citing a specific RSI or Bollinger position).
    """
    sym = resolve_symbol(symbol) or symbol.upper().strip()
    bars = _get_history(sym)
    if not bars:
        return f"Not enough price history to compute technicals for {sym}."

    tech = _compute_indicators(bars)
    if not tech["ma20"]:
        return f"Not enough price history to compute technicals for {sym}."

    return (
        f"Technical summary for {sym}:\n"
        f"Current: {tech['current']} | 20-day MA: {tech['ma20']} | 50-day MA: {tech['ma50']}\n"
        f"RSI(14): {tech['rsi14']} (overbought >70, oversold <30)\n"
        f"MACD: line {tech['macd_line']} vs signal {tech['macd_signal']} ({tech['macd_state']})\n"
        f"ATR(14): {tech['atr14']} | Bollinger: {tech['bollinger']['upper']}/{tech['bollinger']['mid']}/{tech['bollinger']['lower']} ({tech['bollinger']['position']})\n"
        f"Trend regime: {tech['trend']}"
    )


def _signal_votes(tech: dict[str, Any], profile: dict[str, float]) -> list[tuple[str, int]]:
    """Cast the trend/momentum/MACD votes (-1/0/+1 each)."""
    votes: list[tuple[str, int]] = []

    trend_vote = 0
    if tech["current"] > tech["ma20"] > tech["ma50"]:
        trend_vote = 1
    elif tech["current"] < tech["ma20"] < tech["ma50"]:
        trend_vote = -1
    votes.append(("trend", trend_vote))

    rsi = tech["rsi14"]
    momentum_vote = 1 if rsi > profile["rsi_bull"] else -1 if rsi < profile["rsi_bear"] else 0
    votes.append(("momentum", momentum_vote))

    macd_state = tech["macd_state"]
    macd_vote = (
        1
        if macd_state in ("bullish", "bullish_cross")
        else -1
        if macd_state in ("bearish", "bearish_cross")
        else 0
    )
    votes.append(("macd", macd_vote))
    return votes


def _volatility_regime(bars: list[dict[str, float]], atr: float) -> str:
    """Classify volatility by ATR relative to its own 30-bar average."""
    trs: list[float] = []
    for i in range(1, len(bars)):
        h, low, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        trs.append(max(h - low, abs(h - pc), abs(low - pc)))
    avg_atr = sum(trs[-30:]) / len(trs[-30:]) if trs else 0
    atr_ratio = atr / avg_atr if avg_atr else 1.0
    return "high" if atr_ratio > 1.5 else "low" if atr_ratio < 0.7 else "normal"


def _key_levels(
    bars: list[dict[str, float]], tech: dict[str, Any], profile: dict[str, float]
) -> dict[str, float]:
    """Support/resistance from 20-bar extremes; stop/targets offset by ATR."""
    atr = tech["atr14"]
    support = round(min(b["low"] for b in bars[-20:]), 2)
    resistance = round(max(b["high"] for b in bars[-20:]), 2)
    return {
        "support": support,
        "resistance": resistance,
        "stop_loss": round(support - profile["atr_stop_mult"] * atr, 2),
        "take_profit_1": round(tech["current"] + profile["atr_tp_mult"] * atr, 2),
        "take_profit_2": round(resistance + profile["atr_tp_mult"] * atr, 2),
    }


def _format_signal(
    sym: str,
    tech: dict[str, Any],
    votes: list[tuple[str, int]],
    signal: str,
    confidence: float,
    volatility: str,
    levels: dict[str, float],
) -> str:
    """Render the composite signal as a concise report for the LLM."""
    rsi = tech["rsi14"]
    macd_state = tech["macd_state"]
    momentum_vote = dict(votes)["momentum"]
    reasons = [name for name, v in votes if v != 0]
    momentum = "bullish" if momentum_vote > 0 else "bearish" if momentum_vote < 0 else "neutral"
    summary = (
        f"{sym} composite signal: {signal} (confidence {confidence}). "
        f"Trend {tech['trend']}, RSI {rsi} ({momentum}), "
        f"MACD {macd_state}, volatility {volatility}. "
        f"Votes from: {', '.join(reasons) or 'none -- mixed signals'}."
    )
    return (
        f"Signal: {signal}\n"
        f"Confidence: {confidence} (agreement among trend/momentum/MACD votes)\n"
        f"{summary}\n\n"
        f"Indicators:\n"
        f"- Current: {tech['current']} | MA20: {tech['ma20']} | MA50: {tech['ma50']}\n"
        f"- RSI(14): {rsi}\n"
        f"- MACD: line {tech['macd_line']} vs signal {tech['macd_signal']} ({macd_state})\n"
        f"- ATR(14): {tech['atr14']} | Volatility: {volatility}\n"
        f"- Bollinger: {tech['bollinger']['upper']}/{tech['bollinger']['mid']}/{tech['bollinger']['lower']} ({tech['bollinger']['position']})\n\n"
        f"Key levels (ATR-based):\n"
        f"- Support: {levels['support']}\n"
        f"- Resistance: {levels['resistance']}\n"
        f"- Suggested stop-loss: {levels['stop_loss']}\n"
        f"- Take-profit 1: {levels['take_profit_1']} | Take-profit 2: {levels['take_profit_2']}"
    )


@kg.tool(domain="analysis", cost="moderate")
def compute_signal(symbol: str, risk_mode: str | None = None) -> str:
    """Compute a composite technical signal for a stock.

    Deterministic vote-based regime classification -- no ML:
      - Trend vote:     price vs MA20 vs MA50 alignment
      - Momentum vote:  RSI zone (thresholds depend on risk mode)
      - MACD vote:      line vs signal, fresh crosses prioritized

    Signal = strong_bullish / bullish / neutral / bearish / strong_bearish.
    Confidence = fraction of agreeing votes (1.0 = all three agree).

    Also returns ATR-based key levels: support, resistance, stop-loss,
    and two take-profit targets. Use this whenever giving short-term
    trading advice -- base stop-loss/take-profit levels on these numbers.

    Args:
        risk_mode: conservative | normal | aggressive. Defaults to the
            active risk-mode context, then the RISK_MODE env var.
    """
    sym = resolve_symbol(symbol) or symbol.upper().strip()
    bars = _get_history(sym)
    if not bars:
        return f"Not enough price history to compute a signal for {sym}."

    tech = _compute_indicators(bars)
    if not tech["ma20"] or not tech["atr14"]:
        return f"Not enough price history to compute a signal for {sym}."

    profile = risk_profile(risk_mode)
    votes = _signal_votes(tech, profile)
    total = sum(v for _, v in votes)
    # "strong" requires all three votes aligned -- two votes with a mixed
    # third is just bullish/bearish
    signal = (
        "strong_bullish"
        if total == 3
        else "bullish"
        if total >= 1
        else "neutral"
        if total == 0
        else "bearish"
        if total <= -1
        else "strong_bearish"
    )
    confidence = round(abs(total) / len(votes), 2)

    volatility = _volatility_regime(bars, tech["atr14"])
    levels = _key_levels(bars, tech, profile)
    return _format_signal(sym, tech, votes, signal, confidence, volatility, levels)
