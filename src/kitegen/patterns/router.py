"""kitegen.patterns.router -- LLM-based input router.

Usage:
    from kitegen.patterns import router

    g = kg.Graph()
    g.add_node("triage", router(llm=llm, routes={
        "research": "deep multi-step questions",
        "answer": "simple factual questions",
    }))
    g.add_node("research", deep_research(...))
    g.add_node("answer", react(...))
    g.add_conditional_edges("triage", lambda s: s["route"], {
        "research": "research",
        "answer": "answer",
    })
"""

from __future__ import annotations

import re
from typing import Any

from kitegen.core import ConfigError, Context, Runnable, as_executable
from kitegen.llm import LLMAdapter, Message

DEFAULT_ROUTER_PROMPT = (
    "You are a router. Classify the user's request into exactly one of the "
    "following routes.\n\n"
    "Routes:\n"
    "{routes}\n\n"
    "Reply with only the route name -- no explanation, no punctuation."
)


def router(
    *,
    llm: LLMAdapter,
    routes: dict[str, str],
    default: str | None = None,
    route_key: str = "route",
    prompt: str | None = None,
    input_key: str = "input",
) -> Runnable:
    """Build a router node: classify input into a route key via one LLM call.

    The chosen route is written to ``state[route_key]`` for use with
    ``add_conditional_edges``. Unparseable or unknown classifications fall
    back to ``default``; without a default a ``ValueError`` is raised
    (fail loudly).

    Args:
        llm: Adapter used for the single classification call.
        routes: Route name -> description of what belongs there.
        default: Fallback route for unclassifiable input; None to raise.
        route_key: State key that receives the chosen route.
        prompt: Override for the classification prompt (must keep the
            ``{routes}`` placeholder semantics).
        input_key: State key to read the input text from.

    Returns:
        A Runnable node -- runnable standalone or as a graph node.
    """
    template = prompt or DEFAULT_ROUTER_PROMPT
    route_lines = "\n".join(f"- {name}: {desc}" for name, desc in routes.items())
    system_prompt = template.replace("{routes}", route_lines)

    async def _route(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
        if ctx.budget is not None:
            ctx.budget.check()
        messages = [
            Message(role="system", content=system_prompt),
            Message(role="user", content=str(state.get(input_key, ""))),
        ]
        response = await llm.chat(messages)
        if ctx.budget is not None:
            ctx.budget.add(response.usage)

        route = _parse_route(response.content or "", routes)
        if route is None:
            if default is None:
                raise ConfigError(
                    f"Router could not classify the response into a known "
                    f"route: {response.content!r}"
                )
            route = default
        state[route_key] = route
        return state

    return as_executable(_route)


def _parse_route(content: str, routes: dict[str, str]) -> str | None:
    """Extract a route name from raw LLM output (tolerant of fences/noise)."""
    text = re.sub(r"^```[a-z]*\s*|\s*```$", "", content.strip(), flags=re.MULTILINE)
    text = text.strip().strip("`").strip()
    lowered = text.lower()
    for key in routes:
        if key.lower() == lowered:
            return key
    for key in routes:
        if re.search(rf"\b{re.escape(key.lower())}\b", lowered):
            return key
    return None
