"""kitegen.graph -- State machine for LLM agents.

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
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from kitegen._runner import Agent, _current_node_name, _current_path, _stream_queue
from kitegen.core import ConfigError, Context, Custom, Runnable

if TYPE_CHECKING:
    from kitegen.checkpoint import Checkpointer

# -- Types ----------------------------------------------------------------

# Node callables are arity-aware: one argument receives just state, two
# arguments receive (state, Context). Runnables are also accepted.
NodeFn = Callable[[dict], Awaitable[dict]] | Callable[[dict, Context], Awaitable[dict]]
RouterFn = Callable[[dict], str]


@dataclass(frozen=True)
class ParallelSpec:
    """Configuration of a parallel fan-out node (see ``Graph.add_parallel``)."""

    over: str
    node: Any
    into: str
    on_error: Literal["fail_fast", "collect_errors"] = "fail_fast"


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


# -- Graph Builder --------------------------------------------------------


class Graph:
    """Declarative builder. Define nodes and edges, then compile()."""

    def __init__(self) -> None:
        """Create an empty graph; add nodes/edges, then ``compile()``."""
        self._nodes: dict[str, NodeFn] = {}
        self._edges: dict[str, str] = {}
        self._conditional_edges: dict[str, tuple[RouterFn, dict[str, str]]] = {}
        self._parallel: dict[str, ParallelSpec] = {}
        self._entry: str | None = None

    def add_node(self, name: str, fn: NodeFn) -> None:
        """Register a node function.

        Accepts async or sync callables (sync ones are auto-wrapped) and
        ``Runnable`` instances (e.g. a compiled sub-graph or a pattern
        factory's return value), which are delegated with their Context.
        """
        if isinstance(fn, Runnable):

            async def _delegating(state: dict, context: Context) -> dict:
                return await fn.execute(state, context)

            self._nodes[name] = _delegating
        elif not asyncio.iscoroutinefunction(fn):

            async def _wrapper(state: dict) -> dict:
                # fn is a sync 1-arg callable here (checked above)
                return fn(state)  # type: ignore[return-value,call-arg]

            self._nodes[name] = _wrapper
        else:
            self._nodes[name] = fn

    def add_edge(self, from_node: str, to_node: str) -> None:
        """Always transition from ``from_node`` to ``to_node``."""
        self._edges[from_node] = to_node

    def add_conditional_edges(
        self, from_node: str, router: RouterFn, mapping: dict[str, str]
    ) -> None:
        """Route from ``from_node`` via ``router(state)`` looked up in ``mapping``."""
        self._conditional_edges[from_node] = (router, mapping)

    def add_parallel(
        self,
        name: str,
        *,
        over: str,
        node: Any,
        into: str,
        on_error: Literal["fail_fast", "collect_errors"] = "fail_fast",
    ) -> None:
        """Register a parallel fan-out node.

        Fans out over the list under ``state[over]``, runs ``node``
        concurrently once per item, and joins the branch return values in
        input order into ``state[into]``. Branches receive
        ``{**state, "item", "index"}`` copies; they do not merge state back.

        ``on_error`` selects the failure policy: ``"fail_fast"`` cancels
        sibling branches and propagates the first error; ``"collect_errors"``
        turns a failed branch into an ``{"error", "item", "index"}`` entry
        and always completes the join.

        ``interrupt()`` inside a branch is not supported -- it is treated as
        a branch failure under both policies.

        Usage:
            graph.add_parallel(
                "search_all", over="queries", node=search_one,
                into="findings", on_error="collect_errors",
            )
        """
        if on_error not in ("fail_fast", "collect_errors"):
            raise ConfigError(f"Invalid on_error policy: {on_error!r}")
        self._parallel[name] = ParallelSpec(over=over, node=node, into=into, on_error=on_error)

    def set_entry_point(self, name: str) -> None:
        """Mark ``name`` as the first node executed on a run."""
        self._entry = name

    def compile(self, checkpointer: Checkpointer | None = None) -> Agent:
        """Build an immutable Runnable from the declared nodes and edges."""
        if self._entry is None:
            raise ConfigError("No entry point set. Call set_entry_point().")
        return Agent(
            nodes=self._nodes,
            edges=self._edges,
            conditional_edges=self._conditional_edges,
            parallel=self._parallel,
            entry=self._entry,
            checkpointer=checkpointer,
        )
