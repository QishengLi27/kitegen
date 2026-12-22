# P0 Kernel Hardening — Implementation Spec

**Date:** 2026-12-21
**Status:** Done (P0.1–P0.5 all landed; see git history from 2026-12-21/22)
**Implements:** K1–K4 of `docs/superpowers/specs/2026-12-20-patterns-library-design.md` §4, plus the two approved compliance refactors (graph.py split, Agent.execute split) from `docs/coding-standards.md` §9.
**Gates:** `ruff check` + `ruff format --check` + `mypy` + `pytest` green; kernel coverage stays ≥ 80%.

---

## 1. Scope and order

| Step | Item | Depends on | Est. |
|---|---|---|---|
| P0.1 | K3 — consolidate `interrupt` | — | 0.5h |
| P0.2 | K1 — unified event bus | — | 3–4h |
| P0.3 | K4 — Agent loop refactor | — | 2–3h |
| P0.4 | K2 — true token streaming | P0.2 | 2–3h |
| P0.5 | graph.py split + drop the `noqa: C901` | P0.2 | 1h |

Each step is a separate commit (coding-standards §7.2) with tests; the suite stays green at every step.

**Root cause analysis (why K1 is the keystone):** the graph calls node functions directly as `await node_fn(state)` (`graph.py:172`), bypassing the `Executable` machinery. A plain node function receives no `Context`, so the graph invented a ContextVar queue; when a node *is* an `Agent`, its `execute(state, context=None)` builds a private `Context` whose events are salvaged via a hack (`agent.py:113-121`). One bus in `Context`, passed properly, eliminates both mechanisms' divergence.

---

## 2. P0.1 — K3: one `interrupt`

**Change:** delete the `interrupt` wrapper in `graph.py` (`graph.py:49-59`); `kg.interrupt` (core) is the only public entry. `graph.py` re-exports nothing.

**Migration:** grep demo/ and tests for `graph.interrupt` usage and switch to `kg.interrupt`. (`core.interrupt` and `graph.interrupt` already share `_core_interrupt` semantics, so this is import-only.)

**Tests:** existing interrupt/resume tests must pass unchanged (they prove semantic identity).

**Breaking change:** yes, minor. Documented in commit message. *(Decision §8.1 of the design spec: immediate removal, re-confirmed here.)*

---

## 3. P0.2 — K1: unified event bus

### 3.1 Design

**Single bus:** `Context._stream_queue` is the one event bus for the whole run. Every event carries a `path: str = ""` identifying its source hierarchy (e.g. `research.searcher[2]`); `Context` gains a `path: str = ""` field, and `Context.stream(event)` stamps `event.path = self.path` before enqueueing. All event dataclasses gain `path` with a default — additive, pattern-matching on `node=` is unaffected.

**The graph passes Context properly.** `_execute_node` wraps every node via `as_executable(fn)` and calls `execute(state, ctx)` where `ctx` carries the bus and a node-qualified path:

```python
ctx = Context(thread_id=tid, node_name=current,
              path=f"{parent_path}/{current}" if parent_path else current,
              _stream_queue=q, _checkpointer=self._checkpointer)
state_result, payload = await runner.execute(state, ctx)   # runner = as_executable(node_fn)
```

- `Agent` nodes now receive the real bus through `context` → **delete the salvage hack** (`agent.py:113-121`). Agent tool events flow into the graph stream naturally.
- Plain node functions keep working: `FunctionExecutable` becomes arity-aware — it inspects the wrapped callable once at construction and calls `fn(state, ctx)` or `fn(state)` accordingly. One-argument node functions are untouched; two-argument functions gain bus access via `context.stream(...)`.
- `stream_event()` keeps working for one-argument functions: the graph sets the ambient ContextVar to the **same** queue as the bus (the ContextVar becomes a read-only convenience for legacy signatures, sourced from the bus — no second queue exists).

**Alignment of stream tails (unchanged behavior):** `Runnable.stream()` yields events → `Complete()` → final state. `Graph.invoke_stream()` yields events → `Complete()`. Consumers see no difference.

### 3.2 Files

| File | Change |
|---|---|
| `core.py` | `path` on `Context` + all event dataclasses; `Context.stream` stamps path; arity-aware `FunctionExecutable` |
| `graph.py` | `_execute_node` uses `as_executable` + proper `Context`; ContextVar set from the bus; delete `_stream_queue` as an independent mechanism |
| `agent.py` | delete the salvage hack; events get `path` from context |
| `demo/backend.py` | none expected (events additive) — verify SSE rendering |

### 3.3 Tests (new, `tests/test_event_bus.py`)

1. Agent nested in a graph emits `ToolCallEvent`/`ToolResultEvent` into `invoke_stream` **without** the salvage hack (regression guard for F1).
2. Two nested levels (graph → subgraph → agent): events carry hierarchical `path`.
3. One-argument node functions still work; two-argument functions receive a Context whose `stream()` reaches `invoke_stream`.
4. `stream_event()` inside a one-argument function still lands in the stream.
5. Early stream close: node task cancelled, no leaked tasks (existing behavior preserved).

