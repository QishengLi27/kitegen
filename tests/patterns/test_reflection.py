"""Tests for kitegen.patterns.reflection -- generator/critic loop."""

import pytest

import kitegen as kg
from kitegen.patterns import reflection


class FakeLLM(kg.LLMAdapter):
    """Fake LLM that returns scripted responses in order."""

    def __init__(self, responses: list[str]):
        self.responses = responses

    async def chat(self, messages, tools=None, **kwargs):
        content = self.responses.pop(0) if self.responses else "fallback"
        return kg.LLMResponse(content=content, usage=kg.Usage())


async def test_reflection_passes_on_first_try():
    """A score above the threshold ends the loop after one round."""
    llm = FakeLLM(["draft v1", '{"score": 9, "critique": "minor polish"}'])
    flow = reflection(llm=llm, threshold=8)

    result = await flow.run({"input": "write a tagline"})

    assert result["output"] == "draft v1"
    assert result["iterations"] == 1
    assert result["score"] == 9


async def test_reflection_improves_then_passes():
    """A low score routes back to the generator with the critique."""
    llm = FakeLLM(
        [
            "draft v1",
            '{"score": 5, "critique": "too vague"}',
            "draft v2",
            '{"score": 9, "critique": "good now"}',
        ]
    )
    flow = reflection(llm=llm, threshold=8)

    result = await flow.run({"input": "write a tagline"})

    assert result["output"] == "draft v2"
    assert result["iterations"] == 2
    assert result["critique"] == "good now"


async def test_reflection_respects_max_iterations():
    """The loop stops at the cap even when the score stays low."""
    llm = FakeLLM(
        [
            "draft v1",
            '{"score": 1, "critique": "bad"}',
            "draft v2",
            '{"score": 1, "critique": "still bad"}',
            "draft v3",
            '{"score": 1, "critique": "hopeless"}',
        ]
    )
    flow = reflection(llm=llm, threshold=8, max_iterations=3)

    result = await flow.run({"input": "write a tagline"})

    assert result["iterations"] == 3
    assert result["output"] == "draft v3"


async def test_reflection_unparseable_critic_fails_loudly():
    """A non-JSON critic verdict raises ValueError."""
    llm = FakeLLM(["draft v1", "I think it is fine, maybe a 7?"])
    flow = reflection(llm=llm)

    with pytest.raises(ValueError, match="verdict"):
        await flow.run({"input": "write a tagline"})


async def test_reflection_events_carry_node_names():
    """Streaming shows generator/critic nodes in order."""
    llm = FakeLLM(["draft v1", '{"score": 9, "critique": "ok"}'])
    flow = reflection(llm=llm)

    events = []
    async for event in flow.stream({"input": "write a tagline"}):
        events.append(event)

    starts = [e.node for e in events if isinstance(e, kg.NodeStart)]
    assert starts == ["generator", "critic", "finalize"]
