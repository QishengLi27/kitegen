# kitegen

> **A composable agentic patterns library. Prebuilt flows you can run as-is, disassemble layer by layer, or nest inside any larger flow.**

Other frameworks ship building blocks; kitegen ships the assembled modules — and lets you take them apart. Every pattern is an `Executable`: run it standalone, use it as a graph node, or nest it inside another pattern.

> **Status: Alpha.** Core API is stable; expect additions, not breaking changes.

## The patterns

| Pattern | What it does | One-liner |
|---|---|---|
| `react` | Model-driven tool loop (ReAct), no forced-stop prompts | `react(llm=..., tools=[...])` |
| `router` | Classify input into a route for conditional edges | `router(llm=..., routes={...})` |
| `deep_research` ⭐ | Iterative research: plan → parallel search → gap loop → cited report | `deep_research(llm=..., search_tool=...)` |
| `plan_execute` | Plan steps, execute with tools, replan when incomplete | `plan_execute(llm=..., tools=[...])` |
| `reflection` | Generator ↔ critic loop until quality threshold | `reflection(llm=..., threshold=8)` |

## Quickstart — deep research in one call

```python
import kitegen as kg
from kitegen.patterns import deep_research

dr = deep_research(
    llm=kg.OpenAIAdapter(model="gpt-4o"),
    search_tool=tavily_search,            # any @tool taking a query
    max_depth=3, breadth=4,               # research rounds × parallel searches
)

result = await dr.run(
    {"input": "solid-state battery supply chain landscape"},
    budget=kg.Budget(tokens=200_000),     # hard cap, graceful stop
)
result["report"]      # cited report with [S1], [S2], ... sources
result["findings"]    # per-query findings with tracked sources
```

See it live: [`examples/deep_research`](examples/deep_research/README.md) streams every node, branch, and token to your terminal.

## Disassemble any layer

```python
dr = deep_research(
    ...,
    planner_prompt=my_prompt,        # prompt-level override
    searcher=my_custom_searcher,     # node-level override
    report_schema=MyReportModel,     # structured output
)
```

## Nest patterns inside any flow

```python
g = kg.Graph()
g.add_node("triage",   router(llm=..., routes={"deep": "research", "quick": "answer"}))
g.add_node("research", deep_research(...))
g.add_node("answer",   react(llm=..., tools=[...]))
g.add_conditional_edges("triage", lambda s: s["route"], {"deep": "research", "quick": "answer"})
app = g.compile(checkpointer=kg.MemorySaver())
```

Every nested event lands in one stream with a hierarchical path (`research.search_all[2]`), so you always know where a token came from.

## Human approval tiers (HITL)

`deep_research` and `plan_execute` can pause for a human before they act — no extra machinery, just the kernel's `interrupt`/`resume`:

```python
dr = deep_research(llm=..., search_tool=..., hitl="plan", checkpointer=kg.MemorySaver())
state = await dr.invoke({"input": "..."}, thread_id="t1")
# Interrupt payload: {"kind": "queries", "depth": 1, "queries": [...]}
state = await dr.resume({"approved": True, "queries": ["edited query"]}, thread_id="t1")
```

- `deep_research(hitl="plan")` — approve or edit each round's queries before the search fan-out
- `plan_execute(hitl="plan")` — approve or edit the step list before execution (and after every replan)
- `plan_execute(hitl="steps")` — the above, plus approve, edit, or skip each step individually

Resuming with `{"approved": False}` ends the run cleanly: state gets `_hitl_rejected` and the output synthesizes whatever already ran.

## Kernel capabilities

- **Unified event bus** — one typed stream (`NodeStart`, `ToolCallEvent`, `TokenEvent`, `Interrupt`, …) from any nesting depth, live, never replayed
- **Parallel fan-out** — `add_parallel(over=..., node=..., into=..., on_error=...)` with `fail_fast` / `collect_errors` policies
- **Token budget** — `kg.Budget(tokens=N)` shared by nested runs and parallel branches; overage stops gracefully with partial results
- **Human-in-the-loop** — `await kg.interrupt(payload)` inside any node; resume with `app.resume(data, thread_id)`
- **Checkpointing** — `MemorySaver` / `PostgresSaver`, one row per thread; reusing a `thread_id` merges saved state under new state
- **Resilience** — `CircuitBreaker`, `TokenTracker`, retries with exponential backoff
- **Typed errors** — every failure derives from `KitegenError`; `ConfigError` (invalid args, unparseable LLM output) doubles as `ValueError` for easy migration
- **Eval harness** — `kg.eval`: pure grading helpers (citation accuracy, fabricated-source detection, step coverage, run-clean assertions) for your own CI
- **Deploy** — `to_worker(fn, interval)` runs anything on a schedule

## Why not LangGraph / CrewAI?

| | LangGraph | CrewAI | kitegen |
|---|---|---|---|
| Gives you | state-graph primitives | role/crew abstractions | **prebuilt patterns you can disassemble** |
| Deep research | build it yourself | not the focus | one line, every layer swappable |
| State | `TypedDict` + reducers | — | plain dicts, no magic |
| Observability | external (LangSmith) | minimal | typed event stream at any nesting depth |
| Token budget | no | no | yes — subtree-scoped, graceful |
| Dependencies | 50+ transitive | 20+ | 1 (`openai`) |

## Install

```bash
pip install -e .
pip install -e ".[examples]"   # example search backends (requests)
pip install -e ".[pydantic]"   # structured output via Pydantic
pip install -e ".[psycopg]"    # Postgres checkpointing
```

## Examples

| Example | Shows |
|---|---|
| [`examples/deep_research`](examples/deep_research/README.md) | The flagship pattern with streaming CLI and swappable search |
| [`examples/stock_assistant`](examples/stock_assistant/README.md) | Full app: 3-agent pipeline, portfolio, monitoring, React UI |
| [`examples/ecommerce_listing.py`](examples/ecommerce_listing.py) | HITL approval flow with interrupt/resume |

## Layout

```
src/kitegen/
  core.py        Executable protocol, Context, events, retry, budget
  agent.py       Agent — standard ReAct loop with stop_policy
  graph.py       Graph builder; runner in _runner.py
  tool.py        @tool decorator with schema inference
  llm.py         LLM adapters with true token streaming
  patterns/      react / router / deep_research / plan_execute / reflection
  eval.py        kg.eval — pure grading helpers for pattern runs
  checkpoint.py  Memory / Postgres savers
  resilience.py  Circuit breaker, token/cost tracking
  deploy.py      to_worker scheduling
examples/        deep_research (flagship), stock_assistant, ecommerce_listing
tests/           210+ tests, no network
docs/            strategy, specs, coding standards
```

## License

MIT
