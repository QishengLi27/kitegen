"""Agent definitions for the kitegen stock analyst demo.

Three agents wired as a pipeline graph:
    research (market_researcher) -> strategy (trading_strategist) -> advice (portfolio_analyst)

Every strategy prompt requires BIDIRECTIONAL trade plans:
    - exit scenario (stop-loss / take-profit)
    - add-on scenario (trigger conditions + position sizing)
    - the conditions under which neither applies
"""

from __future__ import annotations

import contextlib

import kitegen as kg
from examples.stock_assistant.portfolio_tools import (  # noqa: F401 — re-exported
    get_my_position,
    list_my_positions,
    record_position,
    remove_position,
    set_stop_loss,
    set_take_profit,
)
from examples.stock_assistant.prompts import (
    BIDIRECTIONAL_PLAN,
    RISK_MODE_INSTRUCTIONS,  # noqa: F401
    _risk_personality,
)
from examples.stock_assistant.tools import (
    calculate_position_size,
    compute_signal,
    get_fundamentals,
    get_technical_summary,
    lookup_stock,
)


def _get_llm() -> kg.OpenAIAdapter:
    """Create the LLM adapter from env vars.

    Resolution order (all optional):
        LLM_API_KEY / OPENAI_API_KEY     -- API key
        LLM_API_BASE / OPENAI_BASE_URL   -- API base URL
        LLM_MODEL / OPENAI_MODEL         -- model name (default: gpt-4o)

    Example .env for DeepSeek:
        LLM_API_KEY=sk-...
        LLM_API_BASE=https://api.deepseek.com/v1
        LLM_MODEL=deepseek-v4-flash

    All agents share the module-level TokenTracker (llm_tracker) so token
    usage and cost aggregate across the whole pipeline.
    """
    return kg.OpenAIAdapter(tracker=llm_tracker)


# Shared across all agents -- every LLM call records usage here.
# Persisted to data/usage.json so usage survives server restarts.
llm_tracker = kg.TokenTracker()


def _load_usage_history() -> None:
    import json as _json
    from pathlib import Path as _Path

    path = _Path(__file__).parent / "data" / "usage.json"
    if path.exists():
        with contextlib.suppress(OSError, _json.JSONDecodeError):
            llm_tracker.load_records(_json.loads(path.read_text(encoding="utf-8")))


_load_usage_history()


def _make_analyst(risk_instruction: str, risk_personality: str) -> kg.Agent:
    """Portfolio analyst: the user-facing position advisor."""
    return kg.Agent(
        role="personal portfolio analyst",
        goal=(
            "Help the user make better trading decisions for stocks they own. "
            "When asked about a position, first fetch the user's holding details, "
            "then fetch price data, fundamentals, and technicals. "
            "Give specific, actionable suggestions for the coming days "
            "and the coming weeks, and explain your reasoning with numbers. "
            "If the user mentions a new trade or holding, use record_position to save it.\n\n"
            "IMPORTANT: when the user says they bought/hold/added shares, "
            "call record_position first, "
            "then acknowledge the saved position before analyzing.\n\n"
            "RISK MANAGEMENT: suggest concrete stop-loss and take-profit levels. "
            "If the user asks to set them (stop loss / take profit), "
            "call set_stop_loss or set_take_profit.\n\n"
            f"{risk_instruction}"
        ),
        personality=risk_personality,
        system_prompt=None,
        tools=[
            get_my_position,
            list_my_positions,
            record_position,
            remove_position,
            set_stop_loss,
            set_take_profit,
            calculate_position_size,
            compute_signal,
            lookup_stock,
            get_fundamentals,
            get_technical_summary,
        ],
        llm=_get_llm(),
        max_iterations=6,
    )


def _make_researcher(risk_instruction: str, risk_personality: str) -> kg.Agent:
    """Researcher: regime and key-level analysis for one company."""
    return kg.Agent(
        role="stock researcher",
        goal=(
            "Understand a company from price, fundamentals, and technicals. "
            "Identify the trend regime (bull/bear/range) and the key levels "
            "that would confirm or invalidate that regime. "
            "Always call compute_signal for a composite technical reading and "
            "cite its signal, confidence, and key levels.\n\n"
            f"{risk_instruction}"
        ),
        personality=f"{risk_personality} Cite numbers.",
        tools=[lookup_stock, get_fundamentals, get_technical_summary, compute_signal],
        llm=_get_llm(),
        max_iterations=4,
    )


def _make_strategist(risk_instruction: str, risk_personality: str) -> kg.Agent:
    """Strategist: turns research into concrete short-term plans."""
    return kg.Agent(
        role="trading strategist",
        goal=(
            "Turn research and portfolio context into concrete trading suggestions "
            "for the next few days and the next few weeks.\n\n"
            "Always call compute_signal before giving short-term advice. "
            "Base your stop-loss and take-profit levels on the key_levels it returns "
            "(or justify a deviation with numbers).\n\n"
            f"{risk_instruction}\n\n" + BIDIRECTIONAL_PLAN
        ),
        personality=f"{risk_personality} Always include exit AND add-on scenarios.",
        tools=[
            get_technical_summary,
            compute_signal,
            lookup_stock,
            calculate_position_size,
        ],
        llm=_get_llm(),
        max_iterations=3,
    )


def make_agents(risk_mode: str = "normal") -> tuple[kg.Agent, kg.Agent, kg.Agent]:
    """Build the three pipeline agents for a given risk mode.

    The returned agents have mode-specific goals and personalities so that
    conservative/normal/aggressive requests produce appropriately different
    advice. Tools pick up the same mode via the context-var set by the caller.
    """
    risk_instruction, risk_personality = _risk_personality(risk_mode)
    return (
        _make_analyst(risk_instruction, risk_personality),
        _make_researcher(risk_instruction, risk_personality),
        _make_strategist(risk_instruction, risk_personality),
    )


# Module-level normal-mode agents for backward compatibility.
portfolio_analyst, market_researcher, trading_strategist = make_agents("normal")


# Pipeline re-exports come last: pipeline.py imports make_agents from here.
from examples.stock_assistant.pipeline import (  # noqa: E402,F401
    PIPELINES,
    build_pipeline,
    get_pipeline,
    pipeline,
    pipeline_saver,
)
