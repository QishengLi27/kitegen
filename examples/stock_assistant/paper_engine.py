"""examples.stock_assistant.paper_engine -- Paper trading engine.

One tick:
  1. Fetch prices + compute_signal for the universe
  2. The decision agent proposes trades (structured output -- TradeDecisions)
  3. Rule enforcement: position caps, cash checks, T+1, forced stop-loss
  4. Execute simulated trades, snapshot the equity curve, persist

The decision agent tests the AGENT's trading ability; the rule layer
guarantees the agent can never violate hard constraints. The agent uses
kitegen's structured output (F7) so decisions are machine-typed, and a
BufferMemory (F6) so it remembers its own prior decisions across ticks.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import date

import kitegen as kg
from examples.stock_assistant.agents import RISK_MODE_INSTRUCTIONS, _get_llm, market_researcher
from examples.stock_assistant.cache import cache_research, get_cached_research
from examples.stock_assistant.monitor import _fetch_all
from examples.stock_assistant.paper import (
    PaperAccount,
    get_universe,
    is_symbol_tradable,
    is_trading_time,
    load_config,
)
from examples.stock_assistant.tools import compute_signal, set_risk_mode

try:
    from pydantic import BaseModel, Field
except ImportError as _e:  # pydantic ships with fastapi in the demo
    raise ImportError(
        "paper_engine requires pydantic (nested TradeDecisions validation). "
        "Install with: pip install pydantic"
    ) from _e

logger = logging.getLogger("kitegen.paper")


# -- Structured decision types ------------------------------------------------


class TradeDecision(BaseModel):
    symbol: str
    action: str = Field(description='one of "buy" | "sell" | "hold"')
    shares: int = Field(default=0, description="0 on sell = entire position")
    reason: str = Field(default="", description="one-sentence rationale")


class TradeDecisions(BaseModel):
    decisions: list[TradeDecision] = Field(
        description="one decision per symbol under consideration"
    )


# -- Decision agent -----------------------------------------------------------

DECISION_SYSTEM_PROMPT = """You are a disciplined quantitative trader managing a paper trading account.

You receive the account state and technical signals for a set of symbols.
Decide the trades for THIS tick. Output STRICT JSON only -- no markdown, no
commentary -- exactly in this shape:

{"decisions": [
  {"symbol": "600519.SS", "action": "buy", "shares": 100, "reason": "one sentence"},
  {"symbol": "AAPL", "action": "sell", "shares": 0, "reason": "one sentence"}
]}

