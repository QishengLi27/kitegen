"""Market data fetching for the kitegen analyst demo.

Supports YahooQuery (US/global) and Tencent (China A-shares + HK) with
free endpoints.
"""

from __future__ import annotations

from typing import Any

import requests


def _to_tencent_code(symbol: str) -> str | None:
    """Convert Yahoo-style symbols to Tencent codes: 600519.SS -> sh600519."""
    if symbol.endswith(".SS"):
        return "sh" + symbol[:-3]
    if symbol.endswith(".SZ"):
        return "sz" + symbol[:-3]
    if symbol.endswith(".HK"):
        # Tencent uses 5-digit zero-padded HK codes: 0700.HK -> hk00700
        digits = symbol[:-3]
        return "hk" + digits.zfill(5)
    if symbol.isalpha():
        return "us" + symbol
    return None


def _tencent_kline(code: str, days: int, *, us_oq_suffix: bool = False) -> list[list]:
    """Fetch raw daily kline rows for a Tencent code (fqkline API).

    The kline API wants an .OQ suffix for US codes (usAAPL.OQ) in some call
    paths; callers opt in via ``us_oq_suffix`` to mirror the legacy behavior.
    """
    kline_code = code + ".OQ" if us_oq_suffix and code.startswith("us") else code
    url = f"http://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={kline_code},day,,,{days},qfq"
    hr = requests.get(url, timeout=10).json()
    code_data = hr.get("data", {}).get(kline_code, {})
    key = "qfqday" if "qfqday" in code_data else "day"
    return code_data.get(key, [])


def _parse_tencent_quote(text: str, code: str, symbol: str) -> dict[str, Any]:
    """Parse the GBK quote payload into a partial data dict."""
    prefix = f'v_{code}="'
    if not text.startswith(prefix):
        raise ValueError(f"Unexpected Tencent quote response: {text[:100]}")

    parts = text[len(prefix) :].rstrip('";').split("~")
    if len(parts) < 46:
        raise ValueError(f"Insufficient Tencent data for {symbol}")

    price = float(parts[3])
    last_close = float(parts[4])
    chg = round((price - last_close) / last_close * 100, 2) if last_close else 0
    return {
        "symbol": symbol,
        "name": parts[1],
        "price": price,
        "mcap": None,
        "pe": float(parts[39]) if parts[39] else None,
        "vol": int(float(parts[36]) / 1_000_000) if parts[36] else 0,
        "trend": "up" if chg > 0 else "down" if chg < 0 else "flat",
        "chg": chg,
        "_last_close": last_close,
    }


def _fetch_tencent(symbol: str) -> dict[str, Any]:
    """Fetch stock data from Tencent's free API (best for China A-shares + HK)."""
    code = _to_tencent_code(symbol)
    if not code:
        raise ValueError(f"Cannot convert {symbol} to Tencent code")

    r = requests.get("http://qt.gtimg.cn/q=" + code, timeout=10)
    r.encoding = "gbk"
    data = _parse_tencent_quote(r.text.strip(), code, symbol)
    last_close = data.pop("_last_close")

    # 52-week high/low computed from 1 year of kline history (quote fields
    # 44/45 are market-cap figures on A-shares, not prices)
    days = _tencent_kline(code, 260)
    all_closes = [float(day[2]) for day in days if len(day) > 2 and day[2]]
    closes = [round(c, 2) for c in all_closes[-5:]] if all_closes else []

    return {
        **data,
        "52h": round(max(all_closes), 2) if all_closes else None,
        "52l": round(min(all_closes), 2) if all_closes else None,
        "closes": closes,
        "avg": round(sum(closes) / len(closes), 2)
        if closes
        else round((data["price"] + last_close) / 2, 2),
    }


def _fetch_yahooquery(symbol: str) -> dict[str, Any]:
    """Fetch stock data via yahooquery (best for US, works for HK/China too)."""
    from yahooquery import Ticker

    t = Ticker(symbol)
    info = t.price
    if not isinstance(info, dict) or symbol not in info:
        raise ValueError(f"No price data for {symbol}")

    data = info[symbol]
    current = data.get("regularMarketPrice") or data.get("currentPrice")
    if current is None:
        raise ValueError(f"No current price for {symbol}")

    hist = t.history(period="1mo")
    if isinstance(hist, dict):
        hist = hist.get(symbol)
    closes: list[float] = []
    if hist is not None and not hist.empty:
        closes = [round(float(x), 2) for x in hist["close"].dropna().tolist()[-5:]]

    market_cap = data.get("marketCap")
    if market_cap:
        market_cap = int(int(market_cap) / 1_000_000_000)

    return {
        "symbol": symbol,
        "name": data.get("longName") or data.get("shortName") or symbol,
        "price": current,
        "mcap": market_cap,
        "pe": data.get("trailingPE"),
        "52h": data.get("fiftyTwoWeekHigh"),
        "52l": data.get("fiftyTwoWeekLow"),
        "closes": closes,
        "avg": round(sum(closes) / len(closes), 2) if closes else None,
        "vol": int(data.get("regularMarketVolume", 0) / 1_000_000)
        if data.get("regularMarketVolume")
        else None,
        "trend": "up" if closes and closes[-1] > closes[0] else "down" if closes else "flat",
        "chg": round(((closes[-1] - closes[0]) / closes[0]) * 100, 2) if len(closes) >= 2 else 0,
    }


def _fetch_tencent_history(symbol: str, days: int = 60) -> list[float]:
    """Fetch daily closes from Tencent kline API. Returns a list of closes."""
    code = _to_tencent_code(symbol)
    if not code:
        raise ValueError(f"Cannot convert {symbol} to Tencent code")

    rows = _tencent_kline(code, days, us_oq_suffix=True)
    closes = [float(day[2]) for day in rows if len(day) > 2 and day[2]]
    if not closes:
        raise ValueError(f"No history data for {symbol}")
    return closes


def _format_stock_data(data: dict[str, Any]) -> str:
    """Format fetched stock data as a concise string for the LLM."""
    return (
        f"Symbol: {data['symbol']} | Company: {data['name']}\n"
        f"Price: {data['price']} | Market Cap: {data['mcap']}B | P/E: {data['pe']}\n"
        f"52-Week Range: {data['52l']} - {data['52h']}\n"
        f"Recent 5 closes: {data['closes']}\n"
        f"1-Month Avg: {data['avg']} | Trend: {data['trend']} ({data['chg']}%) | Volume: ~{data['vol']}M"
    )


def fetch_stock(symbol: str) -> dict[str, Any] | None:
    """Fetch stock data from the best available source.

    China-first ordering: A-shares (.SS/.SZ) and HK go to Tencent first --
    yahooquery is slow/unreliable for them on this network and is the
    fallback. US symbols try yahooquery first, then Tencent.
    """
    symbol = symbol.upper().strip()
    is_cn = symbol.endswith(".SS") or symbol.endswith(".SZ") or symbol.endswith(".HK")

    if is_cn:
        try:
            return _fetch_tencent(symbol)
        except Exception:
            pass
        try:
            return _fetch_yahooquery(symbol)
        except Exception:
            pass
        return None

    try:
        return _fetch_yahooquery(symbol)
    except Exception:
        pass

    if _to_tencent_code(symbol):
        try:
            return _fetch_tencent(symbol)
        except Exception:
            pass

    return None
