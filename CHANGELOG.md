# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- `ConfigError` (`KitegenError` + `ValueError`) and `ExecutableTypeError`
  (`KitegenError` + `TypeError`), exported from `kitegen`. All invalid
  argument/configuration and unparseable-LLM-output failures now raise
  `ConfigError`; `CircuitOpenError` now derives from `KitegenError`.
  Existing `except ValueError` handlers keep working.

### Changed

- Missing LLM API key now raises `ConfigError` instead of `RuntimeError`.

## [0.2.0] - 2026-12-23

kitegen becomes a composable agentic patterns library: a hardened kernel
plus five prebuilt, disassemblable patterns. Validated end to end against
real LLM providers (live token streaming, parallel branches, budget
accounting).

### Added

- `kitegen.patterns` package: `react`, `router`, `reflection`,
  `plan_execute`, and the flagship `deep_research` (iterative research
  with parallel searches, gap loop, and S1..Sn source citations)
- Parallel fan-out / fan-in: `Graph.add_parallel(over=, node=, into=,
  on_error=)` with `fail_fast` and `collect_errors` policies; branch
  events carry branch-qualified paths (`search_all[1]`)
- Token budgets: `kg.Budget(tokens=N)` shared by nested runs and parallel
  branches; exceeding it stops the run gracefully with
  `state["budget_exceeded"]` and a `BudgetExceeded` event
- True token streaming: `LLMAdapter.chat_stream()` with real OpenAI /
  Anthropic / LiteLLM implementations; default fallback keeps custom
  adapters working; usage is accounted once per call
- `Agent(stop_policy=...)` — force-stop hook evaluated after tool rounds
- `examples/deep_research`: streaming CLI with Wikipedia (no key) and
  Tavily search backends
- Coding standards (`docs/coding-standards.md`), CI with ruff + mypy +
  pytest + kernel coverage gate (≥ 80%)

### Changed

- Unified event bus: one queue per run; events from any nesting depth
  flow live into the same stream with hierarchical `path` stamps
- Agent loop is standard ReAct — no forced "do not call more tools"
  prompts; hitting the iteration cap makes one final no-tools call
- Compiled graphs are Runnables: uniform `run()` / `stream()` /
  `invoke()` / `invoke_stream()` on every flow
- `Graph.add_node` accepts Runnable instances (patterns, sub-graphs)
- `graph.py` split: builder stays, compiled runner moved to private
  `_runner.py`
- Stock assistant moved from `demo/` to `examples/stock_assistant/`;
  pyproject extra renamed `demo` → `stock`

### Removed

- `graph.interrupt` — `kg.interrupt` is the single entry point (breaking)

### Fixed

- `PostgresSaver` now uses psycopg3 APIs (`execute`/`fetchone`) correctly

## [0.1.0] - 2026-08-17

Initial release: `Agent` / `Graph` / `@tool` kernel, checkpointing,
HITL interrupts, event streaming, stock assistant demo.
