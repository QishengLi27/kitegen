# P2 Patterns Package — Implementation Spec

**Date:** 2026-12-22
**Status:** Done (P2.1–P2.5 all landed; see git history from 2026-12-23)
**Implements:** §5 of `docs/superpowers/specs/2026-12-20-patterns-library-design.md` (react / router / deep_research / plan_execute / reflection), on the hardened kernel (P0–P1 done).
**Gates:** `ruff check` + `ruff format --check` + `mypy` + `pytest` green; kernel coverage stays ≥ 80%; patterns themselves are tested like kernel code.

---

## 1. Scope and order

| Step | Item | Depends on | Est. |
|---|---|---|---|
| P2.1 | Package skeleton + `react` (+ `stop_policy` in Agent) | — | 1h |
| P2.2 | `router` | — | 1h |
| P2.3 | `reflection` | — | 1–2h |
| P2.4 | `plan_execute` | — | 2h |
| P2.5 | `deep_research` ⭐ | K5/K6 (done) | 3–4h |

Each step is a separate commit with tests; the suite stays green at every step.
Ship all five in P2 (resolves design-doc open question 2).

## 2. Package layout

```
src/kitegen/patterns/
├── __init__.py        # re-exports the five factories
├── react.py
├── router.py
├── reflection.py
├── plan_execute.py
└── deep_research.py
tests/patterns/        # mirrors src layout
```

- `kitegen.patterns` is a subpackage (design-doc open question 5: subpackage, keeps kernel namespace clean). `import kitegen` stays light; patterns import lazily via `kitegen.patterns`.
- Every factory returns a kernel `Runnable` (an `Agent` or a compiled `Graph`), so patterns run standalone (`.run()` / `.stream()`), nest in graphs (`add_node`), and accept `budget=` at run time.
- **Deviation from design §3 sketch:** `budget` is **not** a factory param — a `Budget` is run-scoped (it counts usage), so it is passed to `run()`/`invoke()` per K6. The factory takes no budget argument.
- Patterns contain no new runtime machinery: node functions, prompts, and Graph wiring only. Default prompts are module-level English constants, overridable per layer (design rule 2: every layer swappable).

## 3. P2.1 — `react`

```python
agent = kg.patterns.react(
    llm=..., tools=[...],
    role="assistant", goal="...", personality=None,
    system_prompt=None,           # full override
    max_iterations=10,
    stop_policy=None,             # NEW, see below
    output_schema=None, memory=None,
) -> kg.Agent
```

- Thin factory over `kg.Agent` (the P0.3 loop **is** the react kernel).
- **`stop_policy`** (small Agent enhancement, K4 leftover): `Callable[[list[Message]], str | None]`. Evaluated after each tool round; returning a string force-stops the loop with that string as the final answer. `None` (default) = model decides, standard ReAct. Wired as an `Agent.__init__` param checked in `_loop`.
- Tests: factory wiring; stop_policy force-stop mid-loop; default unchanged.

## 4. P2.2 — `router`

```python
node = kg.patterns.router(
    llm=...,
    routes={"research": "deep multi-step questions", "answer": "simple factual questions"},
    default="answer",             # fallback on unparseable/unknown route; None → raise
    route_key="route",            # state key that receives the route
    prompt=None,                  # override the classification prompt
) -> kg.Runnable
```

- One LLM call, no tools: classify `state["input"]` into a route key; result state gets `state[route_key]`. Compose with `add_conditional_edges(from, lambda s: s["route"], mapping)`.
- Implemented as an async node function wrapped with `as_executable` (kernel primitive) — no new machinery.
- Robust parsing: strip markdown fences, extract the route token; unknown → `default` or `ValueError`.
- Tests: each route selected; default on garbage; unknown without default raises; works as graph node feeding conditional edges.

## 5. P2.3 — `reflection`

```python
flow = kg.patterns.reflection(
    llm=...,
    generator_prompt=None,        # override
    critic_prompt=None,           # override
    threshold=8,                  # 1–10 quality bar
    max_iterations=3,
    input_key="input", output_key="output",
) -> compiled Graph
```

