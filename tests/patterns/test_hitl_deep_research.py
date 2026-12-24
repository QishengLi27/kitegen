"""Tests for deep_research HITL tier -- per-round query approval."""

import pytest

import kitegen as kg
from kitegen.patterns import deep_research


class FakeLLM(kg.LLMAdapter):
    """Fake LLM that returns scripted responses in order."""

    def __init__(self, responses: list[str]):
        self.responses = responses

    async def chat(self, messages, tools=None, **kwargs):
        content = self.responses.pop(0) if self.responses else "fallback"
        return kg.LLMResponse(content=content, usage=kg.Usage())


@kg.tool
def fake_search(query: str) -> list[dict]:
    """Search the web for a query."""
    slug = query.replace(" ", "_")
    return [{"title": f"Doc about {query}", "url": f"https://example.com/{slug}"}]


def build(responses):
    return deep_research(
        llm=FakeLLM(responses),
        search_tool=fake_search,
        hitl="plan",
        checkpointer=kg.MemorySaver(),
    )


async def test_hitl_requires_checkpointer():
    """hitl without a checkpointer cannot resume -- fail at build time."""
    with pytest.raises(kg.ConfigError, match="checkpointer"):
        deep_research(llm=FakeLLM([]), search_tool=fake_search, hitl="plan")


async def test_hitl_plan_interrupt_payload():
    """The interrupt payload carries kind, depth, and the round's queries."""
    flow = build(['{"queries": ["q1", "q2"]}'])

    payload = None
    async for event in flow.invoke_stream({"input": "topic"}, thread_id="t1"):
        if isinstance(event, kg.Interrupt):
            payload = event.payload

    assert payload == {"kind": "queries", "depth": 1, "queries": ["q1", "q2"]}


async def test_hitl_plan_approve_runs_round():
    """Approving the queries runs the round and finishes the report."""
    flow = build(
        [
            '{"queries": ["q1"]}',
            "facts",
            "synthesis",
            '{"gaps": []}',
            "report",
        ]
    )

    interrupted = await flow.invoke({"input": "topic"}, thread_id="t2")
    assert interrupted["_interrupted_at"] == "approve_queries"

    result = await flow.resume({"approved": True}, thread_id="t2")
    assert result["report"] == "report"
    assert [f["query"] for f in result["findings"]] == ["q1"]


async def test_hitl_plan_edited_queries_are_searched():
    """An approved resume may replace the round's queries."""
    flow = build(
        [
            '{"queries": ["q1", "q2"]}',
            "facts",
            "synthesis",
            '{"gaps": []}',
            "report",
        ]
    )

    await flow.invoke({"input": "topic"}, thread_id="t3")
    result = await flow.resume({"approved": True, "queries": ["edited q"]}, thread_id="t3")

    assert [f["query"] for f in result["findings"]] == ["edited q"]


async def test_hitl_plan_reject_ends_run():
    """Rejecting the queries ends the run before any search executes."""
    flow = build(['{"queries": ["q1"]}', "report from nothing"])

    await flow.invoke({"input": "topic"}, thread_id="t4")
    result = await flow.resume({"approved": False}, thread_id="t4")

    assert result["_hitl_rejected"] is True
    assert result["hitl_rejection"]["kind"] == "queries"
    assert result.get("findings", []) == []
    assert result["report"] == "report from nothing"


async def test_hitl_plan_second_round_requires_new_approval():
    """The gap loop routes back to the planner, which interrupts again."""
    flow = build(
        [
            '{"queries": ["round1"]}',
            "facts 1",
            "synthesis 1",
            '{"gaps": ["more"]}',
            '{"queries": ["round2"]}',
            "facts 2",
            "synthesis 2",
            '{"gaps": []}',
            "final report",
        ]
    )

    await flow.invoke({"input": "topic"}, thread_id="t5")
    state = await flow.resume({"approved": True}, thread_id="t5")
    assert state["_interrupted_at"] == "approve_queries"  # round 2 approval

    result = await flow.resume({"approved": True}, thread_id="t5")
    assert result["depth"] == 2
    assert result["report"] == "final report"
