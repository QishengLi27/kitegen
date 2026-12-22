"""Tests for parallel fan-out / fan-in graph nodes (Graph.add_parallel)."""

import asyncio

import pytest

import kitegen as kg


async def test_parallel_joins_results_in_order():
    """Branch return values join in input order under the `into` key."""

    async def double(state):
        return {"value": state["item"] * 2}

    g = kg.Graph()
    g.add_parallel("map", over="items", node=double, into="results")
    g.set_entry_point("map")

    result = await g.compile().invoke({"items": [1, 2, 3]})

    assert [r["value"] for r in result["results"]] == [2, 4, 6]


async def test_parallel_branches_run_concurrently():
    """All branches start before any can finish (proves overlap)."""
    all_started = asyncio.Event()
    started = 0

    async def branch(state):
        nonlocal started
        started += 1
        if started == 3:
            all_started.set()
        await asyncio.wait_for(all_started.wait(), timeout=1)
        return {"index": state["index"]}

    g = kg.Graph()
    g.add_parallel("fan", over="items", node=branch, into="out")
    g.set_entry_point("fan")

    result = await g.compile().invoke({"items": ["a", "b", "c"]})

    assert [r["index"] for r in result["out"]] == [0, 1, 2]


async def test_parallel_branch_events_carry_qualified_path():
    """Branch lifecycle events carry branch-qualified node and path."""

    async def branch(state):
        return {"ok": True}

    g = kg.Graph()
    g.add_parallel("fan", over="items", node=branch, into="out")
    g.set_entry_point("fan")

    events = []
    async for event in g.compile().invoke_stream({"items": ["a", "b"]}):
        events.append(event)

    starts = [e for e in events if isinstance(e, kg.NodeStart)]
    starts_by_node = {e.node: e for e in starts}
    assert "fan" in starts_by_node  # the parallel node itself
    assert starts_by_node["fan[0]"].path == "fan[0]"
    assert starts_by_node["fan[1]"].path == "fan[1]"
    ends = {e.node for e in events if isinstance(e, kg.NodeEnd)}
    assert {"fan[0]", "fan[1]"} <= ends


async def test_parallel_nested_agent_events_carry_branch_path():
    """Events from a nested Agent inside a branch carry the branch path."""

    class FakeLLM(kg.LLMAdapter):
        async def chat(self, messages, tools=None, **kwargs):
            return kg.LLMResponse(content=f"answer for {messages[-1].content}")

    agent = kg.Agent(role="searcher", goal="search", llm=FakeLLM())

    async def branch(state):
        return await agent.execute({"input": state["item"]}, state["_branch_ctx"])

    # Capture the branch context via a two-argument node function
    async def branch_with_ctx(state, ctx):
        state["_branch_ctx"] = ctx
        return await branch(state)

    g = kg.Graph()
    g.add_parallel("fan", over="items", node=branch_with_ctx, into="out")
    g.set_entry_point("fan")

    events = []
    async for event in g.compile().invoke_stream({"items": ["x", "y"]}):
        events.append(event)

    tokens = [e for e in events if isinstance(e, kg.TokenEvent)]
    assert {e.path for e in tokens} == {"fan[0]", "fan[1]"}


async def test_parallel_fail_fast_cancels_siblings():
    """fail_fast propagates the first error and cancels sibling branches."""
    cancelled = []

    async def branch(state):
        if state["item"] == "bad":
            raise RuntimeError("boom")
        try:
            await asyncio.sleep(10)
            return {"ok": True}  # pragma: no cover - cancelled before this
        except asyncio.CancelledError:
            cancelled.append(state["index"])
            raise

    g = kg.Graph()
    g.add_parallel("fan", over="items", node=branch, into="out")
    g.set_entry_point("fan")

    with pytest.raises(RuntimeError, match="boom"):
        await g.compile().invoke({"items": ["ok1", "bad", "ok2"]})

    assert sorted(cancelled) == [0, 2]


async def test_parallel_collect_errors_joins_failures_as_entries():
    """collect_errors turns failed branches into error entries; run completes."""

    async def branch(state):
        if state["item"] == "bad":
            raise ValueError("nope")
        return {"got": state["item"]}

    g = kg.Graph()
    g.add_parallel("fan", over="items", node=branch, into="out", on_error="collect_errors")
    g.set_entry_point("fan")

    result = await g.compile().invoke({"items": ["a", "bad", "c"]})

    out = result["out"]
    assert out[0] == {"got": "a"}
    assert out[1]["error"] == "nope"
    assert out[1]["item"] == "bad"
    assert out[1]["index"] == 1
    assert out[2] == {"got": "c"}
    assert result["_completed"] is True


async def test_parallel_requires_list_under_over_key():
    """Missing or non-list `over` key fails loudly."""

    async def branch(state):
        return state

    g = kg.Graph()
    g.add_parallel("fan", over="items", node=branch, into="out")
    g.set_entry_point("fan")

    with pytest.raises(ValueError, match="items"):
        await g.compile().invoke({"items": "not-a-list"})

    with pytest.raises(ValueError, match="items"):
        await g.compile().invoke({})


async def test_parallel_interrupt_in_branch_is_branch_failure():
    """interrupt() inside a branch is unsupported and becomes a failure."""

    async def branch(state):
        if state["item"] == "pause":
            await kg.interrupt("please")
        return {"got": state["item"]}

    g = kg.Graph()
    g.add_parallel("fan", over="items", node=branch, into="out", on_error="collect_errors")
    g.set_entry_point("fan")

    result = await g.compile().invoke({"items": ["a", "pause"]})

    out = result["out"]
    assert out[0] == {"got": "a"}
    assert "not supported" in out[1]["error"]


async def test_parallel_node_works_with_edges_and_routing():
    """A parallel node composes with plain edges and conditional routing."""

    async def start(state):
        return {**state, "items": [1, 2]}

    async def branch(state):
        return {"v": state["item"]}

    async def end(state):
        return {**state, "done": True}

    g = kg.Graph()
    g.add_node("start", start)
    g.add_parallel("fan", over="items", node=branch, into="out")
    g.add_node("end", end)
    g.set_entry_point("start")
    g.add_edge("start", "fan")
    g.add_edge("fan", "end")

    result = await g.compile().invoke({})

    assert [r["v"] for r in result["out"]] == [1, 2]
    assert result["done"] is True
