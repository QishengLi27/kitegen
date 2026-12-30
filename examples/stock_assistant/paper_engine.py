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
import logging
from datetime import date
from types import SimpleNamespace

import kitegen as kg
from examples.stock_assistant.agents import RISK_MODE_INSTRUCTIONS, _get_llm
from examples.stock_assistant.monitor import _fetch_all
from examples.stock_assistant.paper import (
    PaperAccount,
    get_universe,
    is_symbol_tradable,
    is_trading_time,
    load_config,
)
from examples.stock_assistant.paper_approvals import (
    clear_pending,
    decision_to_dict,
    load_pending,
    save_pending,
)
from examples.stock_assistant.paper_research import _ensure_research
from examples.stock_assistant.paper_rules import (
    _apply_decision,
    _forced_stop_losses,
    _TradeContext,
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

    # Human-in-the-loop: while a decision set awaits approval, never ask
    # the agent again (no LLM spend) -- sweep stops and report the wait.
    if config.require_approval:
        pending = load_pending()
        if pending is not None:
            logger.info("[paper] awaiting approval %s -- agent skipped", pending.id)
            return _sweep_and_summarize(account, config, prices, pending.id)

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

    # Human-in-the-loop: park the proposals for a human; stops still run.
    if config.require_approval and decisions:
        pending = save_pending([decision_to_dict(d) for d in decisions], equity)
        logger.info("[paper] %d decision(s) await approval: %s", len(decisions), pending.id)
        return _sweep_and_summarize(account, config, prices, pending.id)

    # 4. Execute with rule enforcement, then forced stop-loss sweeps
    tctx = _TradeContext(
        account=account,
        config=config,
        prices=prices,
        equity=equity,
        today=date.today(),
        tradable=is_symbol_tradable,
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


def _sweep_and_summarize(account, config, prices: dict[str, float], pending_id: str) -> dict:
    """Run only the stop-loss sweep, persist, and summarize the wait.

    Safety invariant: forced stops are agent-independent protection and
    run in every tick -- a pending human approval never delays them.
    """
    equity = account.equity(prices)
    tctx = _TradeContext(
        account=account,
        config=config,
        prices=prices,
        equity=equity,
        today=date.today(),
        tradable=is_symbol_tradable,
    )
    executed: list = []
    blocked: list[dict] = []
    _forced_stop_losses(tctx, executed, blocked)
    account.snapshot(prices)
    account.save()
    summary = _tick_summary(account, equity, executed, blocked)
    summary["status"] = "awaiting_approval"
    summary["pending_id"] = pending_id
    return summary


async def resolve_pending(indices: list[int] | None = None) -> dict:
    """Execute the approved subset of pending decisions at fresh prices.

    ``indices`` picks decisions by position in the pending record;
    ``None`` approves all. Unlisted decisions are treated as rejected.
    Serialized with ticks under the same lock -- a tick and a resolve
    must never interleave account mutations.
    """
    async with _tick_lock:
        return await _resolve_pending_locked(indices)


async def _resolve_pending_locked(indices: list[int] | None) -> dict:
    pending = load_pending()
    if pending is None:
        return {"status": "no_pending"}
    config = load_config()
    account = PaperAccount.load()
    chosen = _select_decisions(pending.decisions, indices)

    # Fresh prices only: proposal-time quotes are stale by approval time.
    symbols = sorted({d["symbol"] for d in chosen} | set(account.positions))
    fetched = _fetch_all(symbols) if symbols else {}
    prices = {s: d["price"] for s, d in fetched.items() if d}

    equity = account.equity(prices)
    tctx = _TradeContext(
        account=account,
        config=config,
        prices=prices,
        equity=equity,
        today=date.today(),
        tradable=is_symbol_tradable,
    )
    executed: list = []
    blocked: list[dict] = []
    for d in chosen:
        trade, entry = _apply_decision(SimpleNamespace(**d), tctx)
        if trade is not None:
            executed.append(trade)
        if entry is not None:
            blocked.append(entry)
    _forced_stop_losses(tctx, executed, blocked)

    account.snapshot(prices)
    account.save()
    clear_pending()
    summary = _tick_summary(account, equity, executed, blocked)
    summary["status"] = "resolved"
    summary["pending_id"] = pending.id
    return summary


def _select_decisions(decisions: list[dict], indices: list[int] | None) -> list[dict]:
    """Pick the approved subset; ``None`` means all."""
    if indices is None:
        return decisions
    wanted = set(indices)
    return [d for i, d in enumerate(decisions) if i in wanted]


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
