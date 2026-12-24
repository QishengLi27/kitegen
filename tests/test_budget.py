"""Tests for run-scoped token budgets (kg.Budget)."""

import kitegen as kg


class MeteredLLM(kg.LLMAdapter):
    """Fake LLM charging a fixed number of tokens per call."""

    def __init__(self, responses, tokens_per_call=100):
        self.responses = responses
        self.tokens_per_call = tokens_per_call
        self.calls = 0

    async def chat(self, messages, tools=None, **kwargs):
        self.calls += 1
        response = self.responses.pop(0) if self.responses else kg.LLMResponse(content="done")
        response.usage = kg.Usage(
            prompt_tokens=self.tokens_per_call // 2,
            completion_tokens=self.tokens_per_call // 2,
            total_tokens=self.tokens_per_call,
        )
        return response


def make_response(content=None, tool_calls=None):
    return kg.LLMResponse(content=content, tool_calls=tool_calls or [])


async def test_budget_terminates_agent_loop_gracefully():
    """The call that crosses the limit is accounted, then the run flags."""
    llm = MeteredLLM(
        [
            make_response(tool_calls=[kg.ToolCall(id="c1", name="tick", arguments={})]),
            make_response(tool_calls=[kg.ToolCall(id="c2", name="tick", arguments={})]),
            make_response(content="never reached"),
        ],
        tokens_per_call=100,
    )

    @kg.tool
    def tick() -> str:
        return "tock"

    agent = kg.Agent(role="ticker", goal="tick", tools=[tick], llm=llm)

    result = await agent.run({"input": "go"}, budget=250)

    # 100 + 200 fit; the third call lands at 300 > 250 and stops the loop.
    assert llm.calls == 3
    assert result["budget_exceeded"] is True
    assert "output" not in result


async def test_budget_terminates_graph_run_gracefully():
    """A graph run returns partial state with the flag instead of raising."""
    llm = MeteredLLM(
        [
            make_response(tool_calls=[kg.ToolCall(id="c1", name="tick", arguments={})]),
            make_response(content="never reached"),
        ],
        tokens_per_call=100,
    )

    @kg.tool
    def tick() -> str:
        return "tock"

    agent = kg.Agent(role="ticker", goal="tick", tools=[tick], llm=llm)

    async def prep(state):
        return {**state, "prepped": True}

    g = kg.Graph()
    g.add_node("prep", prep)
    g.add_node("work", agent.execute)
    g.set_entry_point("prep")
    g.add_edge("prep", "work")

    result = await g.compile().invoke({"input": "go"}, budget=150)

    assert result["budget_exceeded"] is True
    assert result["prepped"] is True  # results before the cap are intact


async def test_budget_int_shorthand():
    """An int is accepted as shorthand for Budget(tokens=int)."""
    llm = MeteredLLM([make_response(content="ok")], tokens_per_call=100)
    agent = kg.Agent(role="test", goal="test", llm=llm)

    result = await agent.run({"input": "hi"}, budget=50)

    assert result["budget_exceeded"] is True


async def test_budget_enforced_on_streaming_path():
    """Streaming usage (final chunk) is accounted exactly once and enforced."""

    class StreamLLM(kg.LLMAdapter):
        async def chat(self, messages, tools=None, **kwargs):
            raise AssertionError("streaming expected")

        async def chat_stream(self, messages, tools=None, **kwargs):
            yield kg.LLMStreamChunk(content="Hello")
            yield kg.LLMStreamChunk(
                usage=kg.Usage(prompt_tokens=100, completion_tokens=100, total_tokens=200)
            )

    agent = kg.Agent(role="test", goal="test", llm=StreamLLM())

    events = []
    state = {}
    async for event in agent.stream({"input": "hi"}, budget=100):
        if isinstance(event, dict):
            state = event
        else:
            events.append(event)

    assert state["budget_exceeded"] is True
    exceeded = [e for e in events if isinstance(e, kg.BudgetExceeded)]
    assert len(exceeded) == 1
    assert exceeded[0].used == 200
    assert exceeded[0].limit == 100


async def test_budget_propagates_into_nested_graph():
    """An inner graph's LLM calls draw from the outer run's budget."""
    inner_llm = MeteredLLM([make_response(content="inner answer")], tokens_per_call=100)
    inner_agent = kg.Agent(role="inner", goal="work", llm=inner_llm)

    inner = kg.Graph()
    inner.add_node("work", inner_agent.execute)
    inner.set_entry_point("work")
    inner_compiled = inner.compile()

    outer_llm = MeteredLLM([make_response(content="outer answer")], tokens_per_call=100)
    outer_agent = kg.Agent(role="outer", goal="work", llm=outer_llm)

    async def run_inner(state, ctx):
        return await inner_compiled.execute(state, ctx)

    g = kg.Graph()
    g.add_node("inner", run_inner)
    g.add_node("after", outer_agent.execute)
    g.set_entry_point("inner")
    g.add_edge("inner", "after")

    budget = kg.Budget(tokens=150)
    result = await g.compile().invoke({"input": "go"}, budget=budget)

    # Inner call lands at 100 (fits); the outer call crosses 150 -> 200.
    assert budget.used == 200
    assert result["budget_exceeded"] is True


async def test_budget_exceeded_event_on_invoke_stream():
    """invoke_stream emits a BudgetExceeded event with used/limit/path."""

    async def spender(state, ctx):
        ctx.budget.add(kg.Usage(prompt_tokens=60, completion_tokens=40, total_tokens=100))
        return state

    g = kg.Graph()
    g.add_node("spend", spender)
    g.set_entry_point("spend")

    events = []
    async for event in g.compile().invoke_stream({}, budget=50):
        events.append(event)

    exceeded = [e for e in events if isinstance(e, kg.BudgetExceeded)]
    assert len(exceeded) == 1
    assert exceeded[0].node == "spend"
    assert exceeded[0].used == 100
    assert exceeded[0].limit == 50
    assert exceeded[0].path == "spend"