Rules:
- action is exactly one of "buy" | "sell" | "hold"
- For "sell", shares=0 means sell the entire position; the engine clamps to held quantity
- For "buy", shares must respect cash and position caps -- the engine rejects oversized buys
- T+1 is enforced by the engine; do not avoid selling only because of it
- Only trade on clear signals. "hold" is a valid decision -- do not force trades
- Be risk-aware: cut losses, let winners run, never chase
"""

paper_trader = kg.Agent(
    role="paper trading decision maker",
    goal=(
        "Maximize risk-adjusted returns of a paper trading account. "
        "Make one decision set per tick based on the signals provided. "
        "Prefer high-conviction setups; hold when nothing is clear."
    ),
    personality="Disciplined, risk-aware, decisive. Never overtrade.",
    system_prompt=DECISION_SYSTEM_PROMPT,
    tools=[],  # data is precomputed and injected; decisions only
    llm=_get_llm(),
    max_iterations=1,
    output_schema=TradeDecisions,  # F7: machine-typed decisions
    memory=kg.BufferMemory(size=6),  # F6: remembers the last 3 ticks
)


# -- Research reports ---------------------------------------------------------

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


# -- Tick ---------------------------------------------------------------------

_tick_lock = asyncio.Lock()


async def paper_tick(force: bool = False) -> dict:
    """Run one check-and-trade pass. Returns a summary of what happened.

    With ``force=False`` (default), ticks outside trading hours are skipped
    (config.trading_hours_only). Pass ``force=True`` to bypass -- useful for
    manual testing.

    Serialized by a process-wide lock: manual /paper/tick and the background
    worker can overlap, and concurrent ticks would corrupt the account
    (load -> mutate -> save interleaving).
    """
    async with _tick_lock:
        return await _paper_tick_locked(force)


async def _paper_tick_locked(force: bool = False) -> dict:
    """One check-and-trade pass; see paper_tick() for the public contract."""
    config = load_config()
    # The configured risk mode drives both the deterministic tools
    # (compute_signal thresholds) and the decision prompt this tick.
    set_risk_mode(config.risk_mode)
    universe = get_universe(config)  # once -- the gate and the tick share it

    skip = _tick_gate(config, universe, force)
    if skip is not None:
        return skip

    account = PaperAccount.load()

    # 1. Fresh data: prices + signals (deterministic tools, no LLM)
    prices, signals = await _gather_market_data(universe)
    if not prices:
        logger.warning("[paper] no quotes available, skipping tick")
        return {"status": "no_data"}

    # 2. Research reports: cached within TTL; generate via market_researcher
    #    on miss/stale and store in the shared research cache (also used by
    #    the chat assistant -- one report serves both).
    reports = await _ensure_research(prices)

    # 3. Agent decides (structured output -- TradeDecisions instance)
    equity = account.equity(prices)
    prompt = _decision_prompt(config, account, equity, signals, reports)
    try:
        result = await paper_trader.run({"input": prompt})
        parsed = result.get("output")
        decisions = list(parsed.decisions) if parsed else []
    except ValueError as e:
        # Structured-output parse failure -- skip this tick rather than
        # executing anything on malformed output
        logger.error("[paper] agent output unparseable: %s", e)
        return {"status": "parse_error", "message": str(e)[:300]}

    logger.info("[paper] agent proposed %d decision(s)", len(decisions))

    # 4. Execute with rule enforcement, then forced stop-loss sweeps
    tctx = _TradeContext(
        account=account, config=config, prices=prices, equity=equity, today=date.today()
    )
    executed: list = []
    blocked: list[dict] = []
    for d in decisions:
        trade, entry = _apply_decision(d, tctx)
        if trade is not None:
            executed.append(trade)
        if entry is not None:
            blocked.append(entry)
    _forced_stop_losses(tctx, executed, blocked)

    # 5. Persist + snapshot
    account.snapshot(prices)
    account.save()
    return _tick_summary(account, equity, executed, blocked)


def _tick_gate(config, universe: list[str], force: bool) -> dict | None:
    """Return a skip summary when the tick should not run, else None."""
    if not config.trading_hours_only or force:
        return None

    in_session, why = is_trading_time()
    if not in_session:
        logger.info("[paper] tick skipped: %s", why)
        return {"status": "skipped", "reason": why}

    # Universe-aware gate: the global check passed because SOME market
    # is open, but if no symbol in THIS universe is tradable right now
    # (e.g. an A-share-only universe during US hours), skip the whole
    # tick before spending any LLM calls.
    tradability = {s: is_symbol_tradable(s) for s in universe}
    tradable_symbols = [s for s, (ok, _) in tradability.items() if ok]
    if universe and not tradable_symbols:
        closed = ", ".join(f"{s} ({tradability[s][1]})" for s in universe)
        logger.info("[paper] tick skipped: all universe symbols closed -- %s", closed)
        return {"status": "skipped", "reason": f"all symbols' markets closed: {closed}"}
    return None


async def _gather_market_data(universe: list[str]) -> tuple[dict[str, float], dict[str, str]]:
    """Fetch quotes and deterministic signals for every priced symbol."""
    fetched = _fetch_all(universe)
    prices = {s: d["price"] for s, d in fetched.items() if d}
    signals = {}
    for symbol in universe:
        if symbol not in prices:
            continue
        result = await compute_signal.invoke({"symbol": symbol}, kg.Context())
        # Full signal text -- indicators, ATR key levels, and the vote summary
        # all inform the decision
        signals[symbol] = result.strip()
    return prices, signals


def _decision_prompt(config, account, equity: float, signals: dict, reports: dict) -> str:
    """Assemble the account + signals + research prompt for the trader agent."""
    positions_text = (
        "\n".join(
            f"- {s}: {p.shares} shares @ {p.cost_basis} (bought {p.buy_date})"
            for s, p in account.positions.items()
        )
        or "(no positions)"
    )
    return (
        f"Account state:\n"
        f"- Cash: {account.cash:.2f}\n"
        f"- Equity: {equity:.2f}\n"
        f"- Positions:\n{positions_text}\n\n"
        f"Trading style for this tick: "
        f"{RISK_MODE_INSTRUCTIONS.get(config.risk_mode, RISK_MODE_INSTRUCTIONS['normal'])}\n\n"
        f"Signals and research for this tick:\n"
        + "\n\n".join(f"{s}:\n{signals[s]}\nResearch: {reports[s]}" for s in signals)
        + "\n\nOutput your decisions as strict JSON."
    )


@dataclass
class _TradeContext:
    """Everything a decision needs for rule enforcement."""

    account: PaperAccount
    config: object
    prices: dict[str, float]
    equity: float
    today: date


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
    tradable, why_not = is_symbol_tradable(symbol)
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

        tradable, _ = is_symbol_tradable(symbol)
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


def _tick_summary(account, equity: float, executed: list, blocked: list[dict]) -> dict:
    """Render the tick outcome returned to callers and logs."""
    return {
        "status": "ok",
        "executed": [
            {
                "action": t.action,
                "symbol": t.symbol,
                "shares": t.shares,
                "price": t.price,
                "pnl": t.realized_pnl,
                "reason": t.reason,
            }
            for t in executed
        ],
        "blocked": blocked,
        "equity": round(equity, 2),
        "cash": round(account.cash, 2),
    }


def rebuild_trader_memory(limit: int = 6) -> None:
    """Rebuild the decision agent's memory from the persisted trade ledger.

    Called at worker startup so the agent remembers its own decisions
    across server restarts. trades.json is the source of truth; each trade
    becomes one synthesized exchange in the buffer.
    """
    account = PaperAccount.load()
    memory = paper_trader.memory
    memory.clear()
    for trade in account.trades[-limit:]:
        memory.add(
            "user",
            f"[tick {trade.timestamp}] Account state and market signals "
            f"were provided; your decision is recorded below.",
        )
        memory.add(
            "assistant",
            f"Decision: {trade.action.upper()} {trade.symbol} "
            f"{trade.shares} shares @ {trade.price}. Reason: {trade.reason}",
        )
    if len(memory) > 0:
        logger.info("[paper] trader memory rebuilt from %d trade(s)", len(memory) // 2)


async def start_paper_trader() -> None:
    """Background worker: run a tick every check_interval_min minutes.

    The interval is re-read from config after every tick (callable interval
    on to_worker) -- changing check_interval_min in the UI takes effect
    without restarting the server.
    """

    async def _loop_tick() -> None:
        summary = await paper_tick()
        # Log EVERY tick -- a hold decision is a result, not silence
        if summary.get("executed"):
            logger.info("[paper] tick done -- %d trade(s) executed", len(summary["executed"]))
        elif summary.get("status") == "skipped":
            logger.info("[paper] tick skipped: %s", summary.get("reason"))
        elif summary.get("status") != "ok":
            # parse_error / no_data / error -- a malfunction, not a hold
            logger.warning("[paper] tick failed: %s", summary)
        elif summary.get("blocked"):
            logger.info(
                "[paper] tick done -- no trades, %d blocked: %s",
                len(summary["blocked"]),
                "; ".join(f"{b['symbol']}: {b['reason']}" for b in summary["blocked"][:3]),
            )
        else:
            logger.info("[paper] tick done -- no trades (agent held)")

    config = load_config()
    rebuild_trader_memory()  # survive restarts: memory <- trades.json
    logger.info(
        "[paper] paper trader starting -- interval=%smin, capital=%s",
        config.check_interval_min,
        config.initial_capital,
    )
    await kg.to_worker(
        _loop_tick,
        interval=lambda: load_config().check_interval_min * 60,
    )
