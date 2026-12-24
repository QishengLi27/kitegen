"""Research digest generation for the paper trader.

Cached reports within TTL are reused (shared cache with the chat
assistant); on miss or stale, market_researcher generates a fresh report
which is stored back into the cache.
"""

from __future__ import annotations

import contextlib
import logging

from examples.stock_assistant.agents import market_researcher
from examples.stock_assistant.cache import cache_research, get_cached_research

logger = logging.getLogger("kitegen.paper")


# Research text is long -- the decision prompt carries a digest per symbol
RESEARCH_DIGEST_CHARS = 500


async def _ensure_research(prices: dict[str, float]) -> dict[str, str]:
    """Return a research digest per symbol.

    Cached reports within TTL are reused (shared cache with the chat
    assistant). On miss or stale, market_researcher generates a fresh
    report which is stored back into the cache.
    """
    digests: dict[str, str] = {}
    for symbol in prices:
        cached = get_cached_research(symbol)
        if cached:
            report = cached["report"]
            logger.info("[paper] research cache hit for %s (%s)", symbol, cached["generated_at"])
        else:
            try:
                result = await market_researcher.execute(
                    {
                        "input": (
                            f"Analyze {symbol} for a trading decision. Cover: "
                            f"trend regime (bull/bear/range), key support/resistance "
                            f"levels, and the main risks. Be concise -- 250 words max."
                        ),
                    }
                )
                report = result.get("output", "")
                if report:
                    # cache is best-effort
                    with contextlib.suppress(OSError):
                        cache_research(symbol, report)
                else:
                    report = "(research unavailable)"
                logger.info("[paper] generated research for %s (%d chars)", symbol, len(report))
            except Exception as e:
                logger.warning("[paper] research failed for %s: %s", symbol, e)
                report = "(research unavailable)"

        digests[symbol] = report[:RESEARCH_DIGEST_CHARS] + (
            "..." if len(report) > RESEARCH_DIGEST_CHARS else ""
        )
    return digests
