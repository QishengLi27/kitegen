"""Tests for kitegen.patterns.deep_research -- iterative research flow."""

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


def build(responses, **kwargs):
    return deep_research(llm=FakeLLM(responses), search_tool=fake_search, **kwargs)


async def test_deep_research_happy_path():
    """One round: plan, parallel search, synthesize, cited report."""
    flow = build(
        [
            '{"queries": ["topic A", "topic B"]}',
            "facts about A",
            "facts about B",
            "combined synthesis",
            '{"gaps": []}',
            "Report with [S1] and [S2].",
        ]
    )

    result = await flow.run({"input": "research topic"})

    assert result["depth"] == 1
    assert [f["query"] for f in result["findings"]] == ["topic A", "topic B"]
    sources = [s for f in result["findings"] for s in f["sources"]]
    assert [s["id"] for s in sources] == ["S1", "S2"]
    assert result["report"] == "Report with [S1] and [S2]."
    assert result["gaps"] == []


async def test_deep_research_gap_loop_runs_second_round():
    """Gaps found route back to the planner with depth incremented."""
    flow = build(
        [
            '{"queries": ["round1 query"]}',
            "round1 facts",
            "initial synthesis",
            '{"gaps": ["missing detail"]}',
            '{"queries": ["gap query"]}',
            "gap facts",
            "final synthesis",
            '{"gaps": []}',
            "final report",
        ]
    )

    result = await flow.run({"input": "research topic"})

    assert result["depth"] == 2
    assert [f["query"] for f in result["findings"]] == ["round1 query", "gap query"]
    assert result["report"] == "final report"


async def test_deep_research_breadth_caps_parallel_branches():
    """Only `breadth` queries are searched even if the planner emits more."""
    flow = build(
        [
            '{"queries": ["q1", "q2", "q3", "q4"]}',
            "facts 1",
            "facts 2",
            "synthesis",
            '{"gaps": []}',
            "report",
        ],
        breadth=2,
    )

    result = await flow.run({"input": "research topic"})

    assert result["queries"] == ["q1", "q2"]
    assert len(result["findings"]) == 2


async def test_deep_research_search_failure_still_ships_report():
    """collect_errors keeps a failed branch as an entry; the run completes."""

    @kg.tool
    def flaky_search(query: str) -> list[dict]:
        """Search that fails on one query."""
        if query == "bad":
            raise RuntimeError("search backend down")
        return [{"title": "Doc", "url": "https://example.com/doc"}]

    flow = deep_research(
        llm=FakeLLM(
            [
                '{"queries": ["good", "bad"]}',
                "good facts",
                "synthesis",
                '{"gaps": []}',
                "report despite failure",
            ]
        ),
        search_tool=flaky_search,
    )

    result = await flow.run({"input": "research topic"})

    assert result["report"] == "report despite failure"
    assert [f["query"] for f in result["findings"]] == ["good"]


async def test_deep_research_budget_cap_flags_state():
    """A tiny budget terminates the run gracefully with the flag set."""
    flow = build(['{"queries": ["q1"]}', "facts", "synthesis"])
    # Every FakeLLM call reports zero usage, so charge via a metering tool.
    # Instead, exhaust the budget with a pre-charged Budget object.
    budget = kg.Budget(tokens=0)

    result = await flow.run({"input": "research topic"}, budget=budget)

    assert result["budget_exceeded"] is True


async def test_deep_research_streams_branch_and_token_events():
    """Parallel branch events carry search_all[i] paths; tokens stream."""
    flow = build(
        [
            '{"queries": ["q1", "q2"]}',
            "facts 1",
            "facts 2",
            "synthesis",
            '{"gaps": []}',
            "report",
        ]
    )

    events = []
    async for event in flow.stream({"input": "research topic"}):
        events.append(event)

    starts = {e.node for e in events if isinstance(e, kg.NodeStart)}
    assert {"search_all", "search_all[0]", "search_all[1]"} <= starts
    tokens = [e for e in events if isinstance(e, kg.TokenEvent)]
    assert tokens, "expected TokenEvents from the internal agents"


async def test_deep_research_custom_searcher_override():
    """A custom searcher branch replaces the default search+summarize."""
    seen = []

    async def my_searcher(state, ctx):
        seen.append(state["item"])
        return {"query": state["item"], "summary": f"custom:{state['item']}", "sources": []}

    flow = build(
        ['{"queries": ["q1"]}', "synthesis", '{"gaps": []}', "report"],
        searcher=my_searcher,
    )

    result = await flow.run({"input": "research topic"})

    assert seen == ["q1"]
    assert result["findings"][0]["summary"] == "custom:q1"


async def test_deep_research_report_schema_structured_output():
    """report_schema parses the report into a structured object."""

    class Report:
        def __init__(self, title, body):
            self.title = title
            self.body = body

    flow = build(
        [
            '{"queries": ["q1"]}',
            "facts",
            "synthesis",
            '{"gaps": []}',
            '{"title": "Findings", "body": "All you need [S1]"}',
        ],
        report_schema=Report,
    )

    result = await flow.run({"input": "research topic"})

    assert isinstance(result["report"], Report)
    assert result["report"].title == "Findings"
