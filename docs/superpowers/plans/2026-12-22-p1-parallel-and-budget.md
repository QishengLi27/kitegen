# P1 Parallel Fan-out & Token Budget — Implementation Spec

**Date:** 2026-12-22
**Status:** Done (P1.1–P1.2 landed; see git history from 2026-12-22)
**Implements:** K5–K6 of `docs/superpowers/specs/2026-12-20-patterns-library-design.md` §4.
**Depends on:** P0 (`_runner.py` split, unified event bus, `_chat` streaming helper).
**Gates:** `ruff check` + `ruff format --check` + `mypy` + `pytest` green; kernel coverage (`core`, `graph`, `_runner`, `agent`, `tool`) stays ≥ 80%.

---

## 1. Scope and order

| Step | Item | Est. |
|---|---|---|
| P1.1 | K5 — parallel fan-out / fan-in node | 3–4h |
| P1.2 | K6 — token budget with graceful termination | 2–3h |

Each step is a separate commit with tests; the suite stays green at every step.

---

## 2. P1.1 — K5: parallel fan-out / fan-in

### 2.1 Public API

```python
g = kg.Graph()
g.add_node("plan", plan_fn)
g.add_parallel(
    "search_all",
    over="queries",            # state key holding a list
    node=search_one,           # any Executable / fn, run once per item
    into="findings",           # state key that receives the list of results
    on_error="fail_fast",      # "fail_fast" (default) | "collect_errors"
)
g.add_edge("plan", "search_all")
g.add_edge("search_all", "synthesize")
```

A parallel construct is a graph node: entry/edges/conditional edges treat it like any other node.

### 2.2 Semantics

- **Branch input**: each branch receives `{**state, "item": item, "index": i}` (a copy).
- **Branch output → join**: whatever the branch returns becomes one list entry, joined in input order into `state[into]`. Branches do **not** merge state back — this avoids reducer ambiguity by construction.
- **Concurrency**: `asyncio.gather`. `fail_fast`: first exception cancels siblings and propagates through the normal `NodeError` path (respecting `max_retries` at the node level). `collect_errors`: a failing branch's entry becomes `{"error": str(exc), "item": item, "index": i}` and the join always completes.
- **Events / paths**: branches share the run's event bus. Branch context gets `node_name=f"{node}[{i}]"` and `path=f"{node_path}[{i}]"`, so branch events (including nested Agent tool/token events) are distinguishable.
- **Retries**: the node's `max_retries` applies per branch (each branch is executed via `_execute_node`, so retry/InterruptError handling is reused).
- **Checkpointing**: the joined state saves through the normal end-of-run checkpoint. No per-branch checkpoints.

### 2.3 Explicit limitations (documented in docstrings)

- `kg.interrupt()` inside a parallel branch is **not supported** in P1 (an InterruptError in a branch is treated as a branch failure under both policies).
- `over` key missing or not a list → `ValueError` (fail loudly, per standards).

### 2.4 Implementation

- `graph.py`: `Graph.add_parallel()` stores a `ParallelSpec` dataclass (`over`, `node`, `into`, `on_error`) in `self._parallel`; `compile()` passes it to the runner. Literal `Literal["fail_fast", "collect_errors"]` typing.
- `_runner.py`: `Agent.__init__` accepts `parallel: dict[str, ParallelSpec]`; in `_run`, when `current in self._parallel`, dispatch to `_run_parallel(spec, state, ctx, max_retries)` instead of `_execute_node`. `_run_parallel` builds one branch task per item (each via `_execute_node` with a branch Context), gathers per policy, writes `state[into]`, returns state. The NodeStart/NodeEnd/NodeError lifecycle events of the parallel node itself are unchanged.

### 2.5 Tests

