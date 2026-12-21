# Patterns Library — High-Level Design Spec

**Date:** 2026-12-20
**Status:** Draft (awaiting review)
**Supersedes:** Direction sections of `docs/strategy.md` (dual-track framework + stock assistant). Strategy doc to be updated after this spec is approved.

---

## 1. Vision

> **kitegen = a composable agentic patterns library. Prebuilt, battle-tested agentic patterns (ReAct, router, deep research, plan-execute, reflection) that users can run as-is, customize layer by layer, or nest inside any larger flow.**

Other frameworks ship building blocks; kitegen ships the assembled modules — and lets you take them apart. Every pattern is an `Executable`, so a pattern can be a node in a graph, a sub-flow inside another pattern, or a standalone app.

**What changes vs. today:** the kernel (Executable / Graph / Context / checkpoint) stays. The product surface shifts from "low-level primitives + stock demo" to "patterns first". The stock assistant is demoted to `examples/`; the flagship demo becomes deep research.

**Positioning vs. alternatives:**

| | LangGraph | CrewAI | kitegen |
|---|---|---|---|
| Gives you | state-graph primitives | role/crew abstractions | **prebuilt patterns you can disassemble** |
| Deep research | build it yourself (~hundreds of lines) | not the focus | one line, every layer swappable |
| HITL | interrupt API | basic | first-class, works inside patterns |
| Observability | LangSmith (external) | minimal | typed event stream at any nesting depth |
| Token budget | no | no | yes (subtree budget) |

---

## 2. Architecture: Two Layers

```
┌─────────────────────────────────────────────────────────┐
│  kitegen.patterns (NEW)                                  │
│  react / router / deep_research / plan_execute /         │
│  reflection                                              │
│  — each is a factory returning a prebuilt Executable     │
├─────────────────────────────────────────────────────────┤
│  kitegen kernel (EXISTING, hardened)                     │
│  Executable / Runnable / Context / Graph (+parallel) /   │
│  Agent (refactored loop) / Tool / LLM adapters /         │
│  events (unified bus) / checkpoint / budget / to_worker  │
└─────────────────────────────────────────────────────────┘
```

Design rules:

1. **Patterns contain no new runtime machinery.** Each pattern is a prebuilt `Graph` (or `Agent`) composition. If a pattern needs a capability the kernel lacks (e.g. parallel fan-out), the capability goes into the kernel, not the pattern.
2. **Every layer is swappable.** Patterns accept node-level overrides: custom prompts, custom node functions, custom tools. Disassembling a pattern must never require forking kitegen code.
3. **Patterns nest.** A pattern used inside a graph emits events with a hierarchical `path` (e.g. `research.searcher[2]`) so observers always know where they are.

---

## 3. Public API (target surface)

```python
import kitegen as kg
from kitegen.patterns import react, router, deep_research, plan_execute, reflection

# ── Use a pattern as-is ──────────────────────────────────
dr = deep_research(
    llm=kg.OpenAIAdapter(model="gpt-4o"),
    search_tool=tavily_search,          # user-supplied @tool
    max_depth=3,                        # research loop iterations
    breadth=4,                          # parallel search branches
    cite_sources=True,
    budget=kg.Budget(tokens=200_000),   # P1.2 hard cap
)
result = await dr.run({"input": "solid-state battery supply chain landscape"})
result["report"]        # structured: summary + sections + citations

# ── Nest patterns inside any flow ────────────────────────
g = kg.Graph()
g.add_node("triage",   router(llm=..., routes={"deep": "research", "quick": "answer"}))
g.add_node("research", deep_research(...))
g.add_node("answer",   react(llm=..., tools=[...]))
g.add_node("review",   human_review)             # HITL anywhere
g.add_conditional_edge("triage", ...)

# ── Disassemble: override one layer ──────────────────────
dr = deep_research(
    ...,
    planner_prompt=my_prompt,              # prompt-level override
    searcher=my_custom_searcher_node,      # node-level override
)
```

---

## 4. Kernel Changes (enablers, in dependency order)

### K1 — Unified event bus *(P0, blocking)*

- **Problem today:** two parallel streaming paths — `Context.stream()` (core.py) vs. graph's ContextVar `_stream_queue`; agent events nested in graphs are salvaged via a hack (`agent.py:118-121`); token events are replayed after the fact.
- **Target:** one event bus per run. `Context` holds the single queue; events from any nesting depth flow into the same stream. Every event carries `path: str` identifying its source (e.g. `flow.research.searcher[2]`).
- Events are emitted at execution time (true streaming), never replayed.

### K2 — True token streaming *(P0)*

- LLM adapters gain `chat_stream()` (OpenAI / Anthropic / LiteLLM). The Agent loop consumes deltas and emits `TokenEvent` incrementally.

