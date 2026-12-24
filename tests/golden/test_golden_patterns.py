"""Golden-case runs: each pattern end-to-end, graded with kg.eval.

Fake LLMs return recorded transcripts of known-good runs; the eval
helpers then assert the quality contract of each pattern holds.
"""

import kitegen as kg
from kitegen.patterns import deep_research, plan_execute, react, reflection, router


class ScriptedLLM(kg.LLMAdapter):
    """Fake LLM that returns scripted string responses in order."""

    def __init__(self, responses: list[str]):
        self.responses = responses

    async def chat(self, messages, tools=None, **kwargs):
        content = self.responses.pop(0) if self.responses else "fallback"
        return kg.LLMResponse(content=content, usage=kg.Usage())


@kg.tool
def golden_search(query: str) -> list[dict]:
    """Search the web for a query."""
    slug = query.replace(" ", "_")
    return [{"title": f"Doc about {query}", "url": f"https://example.com/{slug}"}]


async def test_golden_deep_research_citations_are_honest():
    """A golden research run: every citation resolves, nothing fabricated."""
    report = (
        "Batteries are improving [S1] and supply chains follow [S2].\n\n"
        "Sources:\n"
        "[S1] Doc about battery advances -- https://example.com/battery_advances\n"
        "[S2] Doc about supply chain -- https://example.com/supply_chain"
    )
    llm = ScriptedLLM(
        [
            '{"queries": ["battery advances", "supply chain"]}',
            "battery facts",
            "supply facts",
            "combined synthesis",
            '{"gaps": []}',
            report,
        ]
    )
    flow = deep_research(llm=llm, search_tool=golden_search)

    state = await flow.run({"input": "battery supply chain landscape"})

    kg.eval.assert_run_clean(state)
    assert kg.eval.citation_accuracy(state["report"], state["findings"]) == 1.0
    assert not kg.eval.has_fabricated_sources(state["report"], state["findings"])


async def test_golden_plan_execute_covers_every_step():
    """A golden plan run: every planned step has a recorded result."""
    llm = ScriptedLLM(
        [
            '{"steps": ["gather data", "compare markets"]}',
            "data gathered",
            "markets compared",
            '{"replan": false, "final_answer": "US leads"}',
        ]
    )
    flow = plan_execute(llm=llm)

    state = await flow.run({"input": "compare Q3 revenue"})

    kg.eval.assert_run_clean(state)
    assert kg.eval.step_coverage(state) == 1.0


async def test_golden_reflection_makes_progress():
    """A golden reflection run: the critic scored at least one draft."""
    llm = ScriptedLLM(
        [
            "draft v1",
            '{"score": 5, "critique": "too vague"}',
            "draft v2",
            '{"score": 9, "critique": "good now"}',
        ]
    )
    flow = reflection(llm=llm, threshold=8)

    state = await flow.run({"input": "write a tagline"})

    kg.eval.assert_run_clean(state)
    assert kg.eval.reflection_progress(state)


async def test_golden_react_runs_clean():
    """A golden ReAct run: tool loop finishes with a clean state."""

    class ReactLLM(kg.LLMAdapter):
        """Scripted tool-call then final answer."""

        def __init__(self):
            self.responses = [
                kg.LLMResponse(
                    content=None,
                    tool_calls=[kg.ToolCall(id="c1", name="add", arguments={"a": 1, "b": 2})],
                    usage=kg.Usage(),
                ),
                kg.LLMResponse(content="The sum is 3.", usage=kg.Usage()),
            ]

        async def chat(self, messages, tools=None, **kwargs):
            return self.responses.pop(0)

    @kg.tool
    def add(a: int, b: int) -> int:
        """Add two numbers."""
        return a + b

    agent = react(llm=ReactLLM(), tools=[add], goal="compute sums")

    state = await agent.run({"input": "what is 1+2?"})

    kg.eval.assert_run_clean(state)
    assert state["output"] == "The sum is 3."


async def test_golden_router_runs_clean():
    """A golden router run: classification lands on a declared route."""
    flow = router(
        llm=ScriptedLLM(["research"]),
        routes={"research": "deep questions", "answer": "simple questions"},
    )

    state = await flow.run({"input": "map the battery supply chain"})

    kg.eval.assert_run_clean(state)
    assert state["route"] == "research"
