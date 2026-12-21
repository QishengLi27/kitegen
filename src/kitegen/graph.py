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
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from kitegen.core import (
    Complete,
    Context,
    Custom,
    Interrupt,
    InterruptError,
    LLMRetryableError,
    NodeEnd,
    NodeError,
    NodeStart,
    NodeTrace,
    as_executable,
)

if TYPE_CHECKING:
    from kitegen.checkpoint import Checkpointer

logger = logging.getLogger("kitegen")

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


_current_agent: contextvars.ContextVar[Agent] = contextvars.ContextVar("kitegen_agent")
_stream_queue: contextvars.ContextVar = contextvars.ContextVar("kitegen_stream_queue", default=None)
_current_node_name: contextvars.ContextVar[str] = contextvars.ContextVar(
    "kitegen_current_node", default=""
)
_current_path: contextvars.ContextVar[str] = contextvars.ContextVar(
    "kitegen_current_path", default=""
)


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


# ── Agent (Compiled Graph) ──────────────────────────────────────────────


class Agent:
    """Runnable agent. Execute the graph with invoke(), supports interrupt/resume."""

    def __init__(
        self,
        nodes: dict[str, NodeFn],
        edges: dict[str, str],
        conditional_edges: dict[str, tuple[RouterFn, dict[str, str]]],
        entry: str,
        checkpointer: Checkpointer | None = None,
    ):
        self._nodes = nodes
        self._edges = edges
        self._conditional = conditional_edges
        self._entry = entry
        self._checkpointer = checkpointer

    async def _execute_node(
        self,
        node_fn: NodeFn,
        state: dict[str, Any],
        ctx: Context,
        max_retries: int,
        trace: NodeTrace,
    ) -> tuple[dict[str, Any], Any]:
        """Execute a node with retry logic.

        The node is wrapped via ``as_executable`` and receives the run's
        Context — plain one-argument functions are untouched, two-argument
        functions get the Context, and Runnable nodes (e.g. Agent) receive
        the shared event bus directly.

        Returns:
            (state, interrupt_payload) — interrupt_payload is None on success,
            or the value passed to interrupt() if the node paused.
        """
        runner = as_executable(node_fn)
        for attempt in range(max_retries + 1):
            token = _current_agent.set(self)
            _current_node_name.set(ctx.node_name or "")
            _current_path.set(ctx.path)
            try:
                state = await runner.execute(state, ctx)
                trace.finished_at = time.time()
                return state, None
            except InterruptError as e:
                trace.finished_at = time.time()
                return state, e.payload
            except LLMRetryableError as e:
                if attempt == max_retries:
                    trace.error = str(e)
                    raise
                logger.warning(
                    "[kitegen] Node '%s' retry %d/%d: %s",
                    ctx.node_name,
                    attempt + 1,
                    max_retries,
                    e,
                )
                await asyncio.sleep(2**attempt)
            finally:
                _current_agent.reset(token)
        # The loop always returns or raises; mypy cannot prove it
        raise RuntimeError("unreachable: retry loop exited without result")

    def _emit(self, queue: asyncio.Queue | None, event: Any) -> None:
        """Queue an event for stream consumers (no-op outside streaming)."""
        if queue is not None:
            queue.put_nowait(event)

    async def _run(
        self,
        state: dict[str, Any],
        tid: str,
        max_retries: int = 2,
        queue: asyncio.Queue | None = None,
        parent_path: str = "",
    ) -> dict[str, Any]:
        """Execute the node chain, emitting events to ``queue`` when given.

        Shared by invoke() (no queue), invoke_stream() (queue + pump), and
        nested execute() (the parent's queue, path-qualified).
        """
        state.setdefault("_node_history", [])
        current: str | None = state.get("_resume_from") or self._entry
        state.pop("_resume_from", None)

        while current is not None:
            node_fn = self._nodes.get(current)
            if node_fn is None:
                raise ValueError(f"Node '{current}' not found")

            node_path = f"{parent_path}/{current}" if parent_path else current
            self._emit(queue, NodeStart(node=current, path=node_path))

            trace = NodeTrace(node=current, started_at=time.time())
            ctx = Context(
                thread_id=tid,
                node_name=current,
                path=node_path,
                _stream_queue=queue,
                _checkpointer=self._checkpointer,
            )
            try:
                state, interrupt_payload = await self._execute_node(
                    node_fn, state, ctx, max_retries, trace
                )
            except Exception as e:
                trace.error = str(e)
                self._emit(queue, NodeError(node=current, error=str(e), path=node_path))
                raise

            state["_node_history"].append(trace)

            if interrupt_payload is not None:
                state["_interrupted_at"] = current
                if self._checkpointer:
                    await self._checkpointer.save(state, tid)
                self._emit(
                    queue, Interrupt(node=current, payload=interrupt_payload, path=node_path)
                )
                return state

            self._emit(queue, NodeEnd(node=current, trace=trace, path=node_path))
            current = await self._next(current, state)

        state["_completed"] = True
        if self._checkpointer:
            await self._checkpointer.save(state, tid)
        return state

    async def execute(
        self, state: dict[str, Any], context: Context | None = None
    ) -> dict[str, Any]:
        """Run the graph as a nested Executable node.

        Without a context this behaves like ``invoke()``. When the graph is
        a node inside an outer run, the parent's context carries the shared
        event bus — every inner event lands in it with paths qualified by
        the parent's path (e.g. ``outer/inner_node``).
        """
        if context is None:
            return await self.invoke(state)
        tid = context.thread_id
        if self._checkpointer and not state.get("_resume_from"):
            saved = await self._checkpointer.load(tid)
            if saved:
                state = {**saved, **state}
                logger.info("[kitegen] Restored state: %s", tid)
        state["_thread_id"] = tid
        return await self._run(
            state,
            tid,
            queue=context._stream_queue,
            parent_path=context.path,
        )

    async def invoke(
        self,
        state: dict[str, Any],
        thread_id: str | None = None,
        max_retries: int = 2,
    ) -> dict[str, Any]:
        tid = thread_id or uuid.uuid4().hex[:12]

        # Checkpoint provides continuity, caller state provides new values.
        # Merge saved state under the new state — new keys win. This lets a
        # new turn with the same thread_id update state without losing what
        # previous runs produced. (resume() already loads + enriches state
        # before calling invoke and sets _resume_from.)
        if self._checkpointer and not state.get("_resume_from"):
            saved = await self._checkpointer.load(tid)
            if saved:
                state = {**saved, **state}
                logger.info("[kitegen] Restored state: %s", tid)

        state["_thread_id"] = tid
        return await self._run(state, tid, max_retries)

    # Complexity from the pump/cleanup bookkeeping; helpers land with the
    # P0.5 graph split (docs/superpowers/plans/2026-12-21-p0-kernel-hardening.md)
    async def invoke_stream(  # noqa: C901
        self,
        state: dict[str, Any],
        thread_id: str | None = None,
        max_retries: int = 2,
    ):
        """Execute the graph and yield events as they happen.

        Like ``invoke()``, but yields typed event objects instead of
        returning the final state. Inside nodes, call ``stream_event(data)``
        to push ``Custom`` events into this stream. Events from nested
        executables carry a hierarchical ``path`` (e.g. ``flow/sub_node``).

        Usage:
            async for event in agent.invoke_stream(state, thread_id="t1"):
                match event:
                    case NodeStart(node=name): ...
                    case NodeEnd(node=name): ...
                    case Custom(data=d): ...
                    case Interrupt(payload=p): ...
        """
        tid = thread_id or uuid.uuid4().hex[:12]

        # Same merge semantics as invoke(): checkpoint as base, new keys win
        if self._checkpointer and not state.get("_resume_from"):
            saved = await self._checkpointer.load(tid)
            if saved:
                state = {**saved, **state}
                logger.info("[kitegen] Restored state: %s", tid)

        state["_thread_id"] = tid

        q: asyncio.Queue = asyncio.Queue()
        token_q = _stream_queue.set(q)
        # Capture the generator's context now — when the caller closes the
        # stream early, the finally block runs in the caller's context and
        # ContextVar tokens must be reset in the context that created them.
        _cleanup_ctx = contextvars.copy_context()
        task: asyncio.Task | None = None
        getter: asyncio.Task | None = None

        def _reset_stream_var() -> None:
            _stream_queue.reset(token_q)

        try:
            task = asyncio.ensure_future(self._run(state, tid, max_retries, queue=q))
            interrupted = False

            while not task.done():
                getter = asyncio.ensure_future(q.get())
                done, pending = await asyncio.wait(
                    [task, getter], return_when=asyncio.FIRST_COMPLETED
                )
                if getter in done:
                    event = getter.result()
                    if isinstance(event, Interrupt):
                        interrupted = True
                    yield event
                if getter in pending:
                    getter.cancel()
                getter = None

            # Drain remaining events
            while not q.empty():
                event = q.get_nowait()
                if isinstance(event, Interrupt):
                    interrupted = True
                yield event

            task.result()  # propagate node errors after events are drained
            if not interrupted:
                yield Complete()
        finally:
            # Cleanup on any exit — also catches GeneratorExit from the
            # caller closing the stream mid-node
            if getter is not None and not getter.done():
                getter.cancel()
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    task.result()
            with contextlib.suppress(ValueError):
                # context may already be torn down
                _cleanup_ctx.run(_reset_stream_var)

    async def resume(self, data: Any, thread_id: str) -> dict[str, Any]:
        """Resume a graph paused by interrupt().

        The resume data is returned from the interrupt() call inside the node.
        Re-runs the interrupted node — the node is responsible for checking
        whether it already processed the data (e.g. via state.get('done')).
        """
        if self._checkpointer:
            state = await self._checkpointer.load(thread_id)
        else:
            raise ValueError("resume() requires a checkpointer")

        if not state:
            raise ValueError(f"No state found for thread '{thread_id}'")
        if not state.get("_interrupted_at"):
            raise ValueError("Graph was not interrupted. Nothing to resume.")

        # Mark that we should re-run the interrupted node
        state["_resume_from"] = state.pop("_interrupted_at")

        # Pass the resume data — accessible to the node
        state["_resume_data"] = data

        return await self.invoke(state, thread_id=thread_id)

    async def resume_stream(self, data: Any, thread_id: str):
        """Resume a paused graph, yielding streaming events.

        Streaming variant of ``resume()``. Reloads the checkpoint,
        passes resume data to the node, and yields events via
        ``invoke_stream()``.

        Usage:
            async for event in agent.resume_stream(decision, thread_id="t1"):
                ...
        """
        if not self._checkpointer:
            raise ValueError("resume_stream() requires a checkpointer")

        state = await self._checkpointer.load(thread_id)

        if not state:
            raise ValueError(f"No state found for thread '{thread_id}'")
        if not state.get("_interrupted_at"):
            raise ValueError("Graph was not interrupted. Nothing to resume.")

        state["_resume_from"] = state.pop("_interrupted_at")
        state["_resume_data"] = data

        async for event in self.invoke_stream(state, thread_id=thread_id):
            yield event

    async def _next(self, current: str, state: dict) -> str | None:
        if current in self._conditional:
            router, mapping = self._conditional[current]
            key = await router(state) if asyncio.iscoroutinefunction(router) else router(state)
            return mapping.get(key)
        return self._edges.get(current)
