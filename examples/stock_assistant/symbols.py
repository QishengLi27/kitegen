"""Symbol resolution for the kitegen analyst demo.

Order: direct match -> static name map -> Tencent smartbox (dynamic).
"""

from __future__ import annotations

import re

import requests

KNOWN_SYMBOLS = {
    "AAPL",
    "GOOGL",
    "MSFT",
    "NVDA",
    "TSLA",
    "META",
    "AMZN",
    "0700.HK",
    "9988.HK",
    "9618.HK",
    "1810.HK",
    "3690.HK",
    "600519.SS",
    "000858.SZ",
    "300750.SZ",
    "002594.SZ",
    "688981.SS",
    "000725.SZ",
}
NAME_MAP = {
    "apple": "AAPL",
    "alphabet": "GOOGL",
    "google": "GOOGL",
    "microsoft": "MSFT",
    "nvidia": "NVDA",
    "tesla": "TSLA",
    "meta": "META",
    "facebook": "META",
    "amazon": "AMZN",
    "tencent": "0700.HK",
    "alibaba": "9988.HK",
    "jd": "9618.HK",
    "jd.com": "9618.HK",
    "xiaomi": "1810.HK",
    "meituan": "3690.HK",
    "kweichow moutai": "600519.SS",
    "moutai": "600519.SS",
    "wuliangye": "000858.SZ",
    "catl": "300750.SZ",
    "byd": "002594.SZ",
    "smic": "688981.SS",
    # Common A-shares by English name (longest match wins)
    "boe": "000725.SZ",
    "ping an bank": "000001.SZ",
    "ping an insurance": "601318.SS",
    "china merchants bank": "600036.SS",
    "icbc": "601398.SS",
    "china construction bank": "601939.SS",
    "agricultural bank": "601288.SS",
    "bank of china": "601988.SS",
    "vanke": "000002.SZ",
    "gree electric": "000651.SZ",
    "midea": "000333.SZ",
    "hikvision": "002415.SZ",
    "longi": "601012.SS",
    "sungrow": "300274.SZ",
    "eastmoney": "300059.SZ",
    "citic securities": "600030.SS",
    "zijin mining": "601899.SS",
    "hengrui": "600276.SS",
    "wuxi apptec": "603259.SS",
    "pien tze huang": "600436.SS",
    "sf holding": "002352.SZ",
    "china yangtze power": "600900.SS",
    "luzhou laojiao": "000568.SZ",
    "shanxi fenjiu": "600809.SS",
    "yanghe": "002304.SZ",
    "yili": "600887.SS",
    "haitian": "603288.SS",
    "muyuan": "002714.SZ",
    "sany": "600031.SS",
    "inovance": "300124.SZ",
    "naura": "002371.SZ",
    "will semiconductor": "603501.SS",
    "gigadevice": "603986.SS",
    "cosco": "601919.SS",
    "sinopec": "600028.SS",
    "petrochina": "601857.SS",
    "china shenhua": "601088.SS",
    "china mobile": "600941.SS",
    "china telecom": "601728.SS",
    "china unicom": "600050.SS",
}


def _resolve_via_tencent(query: str) -> str | None:
    """Resolve a company name or code via Tencent smartbox search.

    Format: v_hint="sz~000725~<name-a>~jdfa~GP-A^sz~200725~<name-b>~..."
    (response is GBK-encoded; the name field is non-ASCII for CN/HK stocks)
    """
    try:
        r = requests.get(f"http://smartbox.gtimg.cn/s3/?v=2&q={query}&t=all", timeout=5)
        r.encoding = "gbk"
        text = r.text.strip()
        prefix = 'v_hint="'
        if not text.startswith(prefix) or len(text) < len(prefix) + 5:
            return None
        payload = text[len(prefix) :].rstrip('";')
        items = payload.split("^")
        if not items:
            return None
        parts = items[0].split("~")
        if len(parts) < 3:
            return None
        market, code = parts[0], parts[1]
        if market == "sz":
            return code + ".SZ"
        if market == "sh":
            return code + ".SS"
        if market == "hk":
            return code.zfill(5) + ".HK"
        if market == "us":
            # smartbox returns us codes like aapl.oq -- strip the exchange suffix
            return code.split(".")[0].upper()
        return None
    except Exception:
        return None


def resolve_symbol(query: str) -> str | None:
    """Resolve a free-form query to a symbol.

    Order: direct match -> static name map -> Tencent smartbox (dynamic).
    """
    q = query.strip()
    upper = q.upper()

    # Direct symbol match
    if upper in KNOWN_SYMBOLS:
        return upper

    # China 6-digit codes -- expand to a full symbol via smartbox
    if re.match(r"^\d{6}$", q):
        return _resolve_via_tencent(q)

    # Static name map -- longest matching key wins
    lower = q.lower()
    best, best_len = None, 0
    for key, sym in NAME_MAP.items():
        if key in lower and len(key) > best_len:
            best, best_len = sym, len(key)
    if best:
        return best

    # Dynamic fallback -- handles BOE and any other company name via smartbox
    return _resolve_via_tencent(q)
