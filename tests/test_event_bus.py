"""Tests for the unified event bus (K1).

Covers: nested Agent events reaching the graph stream, hierarchical event
paths, arity-aware node functions, and early-close cancellation.
"""

import asyncio
import functools

import kitegen as kg


class FakeLLM(kg.LLMAdapter):
    """Fake LLM that returns predefined responses."""

    def __init__(self, responses: list[kg.LLMResponse]):
        self.responses = responses

    async def chat(
        self, messages, tools=None, model=None, temperature=None, max_tokens=None, **kwargs
    ):
        if not self.responses:
            return kg.LLMResponse(content="no more responses")
        return self.responses.pop(0)


def _tool_call_response(name: str, args: dict) -> kg.LLMResponse:
    return kg.LLMResponse(
        content=None,
        tool_calls=[kg.ToolCall(id="c1", name=name, arguments=args)],
        usage=kg.Usage(),
    )


def _text_response(content: str) -> kg.LLMResponse:
    return kg.LLMResponse(content=content, usage=kg.Usage())


@kg.tool
def add(a: int, b: int) -> str:
    """Add two numbers."""
    return str(a + b)


def _make_agent(llm: kg.LLMAdapter) -> kg.Agent:
    return kg.Agent(role="calculator", goal="do math", tools=[add], llm=llm)


async def test_nested_agent_tool_events_reach_graph_stream():
    """An Agent used as a graph node emits tool events into invoke_stream --
    no salvage hack (F1 regression guard)."""
    llm = FakeLLM([_tool_call_response("add", {"a": 1, "b": 2}), _text_response("3")])
    agent = _make_agent(llm)

    g = kg.Graph()
    g.add_node("calc", agent.execute)
    g.set_entry_point("calc")
    runner = g.compile()

    events = [e async for e in runner.invoke_stream({"input": "1+2"}, thread_id="t1")]

    tool_calls = [e for e in events if isinstance(e, kg.ToolCallEvent)]
    tool_results = [e for e in events if isinstance(e, kg.ToolResultEvent)]
    assert len(tool_calls) == 1 and tool_calls[0].tool == "add"
    assert len(tool_results) == 1 and tool_results[0].result == "3"
    # Events carry the graph node's path
    assert tool_calls[0].path == "calc"
    assert isinstance(events[-1], kg.Complete)


async def test_two_level_nesting_has_hierarchical_paths():
    """graph -> subgraph -> agent: paths nest (e.g. outer/inner/leaf)."""
    llm = FakeLLM([_tool_call_response("add", {"a": 2, "b": 3}), _text_response("5")])

    inner = kg.Graph()
    inner.add_node("leaf", _make_agent(llm).execute)
    inner.set_entry_point("leaf")
    inner_runner = inner.compile()

    outer = kg.Graph()
    outer.add_node("sub", inner_runner.execute)
    outer.set_entry_point("sub")
    outer_runner = outer.compile()

    events = [e async for e in outer_runner.invoke_stream({"input": "2+3"}, thread_id="t2")]

    tool_calls = [e for e in events if isinstance(e, kg.ToolCallEvent)]
    assert len(tool_calls) == 1
    assert tool_calls[0].path == "sub/leaf"

    starts = [e for e in events if isinstance(e, kg.NodeStart)]
    assert [e.path for e in starts] == ["sub", "sub/leaf"]


async def test_two_arg_node_receives_context_and_streams():
    """A two-argument node function gets the run Context and can stream."""

    async def node(state, context):
        context.stream(kg.Custom(node="n", data={"hello": "world"}))
        return state

    g = kg.Graph()
    g.add_node("n", node)
    g.set_entry_point("n")
    runner = g.compile()

    events = [e async for e in runner.invoke_stream({}, thread_id="t3")]

    customs = [e for e in events if isinstance(e, kg.Custom)]
    assert len(customs) == 1
    assert customs[0].data == {"hello": "world"}
    assert customs[0].path == "n"


async def test_one_arg_node_and_stream_event_still_work():
    """One-argument node functions keep working; stream_event lands too."""
    from kitegen.graph import stream_event

    async def node(state):
        await stream_event({"via": "stream_event"})
        return state

    g = kg.Graph()
    g.add_node("n", node)
    g.set_entry_point("n")
    runner = g.compile()

    events = [e async for e in runner.invoke_stream({}, thread_id="t4")]

    customs = [e for e in events if isinstance(e, kg.Custom)]
    assert len(customs) == 1
    assert customs[0].data == {"via": "stream_event"}
    assert customs[0].path == "n"


async def test_partial_and_bound_method_arities():
    """functools.partial and bound methods are arity-normalized."""
    from kitegen.core import as_executable

    async def two_args(state, context):
        return {**state, "arity": 2}

    partial_fn = functools.partial(two_args)
    runner = as_executable(partial_fn)
    result = await runner.run({})
    assert result["arity"] == 2

    class Holder:
        async def one_arg(self, state):
            return {**state, "arity": 1}

    bound = as_executable(Holder().one_arg)
    result = await bound.run({})
    assert result["arity"] == 1


async def test_early_stream_close_cancels_node_task():
    """Closing the stream mid-node cancels the in-flight node task."""
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def slow(state):
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return state

    g = kg.Graph()
    g.add_node("slow", slow)
    g.set_entry_point("slow")
    runner = g.compile()

    stream = runner.invoke_stream({}, thread_id="t5")
    first = await stream.__anext__()
    assert isinstance(first, kg.NodeStart)
    await started.wait()
    await stream.aclose()

    await asyncio.wait_for(cancelled.wait(), timeout=2)
