"""Research -> strategy -> advice pipeline for the stock analyst demo.

Each stage is an adapter node that runs its agent and passes the output
to the next stage. One compiled pipeline per risk mode.
"""

from __future__ import annotations

import contextlib

import kitegen as kg
from examples.stock_assistant.agents import make_agents

# -- Multi-agent pipeline ----------------------------------------------------
#
# research -> strategy -> advice, wired as a kitegen Graph. Each stage is an
# adapter node that runs its agent and passes the output to the next stage.


def _stage_prompt(state: dict, extra: str) -> str:
    """Build a stage prompt: history as context, current question explicit."""
    question = str(state.get("user_message", "")).strip()
    history = str(state.get("history", "")).strip()
    parts = []
    if history:
        parts.append(history)
        parts.append(
            "The above is previous conversation for context only. "
            "Answer ONLY the current question below."
        )
    parts.append(f"Current question: {question}")
    if extra:
        parts.append(extra)
    return "\n\n".join(parts)


async def _research_node(state: dict, researcher: kg.Agent) -> dict:
    """Stage 1: market_researcher studies the company.

    Research reports are cached per symbol (TTL hours -- see demo.cache).
    The cache holds the research TEXT only; later stages still fetch fresh
    prices/indicators, so cached research never means stale advice.
    """
    from examples.stock_assistant.cache import cache_research, get_cached_research

    symbol = state.get("symbol")
    force = bool(state.get("force_research"))

    if symbol and not force:
        cached = get_cached_research(symbol)
        if cached:
            state["research"] = cached["report"]
            state["research_cached"] = True
            await kg.stream_event(
                {
                    "type": "stage",
                    "stage": "research",
                    "content": (
                        f"{cached['report']}\n\n"
                        f"(cached research report, generated {cached['generated_at']})"
                    ),
                }
            )
            return state

    result = await researcher.execute({"input": _stage_prompt(state, "")})
    state["research"] = result.get("output", "")
    state["research_cached"] = False

    if symbol:
        # cache is best-effort
        with contextlib.suppress(OSError):
            cache_research(symbol, state["research"])

    await kg.stream_event({"type": "stage", "stage": "research", "content": state["research"]})
    return state


async def _strategy_node(state: dict, strategist: kg.Agent) -> dict:
    """Stage 2: trading_strategist turns research into a strategy."""
    research = state.get("research", "")
    prompt = _stage_prompt(
        state,
        f"Research findings:\n{research}\n\n"
        f"Based on this research, give a concrete trading strategy "
        f"for the next few days and the next few weeks. "
        f"Follow the mandatory EXIT / ADD-ON / DO-NOTHING structure.",
    )
    result = await strategist.execute({"input": prompt})
    state["strategy"] = result.get("output", "")
    await kg.stream_event({"type": "stage", "stage": "strategy", "content": state["strategy"]})
    return state


async def _advice_node(state: dict, analyst: kg.Agent) -> dict:
    """Stage 3: portfolio_analyst gives personalized advice."""
    strategy = state.get("strategy", "")
    prompt = _stage_prompt(
        state,
        f"Strategy analysis:\n{strategy}\n\n"
        f"Check the user's positions, combine with the strategy, and give "
        f"personalized, actionable advice. Include the exit scenario, the "
        f"add-on scenario (with sizing), and the do-nothing zone. "
        f"Respond in the same language as the user's question.",
    )
    result = await analyst.execute({"input": prompt})
    state["output"] = result.get("output", "")
    return state


def build_pipeline(risk_mode: str = "normal") -> tuple[kg.Graph, kg.MemorySaver]:
    """Compile the research -> strategy -> advice graph for a risk mode.

    Returns the compiled pipeline and the checkpointer so callers can load
    final state by thread_id.

    The agents' goals/personalities embed the mode, but the tool thresholds
    (compute_signal, position sizing) read the risk-mode context var -- the
    caller must call demo.tools.set_risk_mode() in its own task so tools
    use the matching profile (demo.backend does this per request, the paper
    engine per tick).
    """
    analyst, researcher, strategist = make_agents(risk_mode)

    # Async closures -- plain lambdas would return coroutines, which the
    # graph (sync-wrapper path) cannot handle.
    async def _research_fn(state: dict) -> dict:
        return await _research_node(state, researcher)

    async def _strategy_fn(state: dict) -> dict:
        return await _strategy_node(state, strategist)

    async def _advice_fn(state: dict) -> dict:
        return await _advice_node(state, analyst)

    graph = kg.Graph()
    graph.add_node("research", _research_fn)
    graph.add_node("strategy", _strategy_fn)
    graph.add_node("advice", _advice_fn)
    graph.add_edge("research", "strategy")
    graph.add_edge("strategy", "advice")
    graph.set_entry_point("research")

    saver = kg.MemorySaver()
    return graph.compile(checkpointer=saver), saver


# One pipeline per risk mode, selected per request by /chat. Building all
# three up front keeps mode switching cheap while each keeps mode-specific
# agent goals/personalities.
PIPELINES: dict[str, tuple[kg.Graph, kg.MemorySaver]] = {
    mode: build_pipeline(mode) for mode in ("conservative", "normal", "aggressive")
}


def get_pipeline(risk_mode: str = "normal") -> tuple[kg.Graph, kg.MemorySaver]:
    """Return the compiled pipeline (+ saver) for a risk mode.

    Unknown modes fall back to normal.
    """
    mode = str(risk_mode).lower().strip()
    return PIPELINES.get(mode, PIPELINES["normal"])


# Module-level normal-mode pipeline for backward compatibility.
pipeline, pipeline_saver = get_pipeline("normal")
