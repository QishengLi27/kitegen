"""kitegen._runner -- Compiled graph runner (private module).

Holds the ``Agent`` produced by ``Graph.compile()`` plus the ContextVars
that carry per-run streaming state. Not part of the public API -- import
``Graph`` and ``stream_event`` from ``kitegen.graph`` instead.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import time
import uuid
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from kitegen.core import (
    Budget,
    BudgetExceeded,
    BudgetExceededError,
    Complete,
    ConfigError,
    Context,
    Interrupt,
    InterruptError,
    KitegenError,
    LLMRetryableError,
    NodeEnd,
    NodeError,
    NodeStart,
    NodeTrace,
    Runnable,
    as_budget,
    as_executable,
)

if TYPE_CHECKING:
    from kitegen.checkpoint import Checkpointer
    from kitegen.graph import NodeFn, ParallelSpec, RouterFn

logger = logging.getLogger("kitegen")

# Per-run streaming state, set by the runner and read by stream_event().
_current_agent: contextvars.ContextVar[Agent] = contextvars.ContextVar("kitegen_agent")
_stream_queue: contextvars.ContextVar = contextvars.ContextVar("kitegen_stream_queue", default=None)
_current_node_name: contextvars.ContextVar[str] = contextvars.ContextVar(
    "kitegen_current_node", default=""
)
_current_path: contextvars.ContextVar[str] = contextvars.ContextVar(
    "kitegen_current_path", default=""
)


class Agent(Runnable):
    """Runnable compiled graph.

    Execute with ``invoke()``/``invoke_stream()`` (checkpoint-aware), with
    the ``Runnable`` conveniences ``run()``/``stream()``, or nested as a
    graph node via ``execute()``. Supports interrupt/resume.
    """

    def __init__(
        self,
        nodes: dict[str, NodeFn],
        edges: dict[str, str],
        conditional_edges: dict[str, tuple[RouterFn, dict[str, str]]],
        entry: str,
        parallel: dict[str, ParallelSpec] | None = None,
        checkpointer: Checkpointer | None = None,
    ):
        self._nodes = nodes
        self._edges = edges
        self._conditional = conditional_edges
        self._parallel = parallel or {}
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
        Context -- plain one-argument functions are untouched, two-argument
        functions get the Context, and Runnable nodes (e.g. Agent) receive
        the shared event bus directly.

        Returns:
            (state, interrupt_payload) -- interrupt_payload is None on success,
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
        raise KitegenError("unreachable: retry loop exited without result")

    def _emit(self, queue: asyncio.Queue | None, event: Any) -> None:
        """Queue an event for stream consumers (no-op outside streaming)."""
        if queue is not None:
            queue.put_nowait(event)

    async def _run_parallel(
        self,
        spec: ParallelSpec,
        state: dict[str, Any],
        ctx: Context,
        max_retries: int,
        trace: NodeTrace,
    ) -> tuple[dict[str, Any], Any]:
        """Fan out over ``state[spec.over]`` and join results into ``state[spec.into]``.

        Branch return values become the list entries, in input order. Under
        ``fail_fast`` the first error cancels siblings and propagates; under
        ``collect_errors`` failed branches become error entries.
        """
        items = state.get(spec.over)
        if not isinstance(items, list):
            raise ConfigError(
                f"Parallel node expects a list under state key '{spec.over}', "
                f"got {type(items).__name__}"
            )

        branches = [
            self._run_branch(spec, state, item, index, ctx, max_retries)
            for index, item in enumerate(items)
        ]
        if spec.on_error == "collect_errors":
            results = await asyncio.gather(*branches, return_exceptions=True)
            state[spec.into] = [
                self._branch_failure(r, item, i) if isinstance(r, BaseException) else r
                for i, (r, item) in enumerate(zip(results, items, strict=True))
            ]
        else:
            state[spec.into] = await self._gather_fail_fast(branches)

        trace.finished_at = time.time()
        return state, None

    async def _gather_fail_fast(self, branches: list) -> list:
        """Gather branch tasks, cancelling siblings on the first failure."""
        tasks = [asyncio.ensure_future(b) for b in branches]
        try:
            return list(await asyncio.gather(*tasks))
        except BaseException:
            for task in tasks:
                task.cancel()
            # Collect cancellations so no task is destroyed while pending.
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    async def _run_branch(
        self,
        spec: ParallelSpec,
        state: dict[str, Any],
        item: Any,
        index: int,
        ctx: Context,
        max_retries: int,
    ) -> Any:
        """Run one fan-out branch with a branch-qualified context.

        Returns whatever the branch executable returns; that value becomes
        one join entry. ``interrupt()`` is unsupported inside branches.
        """
        name = f"{ctx.node_name}[{index}]"
        path = f"{ctx.path}[{index}]"
        branch_ctx = ctx.copy(node_name=name, path=path)
        branch_state = {**state, "item": item, "index": index}
        trace = NodeTrace(node=name, started_at=time.time())

        self._emit(ctx._stream_queue, NodeStart(node=name, path=path))
        try:
            result, payload = await self._execute_node(
                spec.node, branch_state, branch_ctx, max_retries, trace
            )
            if payload is not None:
                raise KitegenError("interrupt() is not supported inside parallel branches")
        except Exception as e:
            self._emit(ctx._stream_queue, NodeError(node=name, error=str(e), path=path))
            raise
        self._emit(ctx._stream_queue, NodeEnd(node=name, trace=trace, path=path))
        return result

    def _branch_failure(self, exc: BaseException, item: Any, index: int) -> dict[str, Any]:
        """Build the collect_errors entry for a failed branch."""
        return {"error": str(exc), "item": item, "index": index}

    async def _run(
        self,
        state: dict[str, Any],
        tid: str,
        max_retries: int = 2,
        queue: asyncio.Queue | None = None,
        parent_path: str = "",
        budget: Budget | None = None,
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
            spec = self._parallel.get(current)
            if node_fn is None and spec is None:
                raise ConfigError(f"Node '{current}' not found")

            node_path = f"{parent_path}/{current}" if parent_path else current
            self._emit(queue, NodeStart(node=current, path=node_path))

            trace = NodeTrace(node=current, started_at=time.time())
            ctx = self._make_context(tid, current, node_path, queue, budget)
            try:
                if spec is not None:
                    state, interrupt_payload = await self._run_parallel(
                        spec, state, ctx, max_retries, trace
                    )
                else:
                    assert node_fn is not None  # checked above
                    state, interrupt_payload = await self._execute_node(
                        node_fn, state, ctx, max_retries, trace
                    )
            except BudgetExceededError as e:
                return await self._stop_for_budget(ctx, state, trace, e)
            except Exception as e:
                trace.error = str(e)
                self._emit(queue, NodeError(node=current, error=str(e), path=node_path))
                raise

            state["_node_history"].append(trace)

            if interrupt_payload is not None:
                return await self._stop_for_interrupt(ctx, state, interrupt_payload)

            self._emit(queue, NodeEnd(node=current, trace=trace, path=node_path))
            current = await self._next(current, state)

        state["_completed"] = True
        if self._checkpointer:
            await self._checkpointer.save(state, tid)
        return state

    def _make_context(
        self,
        tid: str,
        current: str,
        node_path: str,
        queue: asyncio.Queue | None,
        budget: Budget | None,
    ) -> Context:
        """Build the per-node Context handed to the executing node."""
        return Context(
            thread_id=tid,
            node_name=current,
            path=node_path,
            budget=budget,
            _stream_queue=queue,
            _checkpointer=self._checkpointer,
        )

    async def _stop_for_budget(
        self, ctx: Context, state: dict[str, Any], trace: NodeTrace, e: BudgetExceededError
    ) -> dict[str, Any]:
        """Graceful stop: keep partial results, flag the state, checkpoint."""
        assert ctx.node_name is not None  # the runner always sets it
        trace.error = str(e)
        state["budget_exceeded"] = True
        self._emit(
            ctx._stream_queue,
            BudgetExceeded(node=ctx.node_name, used=e.used, limit=e.limit, path=ctx.path),
        )
        if self._checkpointer:
            await self._checkpointer.save(state, ctx.thread_id)
        return state

    async def _stop_for_interrupt(
        self, ctx: Context, state: dict[str, Any], payload: Any
    ) -> dict[str, Any]:
        """Checkpoint and emit an Interrupt event so the caller can resume."""
        assert ctx.node_name is not None  # the runner always sets it
        state["_interrupted_at"] = ctx.node_name
        if self._checkpointer:
            await self._checkpointer.save(state, ctx.thread_id)
        self._emit(
            ctx._stream_queue,
            Interrupt(node=ctx.node_name, payload=payload, path=ctx.path),
        )
        return state

    async def _restore_checkpoint(self, state: dict[str, Any], tid: str) -> dict[str, Any]:
        """Merge saved checkpoint state under new state (new keys win).

        This lets a new turn with the same thread_id update state without
        losing what previous runs produced. resume() loads state itself and
        sets ``_resume_from``, which skips the merge here.
        """
        if self._checkpointer and not state.get("_resume_from"):
            saved = await self._checkpointer.load(tid)
            if saved:
                state = {**saved, **state}
                logger.info("[kitegen] Restored state: %s", tid)
        return state

    async def execute(
        self, state: dict[str, Any], context: Context | None = None
    ) -> dict[str, Any]:
        """Run the graph as a nested Executable node.

        Without a context this behaves like ``invoke()``. When the graph is
        a node inside an outer run, the parent's context carries the shared
        event bus -- every inner event lands in it with paths qualified by
        the parent's path (e.g. ``outer/inner_node``).
        """
        if context is None:
            return await self.invoke(state)
        tid = context.thread_id
        state = await self._restore_checkpoint(state, tid)
        state["_thread_id"] = tid
        return await self._run(
            state,
            tid,
            queue=context._stream_queue,
            parent_path=context.path,
            budget=context.budget,
        )

    async def invoke(
        self,
        state: dict[str, Any],
        thread_id: str | None = None,
        max_retries: int = 2,
        budget: Budget | int | None = None,
    ) -> dict[str, Any]:
        tid = thread_id or uuid.uuid4().hex[:12]
        state = await self._restore_checkpoint(state, tid)
        state["_thread_id"] = tid
        run_budget = as_budget(budget) if budget is not None else None
        return await self._run(state, tid, max_retries, budget=run_budget)

    async def invoke_stream(
        self,
        state: dict[str, Any],
        thread_id: str | None = None,
        max_retries: int = 2,
        budget: Budget | int | None = None,
    ) -> AsyncIterator[Any]:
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
        state = await self._restore_checkpoint(state, tid)
        state["_thread_id"] = tid

        q: asyncio.Queue = asyncio.Queue()
        token_q = _stream_queue.set(q)
        # Capture the generator's context now -- when the caller closes the
        # stream early, the finally block runs in the caller's context and
        # ContextVar tokens must be reset in the context that created them.
        cleanup_ctx = contextvars.copy_context()
        run_budget = as_budget(budget) if budget is not None else None
        task = asyncio.ensure_future(self._run(state, tid, max_retries, queue=q, budget=run_budget))
        try:
            async for event in self._pump(q, task):
                yield event
        finally:
            self._cancel_in_flight(task)
            with contextlib.suppress(ValueError):
                # context may already be torn down
                cleanup_ctx.run(_stream_queue.reset, token_q)

    async def _pump(self, q: asyncio.Queue, task: asyncio.Task) -> AsyncIterator[Any]:
        """Yield events from ``q`` until the run task completes.

        The ``Complete`` marker is skipped when the run paused on an
        Interrupt. Node errors are re-raised only after the queue is
        drained, so consumers see every event that led up to the failure.
        """
        interrupted = False
        getter: asyncio.Task | None = None
        try:
            while not task.done():
                getter = asyncio.ensure_future(q.get())
                done, pending = await asyncio.wait(
                    [task, getter], return_when=asyncio.FIRST_COMPLETED
                )
                if getter in done:
                    event = getter.result()
                    interrupted = interrupted or isinstance(event, Interrupt)
                    yield event
                if getter in pending:
                    getter.cancel()
                getter = None

            while not q.empty():
                event = q.get_nowait()
                interrupted = interrupted or isinstance(event, Interrupt)
                yield event

            task.result()  # propagate node errors after events are drained
            if not interrupted:
                yield Complete()
        finally:
            # The caller may close the stream mid-node; never leak a getter.
            if getter is not None and not getter.done():
                getter.cancel()

    def _cancel_in_flight(self, task: asyncio.Task) -> None:
        """Cancel the run task on early stream close (GeneratorExit)."""
        if task.done():
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            task.result()

    async def resume(self, data: Any, thread_id: str) -> dict[str, Any]:
        """Resume a graph paused by interrupt().

        The resume data is returned from the interrupt() call inside the node.
        Re-runs the interrupted node -- the node is responsible for checking
        whether it already processed the data (e.g. via state.get('done')).
        """
        if self._checkpointer:
            state = await self._checkpointer.load(thread_id)
        else:
            raise ConfigError("resume() requires a checkpointer")

        if not state:
            raise ConfigError(f"No state found for thread '{thread_id}'")
        if not state.get("_interrupted_at"):
            raise ConfigError("Graph was not interrupted. Nothing to resume.")

        # Mark that we should re-run the interrupted node
        state["_resume_from"] = state.pop("_interrupted_at")

        # Pass the resume data -- accessible to the node
        state["_resume_data"] = data

        return await self.invoke(state, thread_id=thread_id)

    async def resume_stream(self, data: Any, thread_id: str) -> AsyncIterator[Any]:
        """Resume a paused graph, yielding streaming events.

        Streaming variant of ``resume()``. Reloads the checkpoint,
        passes resume data to the node, and yields events via
        ``invoke_stream()``.

        Usage:
            async for event in agent.resume_stream(decision, thread_id="t1"):
                ...
        """
        if not self._checkpointer:
            raise ConfigError("resume_stream() requires a checkpointer")

        state = await self._checkpointer.load(thread_id)

        if not state:
            raise ConfigError(f"No state found for thread '{thread_id}'")
        if not state.get("_interrupted_at"):
            raise ConfigError("Graph was not interrupted. Nothing to resume.")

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
