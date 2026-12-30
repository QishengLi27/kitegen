"""Tests for paper-trading human approval flow (paper_approvals + engine gate)."""

import asyncio

import pytest

from examples.stock_assistant.paper import PaperAccount, PaperPosition
from examples.stock_assistant.paper_approvals import clear_pending, load_pending


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """Isolate paper data dir + patch signal/LLM/research dependencies."""
    monkeypatch.setattr("examples.stock_assistant.paper.DATA_DIR", tmp_path)
    monkeypatch.setattr("examples.stock_assistant.paper_engine.compute_signal", _FakeSignal())
    monkeypatch.setattr(
        "examples.stock_assistant.paper_engine.is_symbol_tradable",
        lambda symbol, now=None: (True, ""),
    )
    monkeypatch.setattr(
        "examples.stock_assistant.paper_research.get_cached_research",
        lambda symbol: {"report": "cached", "generated_at": "2026-08-17T10:00:00"},
    )
    monkeypatch.setattr(
        "examples.stock_assistant.paper_research.cache_research", lambda symbol, report: None
    )
    return monkeypatch


class _FakeSignal:
    async def invoke(self, arguments, context):
        return "Signal: neutral\nConfidence: 0.0"


class _CountingTrader:
    """Fake decision agent -- returns fixed decisions, counts run() calls."""

    def __init__(self, decisions):
        self.output = decisions
        self.calls = 0

    async def run(self, state):
        self.calls += 1
        return {"output": self.output}


def _setup(monkeypatch, decisions, require_approval):
    """Wire trader decisions, prices, and config; return the trader fake."""
    from examples.stock_assistant.paper import PaperConfig, save_config
    from examples.stock_assistant.paper_engine import TradeDecisions

    trader = _CountingTrader(TradeDecisions(decisions=decisions))
    monkeypatch.setattr("examples.stock_assistant.paper_engine.paper_trader", trader)
    monkeypatch.setattr(
        "examples.stock_assistant.paper_engine._fetch_all",
        lambda symbols, timeout=15.0: {s: {"price": 10.0, "chg": 0.0} for s in symbols},
    )
    save_config(PaperConfig(enabled_symbols=["TEST"], require_approval=require_approval))
    acct = PaperAccount()
    acct.cash = 100_000
    acct.save()
    return trader


def _buy(symbol="TEST", shares=100):
    from examples.stock_assistant.paper_engine import TradeDecision

    return TradeDecision(symbol=symbol, action="buy", shares=shares, reason="test buy")


def test_flag_off_executes_immediately(isolated, monkeypatch):
    """Default config: decisions execute in the tick, no pending record."""
    from examples.stock_assistant.paper_engine import paper_tick

    _setup(monkeypatch, [_buy()], require_approval=False)
    summary = asyncio.run(paper_tick(force=True))

    assert summary["status"] == "ok"
    assert len(summary["executed"]) == 1
    assert load_pending() is None


def test_tick_creates_pending_and_executes_nothing(isolated, monkeypatch):
    """With require_approval, proposals park; the account is untouched."""
    from examples.stock_assistant.paper_engine import paper_tick

    _setup(monkeypatch, [_buy()], require_approval=True)
    summary = asyncio.run(paper_tick(force=True))

    assert summary["status"] == "awaiting_approval"
    assert summary["executed"] == []
    pending = load_pending()
    assert pending is not None
    assert pending.id == summary["pending_id"]
    assert [d["symbol"] for d in pending.decisions] == ["TEST"]
    assert PaperAccount.load().cash == 100_000


def test_pending_survives_reload(isolated, monkeypatch):
    """The pending record is durable across a fresh load."""
    from examples.stock_assistant.paper_engine import paper_tick

    _setup(monkeypatch, [_buy(shares=50)], require_approval=True)
    asyncio.run(paper_tick(force=True))

    reloaded = load_pending()
    assert reloaded is not None
    assert reloaded.decisions[0]["shares"] == 50