1. Fan-out over 3 items: results joined in order under `into`; branches actually concurrent (a barrier/event proves overlap).
2. Branch events carry branch-qualified `path` (`search_all[0]`, `search_all[1]`, …) including events from a nested `kg.Agent` inside a branch.
3. `fail_fast`: one branch raises → node error propagates, siblings cancelled.
4. `collect_errors`: failing branch becomes an error entry; other results intact; run completes.
5. `over` missing/non-list → ValueError.
6. Parallel node works with conditional edges and entry-point routing like a normal node.

---

## 3. P1.2 — K6: token budget

### 3.1 Public API

```python
budget = kg.Budget(tokens=10_000)
result = await agent.run({"input": "..."}, budget=budget)
# or: await compiled.invoke(state, thread_id="t", budget=budget)
print(budget.used, budget.remaining)
```

### 3.2 Semantics

- `Budget` is a small mutable counter shared **by reference** through the whole run: `Context` carries it, `Context.copy()` propagates it, so nested executables and parallel branches all draw from one budget (single-threaded asyncio — no locking needed).
- **Consumption point**: `Agent._chat` (the single place LLM calls happen). Before the call: if the budget is already exhausted → raise. After the call: `budget.add(response.usage)`; if it pushes usage over the limit → raise. One accounting per LLM call (streaming and non-streaming both funnel through `_chat`).
- **Graceful termination**: exceeding the budget raises `BudgetExceededError` (new, derives from `KitegenError`). The graph runner catches it in `_run`, sets `state["budget_exceeded"] = True`, checkpoints, emits a `BudgetExceeded` event (new event dataclass: `node`, `used`, `limit`, `path`), and returns the partial state. A standalone `Agent.run` catches it the same way (flag + partial state) instead of raising.
- Nested runs: an inner graph that hits the budget returns with the flag; the outer run's next LLM call re-raises immediately, so each level terminates gracefully at its own consumption point.
- Entry points accepting `budget=`: `Runnable.run`, `Runnable.stream`, graph `invoke`, `invoke_stream`. An `int` is accepted as shorthand (`budget=10_000` → `Budget(tokens=10_000)`).

### 3.3 Implementation

- `core.py`: `Budget` dataclass (`tokens`, `used` counter, `remaining`, `add(usage)`), `BudgetExceededError(KitegenError)` carrying `used`/`limit`, `BudgetExceeded` event dataclass; `Context.budget` field + `copy()` propagation; `Runnable.run`/`stream` accept `budget`.
- `agent.py`: `execute` accepts/handles budget via context; `_chat` checks/records; `execute` catches `BudgetExceededError` → `state["budget_exceeded"] = True`, returns state.
- `_runner.py`: `invoke`/`invoke_stream` accept `budget`; `_run` catches `BudgetExceededError` around `_execute_node` → flag, event, checkpoint, return.
- Exports: `Budget`, `BudgetExceededError`, `BudgetExceeded` added to `kitegen/__init__.py`.

### 3.4 Tests

1. Budget allows N tokens: two cheap LLM calls fit, the third raises → run returns partial state with `budget_exceeded=True` and prior results intact.
2. Standalone `agent.run(budget=...)` terminates gracefully (flag set, no exception).
3. Streaming path (`chat_stream` with usage on the final chunk) accounts exactly once and enforces the budget.
4. Budget propagates into a nested graph: inner agent's consumption counts against the outer budget.
5. `BudgetExceeded` event is emitted on `invoke_stream` with correct `used`/`limit`/`path`.
6. No budget set → zero behavior change (existing suite stays green).

---

## 4. Definition of done

- Gates green; kernel coverage ≥ 80% (including `_runner.py`).
- Docstrings (Google style, usage examples) on all new public API; `docs/coding-standards.md` unaffected; this plan marked Done after landing.
- Two commits: P1.1, P1.2.

## 5. Out of scope (P2+)

- `stop_policy` / `prompt_builder` injection for Agent (K4 leftover, lands with the `react` pattern).
- Interrupt inside parallel branches; per-branch budgets.
- `TokenTracker` ↔ `Budget` unification (budget is a run-scoped limit, tracker is a process-level ledger — kept separate deliberately).