### K3 — Single interrupt entry *(P0, breaking)*

- `graph.interrupt` is removed; `kg.interrupt` (core) is the only entry point. Migration: demo code updated; changelog entry.

### K4 — Agent loop refactor *(P0)*

- Remove the hard-coded prompt strategy ("after tool results, do NOT call more tools" + injected user message forcing a final answer, `agent.py:82-87,192-201`).
- Standard ReAct semantics: the model decides when to stop; `max_iterations` is a safety cap only. Stop condition and prompt template become injectable (`stop_policy`, `prompt_builder` params).
- The refactored Agent **is** the `react` pattern's kernel.

### K5 — Parallel fan-out / fan-in *(P1, deep-research dependency)*

- Graph gains a parallel construct: fan out over a list key in state, execute branches concurrently, join results back under an aggregate key.
- Failure policy configurable: `fail_fast` (default) or `collect_errors`.
- Parallel branches share the run's event bus; events carry branch-qualified `path`.

### K6 — Token budget *(P1)*

- Built on `TokenTracker`. Any Executable accepts `budget=Budget(tokens=N)`. When the subtree's cumulative usage exceeds the budget, execution terminates gracefully: partial results are returned with a `budget_exceeded: True` flag in state.

---

## 5. Pattern Specs (high level)

### 5.1 `react` *(P2, thin wrapper over K4)*
- Params: `llm, tools, role/goal/personality | system_prompt, max_iterations, stop_policy, output_schema, memory`
- Semantics: model-driven tool loop; no forced termination prompts.

### 5.2 `router`
- Params: `llm, routes: dict[str, str], default: str | None`
- Semantics: LLM classifies input into a route; emits the route key into state for conditional edges.

### 5.3 `deep_research` ⭐ flagship
- Internal subgraph:
  ```
  planner → [searcher × breadth] (parallel, K5) → synthesizer
        → gap_analyzer ─┬─ gaps found & depth < max_depth → loop back to planner
                        └─ done → report_writer → END
  ```
- Params: `llm, search_tool, max_depth=3, breadth=4, cite_sources=True, budget=None, planner_prompt=None, searcher=None, synthesizer_prompt=None, gap_threshold=None, report_schema=None`
- Citation tracking: every fetched source enters state with `source_id`; `report_writer` emits structured citations via `output_schema`.
- State contract: `input` → `plan`, `findings[]`, `gaps[]`, `depth`, `report`.

### 5.4 `plan_execute`
- Internal subgraph: `planner → executor (loop over plan steps) → replanner (conditional) → END`
- Params: `llm, tools, max_replans=2, ...`

### 5.5 `reflection`
- Internal subgraph: `generator → critic ─┬─ score < threshold & iter < max → generator ... └─ pass → END`
- Params: `llm, generator_prompt, critic_prompt, threshold, max_iterations`

---

## 6. Rollout (maps to iteration plan)

| Phase | Contents | Exit criteria |
|---|---|---|
| **P0** | K1–K4 | Single event bus; nested events stream live; one interrupt; react loop without forced prompts; tests green |
| **P1** | K5–K6 | Parallel fan-out with fail policies; budget caps a run mid-flight; tests green |
| **P2** | patterns package: react, router, deep_research, plan_execute, reflection | Each pattern runnable standalone and nested in a graph; deep_research produces cited report in an example |
| **P3** | Examples + docs + PyPI v0.2 | `examples/deep_research` with streaming UI; stock assistant moved to `examples/`; README rewritten patterns-first |
| **P4** *(optional)* | HITL tiers in patterns; eval harness (citation accuracy, report quality) | — |

Each phase lands as its own spec + plan doc before implementation.

---

## 7. Non-Goals

- No built-in search/vector DB/RAG framework — search is a user-supplied `@tool` (Tavily example provided).
- No new runtime machinery inside patterns — kernel capabilities only.
- No plugin marketplace (unchanged).
- Stock assistant stops being a strategic track (demoted to example).
- No parallel-branch checkpoint semantics beyond "checkpoint at join points" (parallel mid-branch resume is out of scope for now).

---

## 8. Open Questions for Review

1. **K3 breaking change** — remove `graph.interrupt` immediately (clean) or deprecate for one release (gentler)?
2. **Pattern count for P2** — ship all five, or defer `plan_execute` + `reflection` to v0.3?
3. **`budget` semantics** — hard stop vs. "finish current node then stop"? (Proposal: finish current node, then stop — avoids corrupt partial states.)
4. **Parallel state merge** — on fan-in, list results only (simple) or allow custom reducer functions (LangGraph-style, more flexible but reintroduces reducer complexity we deliberately avoided)?
5. **Naming** — `kitegen.patterns` as a subpackage, or top-level names (`kg.deep_research`)? (Proposal: subpackage import, keeps kernel namespace clean.)