def test_pending_blocks_agent_calls(isolated, monkeypatch):
    """While a decision set awaits approval, ticks never call the LLM."""
    from examples.stock_assistant.paper_engine import paper_tick

    trader = _setup(monkeypatch, [_buy()], require_approval=True)
    asyncio.run(paper_tick(force=True))
    assert trader.calls == 1

    summary = asyncio.run(paper_tick(force=True))
    assert summary["status"] == "awaiting_approval"
    assert trader.calls == 1  # no second agent run


def test_stops_still_sweep_while_pending(isolated, monkeypatch):
    """A pending approval never delays the forced stop-loss sweep."""
    from examples.stock_assistant.paper_approvals import save_pending
    from examples.stock_assistant.paper_engine import paper_tick

    _setup(monkeypatch, [], require_approval=True)
    acct = PaperAccount.load()
    acct.positions["TEST"] = PaperPosition(
        symbol="TEST", shares=100, cost_basis=100.0, buy_date="2026-08-10"
    )
    acct.save()
    save_pending([{"symbol": "TEST", "action": "buy", "shares": 10, "reason": "x"}], 100_000)
    monkeypatch.setattr(
        "examples.stock_assistant.paper_engine._fetch_all",
        lambda symbols, timeout=15.0: {s: {"price": 80.0, "chg": 0.0} for s in symbols},
    )

    summary = asyncio.run(paper_tick(force=True))

    assert summary["status"] == "awaiting_approval"
    sells = [t for t in summary["executed"] if t["action"] == "sell"]
    assert len(sells) == 1  # stop-loss fired despite the pending approval
    assert "TEST" not in PaperAccount.load().positions
    clear_pending()


def test_approve_all_executes_at_fresh_prices(isolated, monkeypatch):
    """Resolving executes every decision at resolve-time prices."""
    from examples.stock_assistant.paper_engine import paper_tick, resolve_pending

    _setup(monkeypatch, [_buy(shares=100)], require_approval=True)
    asyncio.run(paper_tick(force=True))
    monkeypatch.setattr(
        "examples.stock_assistant.paper_engine._fetch_all",
        lambda symbols, timeout=15.0: {s: {"price": 12.0, "chg": 0.0} for s in symbols},
    )

    summary = asyncio.run(resolve_pending(None))

    assert summary["status"] == "resolved"
    assert summary["executed"][0]["price"] == 12.0  # fresh, not proposal price
    assert PaperAccount.load().positions["TEST"].shares == 100
    assert load_pending() is None


def test_approve_subset_skips_rest(isolated, monkeypatch):
    """Only the approved indices execute; the rest are rejected."""
    from examples.stock_assistant.paper_engine import paper_tick, resolve_pending

    _setup(monkeypatch, [_buy("TEST", 100), _buy("AAA", 50)], require_approval=True)
    asyncio.run(paper_tick(force=True))

    summary = asyncio.run(resolve_pending([1]))

    assert [t["symbol"] for t in summary["executed"]] == ["AAA"]
    account = PaperAccount.load()
    assert "TEST" not in account.positions
    assert load_pending() is None


def test_resolve_without_pending_is_noop(isolated, monkeypatch):
    """Resolving with nothing pending reports cleanly."""
    from examples.stock_assistant.paper_engine import resolve_pending

    _setup(monkeypatch, [], require_approval=True)
    assert asyncio.run(resolve_pending(None))["status"] == "no_pending"


def test_reject_clears_without_mutation(isolated, monkeypatch):
    """Rejecting discards the record and leaves the account alone."""
    from examples.stock_assistant.paper_engine import paper_tick

    _setup(monkeypatch, [_buy()], require_approval=True)
    asyncio.run(paper_tick(force=True))

    clear_pending()

    assert load_pending() is None
    account = PaperAccount.load()
    assert account.cash == 100_000
    assert account.positions == {}
