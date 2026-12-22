"""kitegen.graph — State machine for LLM agents.

Core API:
    graph = Graph()
    graph.add_node("classify", classify_fn)
    graph.add_edge("classify", "verify")
    graph.set_entry_point("classify")
    compiled = graph.compile(checkpointer=MemorySaver())
    result = await compiled.invoke({"input": "..."})

State is a plain dict. Nodes are async functions (state) -> state.
No TypedDict. No Annotated reducers. No Runnable abstractions.

The compiled runner lives in the private ``kitegen._runner`` module and is
re-exported here so ``Graph.compile()`` can construct it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from kitegen._runner import Agent, _current_node_name, _current_path, _stream_queue
from kitegen.core import Custom

if TYPE_CHECKING:
    from kitegen.checkpoint import Checkpointer

# ── Types ────────────────────────────────────────────────────────────────

NodeFn = Callable[[dict], Awaitable[dict]]
RouterFn = Callable[[dict], str]


async def stream_event(data: Any) -> None:
    """Emit custom data into the enclosing run's event stream.

    Call this inside a node function during ``invoke_stream()``.
    The data is yielded as a ``Custom`` event to the caller.

    If called outside of ``invoke_stream()`` (e.g., from ``invoke()``),
    this is a no-op.

    Usage:
        async for chunk in chat_stream(...):
            await stream_event({"type": "token", "content": chunk})
    """
    q = _stream_queue.get()
    if q is not None:
        await q.put(Custom(node=_current_node_name.get(), data=data, path=_current_path.get()))


# ── Graph Builder ────────────────────────────────────────────────────────


class Graph:
    """Declarative builder. Define nodes and edges, then compile()."""

    def __init__(self):
        self._nodes: dict[str, NodeFn] = {}
        self._edges: dict[str, str] = {}
        self._conditional_edges: dict[str, tuple[RouterFn, dict[str, str]]] = {}
        self._entry: str | None = None

    def add_node(self, name: str, fn: NodeFn) -> None:
        """Register a node function. Sync functions are auto-wrapped to async."""
        if not asyncio.iscoroutinefunction(fn):

            async def _wrapper(state: dict) -> dict:
                # fn is sync here (checked above); mypy only sees NodeFn
                return fn(state)  # type: ignore[return-value]

            self._nodes[name] = _wrapper
        else:
            self._nodes[name] = fn

    def add_edge(self, from_node: str, to_node: str) -> None:
        self._edges[from_node] = to_node

    def add_conditional_edges(
        self, from_node: str, router: RouterFn, mapping: dict[str, str]
    ) -> None:
        self._conditional_edges[from_node] = (router, mapping)

    def set_entry_point(self, name: str) -> None:
        self._entry = name

    def compile(self, checkpointer: Checkpointer | None = None) -> Agent:
        if self._entry is None:
            raise ValueError("No entry point set. Call set_entry_point().")
        return Agent(
            nodes=self._nodes,
            edges=self._edges,
            conditional_edges=self._conditional_edges,
            entry=self._entry,
            checkpointer=checkpointer,
        )
