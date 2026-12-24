"""Technical indicators and OHLC history for the kitegen analyst demo.

Single source of truth for all indicator math. Bars are plain dicts:
[{"close": c, "high": h, "low": l}, ...]
"""

from __future__ import annotations

from typing import Any

import requests

from examples.stock_assistant.market_data import _to_tencent_code
from examples.stock_assistant.symbols import resolve_symbol


def _ema(series: list[float], period: int) -> list[float]:
    """Exponential moving average series."""
    if len(series) < period:
        return []
    k = 2.0 / (period + 1)
    out = [sum(series[:period]) / period]
    for x in series[period:]:
        out.append(x * k + out[-1] * (1 - k))
    return out


def _rsi(closes: list[float], period: int = 14) -> float:
    """RSI from simple average gains/losses over the last ``period`` bars."""
    if len(closes) < period + 1:
        return 0.0
    gains, losses = 0.0, 0.0
    for i in range(1, period + 1):
        delta = closes[-i] - closes[-i - 1]
        if delta > 0:
            gains += delta
        else:
            losses -= delta
    avg_gain = gains / period
    avg_loss = losses / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100 - (100 / (1 + rs)), 2)


def _macd(closes: list[float]) -> dict[str, Any]:
    """MACD(12, 26, 9): line, signal, histogram, and cross state."""
    ema12 = _ema(closes, 12)
    ema26 = _ema(closes, 26)
    result: dict[str, Any] = {"line": [], "signal": [], "hist": 0.0, "state": "flat"}
    if not (ema12 and ema26):
        return result

    n = min(len(ema12), len(ema26))
    macd_line = [ema12[-n + i] - ema26[-n + i] for i in range(n)]
    macd_signal = _ema(macd_line, 9)
    result["line"] = macd_line
    result["signal"] = macd_signal
    if len(macd_signal) < 2:
        return result

    result["hist"] = round(macd_line[-1] - macd_signal[-1], 4)
    # Cross detection over the last 3 bars -- the -1 bound keeps
    # macd_signal[-i-1] in range for short histories
    for i in range(1, min(3, len(macd_signal) - 1) + 1):
        if macd_line[-i] > macd_signal[-i] and macd_line[-i - 1] <= macd_signal[-i - 1]:
            result["state"] = "bullish_cross"
            break
        if macd_line[-i] < macd_signal[-i] and macd_line[-i - 1] >= macd_signal[-i - 1]:
            result["state"] = "bearish_cross"
            break
    else:
        result["state"] = "bullish" if result["hist"] > 0 else "bearish"
    return result


def _true_ranges(bars: list[dict[str, float]]) -> list[float]:
    """True range of each bar against the previous close."""
    trs: list[float] = []
    for i in range(1, len(bars)):
        h, low, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        trs.append(max(h - low, abs(h - pc), abs(low - pc)))
    return trs


def _atr(bars: list[dict[str, float]], period: int = 14) -> float:
    """Average true range over the last ``period`` bars."""
    if len(bars) < period + 1:
        return 0.0
    return round(sum(_true_ranges(bars)[-period:]) / period, 4)


def _bollinger(closes: list[float], period: int = 20) -> dict[str, Any]:
    """Bollinger bands (period, 2 std) plus the current price's position."""
    if len(closes) < period:
        return {"upper": 0.0, "mid": 0.0, "lower": 0.0, "position": "unknown"}
    mid = round(sum(closes[-period:]) / period, 2)
    window = closes[-period:]
    std = (sum((c - mid) ** 2 for c in window) / period) ** 0.5
    upper, lower = mid + 2 * std, mid - 2 * std
    position = "upper" if closes[-1] >= upper else "lower" if closes[-1] <= lower else "middle"
    return {
        "upper": round(upper, 2),
        "mid": mid,
        "lower": round(lower, 2),
        "position": position,
    }


def _compute_indicators(bars: list[dict[str, float]]) -> dict[str, Any]:
    """Compute the full indicator set from OHLC bars.

    Returns rsi14, ma20, ma50, macd (line/signal/hist), atr14, bollinger, and a
    simple trend regime ("bullish"/"bearish"/"mixed").
    """
    closes = [b["close"] for b in bars]

    def sma(period: int) -> float:
        if len(closes) < period:
            return 0.0
        return round(sum(closes[-period:]) / period, 2)

    current = closes[-1]
    ma20 = sma(20)
    ma50 = sma(50)
    macd = _macd(closes)

    if ma20 and ma50:
        if current > ma20 > ma50:
            trend = "bullish"
        elif current < ma20 < ma50:
            trend = "bearish"
        else:
            trend = "mixed"
    else:
        trend = "insufficient data"

    return {
        "current": round(current, 2),
        "ma20": ma20,
        "ma50": ma50,
        "rsi14": _rsi(closes),
        "macd_line": round(macd["line"][-1], 4) if macd["line"] else 0.0,
        "macd_signal": round(macd["signal"][-1], 4) if macd["signal"] else 0.0,
        "macd_hist": macd["hist"],
        "macd_state": macd["state"],
        "atr14": _atr(bars),
        "bollinger": _bollinger(closes),
        "trend": trend,
    }


def _history_from_yahooquery(sym: str, days: int) -> list[dict[str, float]] | None:
    """Fetch 6 months of OHLC bars via yahooquery."""
    from yahooquery import Ticker

    t = Ticker(sym)
    hist = t.history(period="6mo")
    if isinstance(hist, dict):
        hist = hist.get(sym)
    if hist is not None and not hist.empty:
        df = hist.dropna(subset=["close"])
        bars = [
            {"close": float(r.close), "high": float(r.high), "low": float(r.low)}
            for r in df.itertuples()
        ]
        if len(bars) >= 20:
            return bars[-days:]
    return None


def _history_from_tencent(sym: str, days: int) -> list[dict[str, float]] | None:
    """Fetch daily OHLC bars from the Tencent kline API."""
    code = _to_tencent_code(sym)
    if not code:
        return None
    kline_code = code + ".OQ" if code.startswith("us") else code
    hr = requests.get(
        f"http://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={kline_code},day,,,{days},qfq",
        timeout=10,
    ).json()
    code_data = hr.get("data", {}).get(kline_code, {})
    key = "qfqday" if "qfqday" in code_data else "day"
    rows = code_data.get(key, [])
    bars = [
        # row format: [date, open, close, high, low, volume]
        {"close": float(r[2]), "high": float(r[3]), "low": float(r[4])}
        for r in rows
        if len(r) > 4 and r[2]
    ]
    return bars if len(bars) >= 20 else None


def _get_history(symbol: str, days: int = 80) -> list[dict[str, float]] | None:
    """Fetch OHLC daily bars -- Tencent-first for A-shares/HK (China-first
    ordering), yahooquery for US, with the other as fallback."""
    sym = resolve_symbol(symbol) or symbol.upper().strip()
    is_cn = sym.endswith(".SS") or sym.endswith(".SZ") or sym.endswith(".HK")

    primary, fallback = (
        (_history_from_tencent, _history_from_yahooquery)
        if is_cn
        else (_history_from_yahooquery, _history_from_tencent)
    )
    for fetcher in (primary, fallback):
        try:
            bars = fetcher(sym, days)
            if bars:
                return bars
        except Exception:
            pass

    return None


def _compute_technicals(closes: list[float]) -> dict[str, Any]:
    """Backward-compat wrapper: full indicators from a closes list (no OHLC)."""
    bars = [{"close": c, "high": c, "low": c} for c in closes]
    return _compute_indicators(bars)