---

## 4. P0.3 — K4: Agent loop refactor

### 4.1 Removals (the anti-patterns)

- System-prompt rule "After receiving tool results, DO NOT call any more tools" (`agent.py:82-87`).
- The injected user message forcing a final answer (`agent.py:192-201`).

### 4.2 New semantics

Standard ReAct: loop `chat → if tool_calls: execute tools, append results, continue → else: finalize`. The model decides when it is done; `max_iterations` is a safety cap only. On hitting the cap: make **one final `chat()` call without tools** asking for the final answer, then finalize (today the cap path silently reuses the last response, often empty).

### 4.3 Compliance split of `execute()` (approved §9.3)

`Agent.execute` (~110 lines) splits into stage helpers:

```python
async def execute(...)            # orchestrates, ≤ 30 lines
async def _run_tool_calls(...)    # executes tool calls, appends messages, emits events
async def _final_answer(...)      # cap-reached path: one tool-less chat() call
def _finalize_output(...)         # unchanged (structured output + memory recording)
```

### 4.4 Tests

1. Multi-round tool use is allowed: model may call tools in round N ≥ 2 (previously suppressed) — fake adapter scripted with two tool rounds then a final answer.
2. Cap path: fake adapter always returns tool calls; run hits `max_iterations`; assert the final tool-less call happens and its content is finalized.
3. Existing agent tests updated where they asserted the forced-stop prompt content.

---

## 5. P0.4 — K2: true token streaming

### 5.1 Adapter API

```python
@dataclass
class LLMStreamChunk:
    content: str = ""                    # text delta
    tool_call_delta: ToolCall | None     # accumulated tool-call delta (if any)
    usage: Usage | None = None           # present on the final chunk only
```

`LLMAdapter` gains `chat_stream(messages, tools=None, ...) -> AsyncIterator[LLMStreamChunk]` with a **default implementation that calls `chat()` and yields a single chunk** — third-party adapters keep working, fake test adapters need no changes. Real implementations: `OpenAIAdapter` (`stream=True`, accumulate tool-call argument deltas), `AnthropicAdapter` (`messages.stream`), `LiteLLMAdapter` (`stream=True`).

### 5.2 Agent integration

Inside the loop: if `context._stream_queue` is present → consume `chat_stream`, emit `TokenEvent(node=..., content=delta)` per text delta, accumulate the full `LLMResponse` for tool handling; otherwise → plain `chat()`. Usage recording (tracker) happens once, from the final accumulated response — not per token.

### 5.3 Tests

1. Fake adapter with scripted `chat_stream` deltas → agent emits `TokenEvent`s in order, final answer equals the concatenation.
2. Streaming with tool calls: deltas accumulate into a complete `ToolCall`; tools execute normally.
3. Default fallback: an adapter without `chat_stream` still works (one chunk).
4. Tracker records usage exactly once per LLM call.

---

## 6. P0.5 — graph.py split (mechanical)

After P0.2 stabilizes, split `graph.py` (442 → two modules ≤ ~300):

| Module | Contents |
|---|---|
| `graph.py` | `Graph` builder, `NodeFn`/`RouterFn` types, `stream_event`, re-exports |
| `_runner.py` | compiled `Agent` runner: `invoke`, `invoke_stream`, `_execute_node`, `_next`, `resume` (private module, imported by `graph.py`) |

Public imports (`from kitegen.graph import Graph`) unchanged; remove the `noqa: C901` on `invoke_stream` **only if** the P0.2 rewrite brings complexity ≤ 10 — otherwise the split is the moment to extract stream-pump helpers (`_pump_node_events`, `_cancel_in_flight`) and then drop it.

---

## 7. Out of scope for P0

- K5 parallel fan-out, K6 token budget (P1).
- Changing the tail behavior of `invoke_stream` / `Runnable.stream`.
- `patterns/` package (P2).
- Checkpoint semantics for mid-node resume.

## 8. Risks

1. **Arity-aware FunctionExecutable**: signature inspection must handle `functools.partial` and bound methods — covered by test 3.3.3 with both shapes.
2. **Event `path` addition**: any consumer constructing events positionally (`NodeStart("x")`) still works; keyword construction everywhere in-repo is verified by grep before merge.
3. **K4 behavior change**: removing forced-stop may increase token use on chatty models — acceptable (correctness over token thrift); noted in commit message.

## 9. Approval checklist (approved 2026-12-21)

- [x] Step order P0.1 → P0.5 confirmed
- [x] K3 immediate removal (breaking) confirmed
- [x] Event `path` additive change confirmed
- [x] K4 cap-reached behavior (one final tool-less call) confirmed