- Wiring: `generator → critic → conditional: score < threshold & iter < max → generator | else END`.
- State: `input` → `draft`, `critique`, `score`, `iterations`, `output` (final draft).
- Generator/critic are `kg.Agent` instances (no tools); the critic answers strict JSON `{"score": int, "critique": str}` parsed like router.
- Tests: pass on first try; improve-then-pass loop; cap reached returns last draft with `iterations == max`; score parse failure → treated as pass-with-critique? No — fail loudly `ValueError` (standards). Events stream with node paths.

## 6. P2.4 — `plan_execute`

```python
flow = kg.patterns.plan_execute(
    llm=..., tools=[...],
    max_replans=2,
    planner_prompt=None, replanner_prompt=None,
    executor=None,                # node-level override of the step executor
) -> compiled Graph
```

- Wiring: `planner → executor → replanner → conditional: steps remaining & replans < max → executor | else END`.
- State: `input` → `plan` (list of step strings), `step_results[]`, `replans`, `output`.
- Planner: Agent (no tools) → JSON list of steps. Executor: one `react`-style Agent pass per remaining step (tools enabled), appends `{step, result}` to `step_results`. Replanner: Agent → JSON `{"replan": bool, "plan": [...], "final_answer": str | null}`.
- Tests: single-plan happy path; replan triggers on failure signal; cap respected; executor override is used.

## 7. P2.5 — `deep_research` ⭐

```python
dr = kg.patterns.deep_research(
    llm=...,
    search_tool=tavily_search,    # user-supplied @tool
    max_depth=3, breadth=4,
    cite_sources=True,
    planner_prompt=None,
    searcher=None,                # node-level override (per-branch fn)
    synthesizer_prompt=None,
    report_schema=None,           # optional structured report output
) -> compiled Graph
```

- Wiring (design §5.3):
  ```
  planner → search_all (parallel over queries, breadth-capped) → synthesizer
        → gap_analyzer ─┬─ gaps & depth < max_depth → planner (depth+1, gaps feed new queries)
                        └─ done → report_writer → END
  ```
- State contract: `input` → `queries[]`, `findings[]` (each `{query, summary, sources[{id,title,url}]}`), `synthesis`, `gaps[]`, `depth`, `report`.
- `search_all` uses K5 `add_parallel(over="queries", into="findings", on_error="collect_errors")`; the default branch runs a per-query `kg.Agent` with `search_tool` and returns the finding dict; `breadth` caps `queries` at plan time.
- Citation tracking: every source the search tool returns gets a stable `source_id` (`S1`, `S2`, …) recorded in the finding; `report_writer` is instructed to cite by id and emits `{"summary", "sections": [{"heading", "content", "citations": [ids]}]}` (or `report_schema` when provided).
- Budget: passed at run time — `await dr.run({"input": q}, budget=kg.Budget(tokens=200_000))`; exceeding it returns partial state with `budget_exceeded=True` (K6).
- Streaming: nested events carry paths like `search_all[1]` (K1/K5) and token events flow live (K2).
- Tests (fake adapters + fake search tool):
  1. Happy path: plan → parallel findings in order → synthesis → report with citations; `depth == 1`.
  2. Gap loop: gap_analyzer finds gaps → second planner pass with gap-informed queries → `depth == 2`, findings accumulate.
  3. `breadth` caps parallel branches; `collect_errors` keeps a failing branch as an error entry and the report still ships.
  4. Budget cap mid-run → `budget_exceeded` flag, partial findings preserved.
  5. Events: parallel branch events carry `search_all[i]` paths; token events stream.
  6. Overrides: custom `searcher` and custom prompts are used.
  7. `report_schema` produces a parsed structured report.

## 8. Standards compliance

- One factory per file, each file ≤ 300 lines (hard cap 1000); prompts are module constants.
- Google-style docstrings with usage examples on every factory; all-English source.
- `tests/patterns/` mirrors `src/kitegen/patterns/`; fake adapters only, no network.
- AGENTS.md "Current conventions" section gains the `kitegen.patterns` vocabulary after P2 lands (docs move with code).

## 9. Definition of done

- Gates green; kernel coverage ≥ 80%; new pattern modules meaningfully covered.
- `kitegen.patterns` importable; each pattern runs standalone and as a nested graph node.
- This plan marked Done after landing.

## 10. Out of scope (P3+)

- README rewrite, `examples/deep_research` with streaming UI, stock assistant move, PyPI v0.2 (P3).
- HITL tiers inside patterns; eval harness (P4).
- Custom parallel reducers (design-doc open question 4: list-join only, decided).
