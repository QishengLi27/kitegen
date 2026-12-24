"""Tests for kitegen.patterns.router -- LLM-based routing node."""

import pytest

import kitegen as kg
from kitegen.patterns import router


class FakeLLM(kg.LLMAdapter):
    """Fake LLM that returns one scripted classification response."""

    def __init__(self, content: str):
        self.content = content

    async def chat(self, messages, tools=None, **kwargs):
        return kg.LLMResponse(
            content=self.content,
            usage=kg.Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )


ROUTES = {
    "research": "deep multi-step questions",
    "answer": "simple factual questions",
}


async def test_router_selects_route():
    """A clean classification lands on the route key in state."""
    node = router(llm=FakeLLM("research"), routes=ROUTES)

    result = await node.run({"input": "map the solid-state battery supply chain"})

    assert result["route"] == "research"


async def test_router_parses_noisy_output():
    """Markdown fences and surrounding prose still resolve to a route."""
    node = router(llm=FakeLLM("```\nThe route is: answer\n```"), routes=ROUTES)

    result = await node.run({"input": "what is 2+2?"})

    assert result["route"] == "answer"


async def test_router_default_on_unclassifiable():
    """Garbage classification falls back to the default route."""
    node = router(llm=FakeLLM("I cannot decide"), routes=ROUTES, default="answer")

    result = await node.run({"input": "hmm"})

    assert result["route"] == "answer"


async def test_router_raises_without_default():
    """Unclassifiable input fails loudly when no default is set."""
    node = router(llm=FakeLLM("banana"), routes=ROUTES)

    with pytest.raises(ValueError, match="route"):
        await node.run({"input": "hmm"})


async def test_router_feeds_conditional_edges():
    """The route key drives graph conditional edges end to end."""
    g = kg.Graph()
    g.add_node("triage", router(llm=FakeLLM("research"), routes=ROUTES))

    async def research(state):
        return {**state, "handled_by": "research"}

    async def answer(state):
        return {**state, "handled_by": "answer"}

    g.add_node("research", research)
    g.add_node("answer", answer)
    g.set_entry_point("triage")
    g.add_conditional_edges(
        "triage", lambda s: s["route"], {"research": "research", "answer": "answer"}
    )

    result = await g.compile().invoke({"input": "deep question"})

    assert result["handled_by"] == "research"


async def test_router_charges_budget():
    """The classification call counts against the run's budget."""
    budget = kg.Budget(tokens=100)
    node = router(llm=FakeLLM("answer"), routes=ROUTES)

    await node.run({"input": "what is 2+2?"}, budget=budget)

    assert budget.used == 15
