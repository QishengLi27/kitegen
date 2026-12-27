# AGENTS.md — Rules for AI Coding Assistants

> You are working on **kitegen**, a composable agentic patterns library (Python ≥ 3.10, async).
> Full standards: `docs/coding-standards.md` (Approved). Strategy: `docs/superpowers/specs/2026-12-20-patterns-library-design.md`.
> This file is the short version you must follow in every session. When in doubt, the full standards doc wins.

## Workflow (spec-driven)

1. **Spec before code**: changes touching ≥ 2 files or adding a public API start as a spec/plan doc under `docs/superpowers/specs/` or `plans/`, and are approved by the user before implementation. One-file bug fixes may go straight to code.
2. **One concern per commit**: never mix renames/moves/formatting with logic changes.
3. **Small diffs**: aim for ≤ 400 changed lines per step; split larger work into stacked steps.
4. **Docs move with code**: same commit updates docstrings, README examples, and any spec describing changed behavior.
5. **Definition of done** (run before saying done, and before every push):
   ```bash
   ./scripts/ci.sh   # exact local replica of CI: ruff, ASCII gate, mypy,
                     # pytest (TZ=UTC), kernel coverage >= 80%
   ```
   A `pre-push` git hook runs it automatically; it is per-clone (`.git/hooks/` is not versioned), so re-install it in fresh clones with:
   ```bash
   printf '#!/usr/bin/env bash\nset -euo pipefail\nexec "$(git rev-parse --show-toplevel)/scripts/ci.sh"\n' > .git/hooks/pre-push && chmod +x .git/hooks/pre-push
   ```

## Architecture (do not violate)

- Two layers: **kernel** (`src/kitegen/*.py`) and **patterns** (`src/kitegen/patterns/`). Patterns contain no new runtime machinery — needed capabilities go into the kernel.
- Everything is an `Executable`: `async execute(state: dict, context: Context) -> dict`. No TypedDict, no reducer annotations — plain dicts.
- New runtime capability → kernel. New prebuilt agentic flow → a factory function in `kitegen.patterns`.
- Search/vector DB/RAG never goes into the kernel — they are user-supplied `@tool`s.

## Code rules (machine-checked where marked)

- **English only**: all code, comments, docs, and string literals are native US English. Non-ASCII text only as external runtime data, never in source. Python files are pure ASCII *[CI]*.
- Naming: `snake_case` funcs/vars, `PascalCase` classes, `UPPER_SNAKE` constants, `_private`. Booleans: `is_/has_/should_`. No abbreviations beyond `llm/id/url/cfg`. Exceptions end in `Error`. *[ruff]*
- Files: target ≤ 300 lines, hard cap 1000. One responsibility per file. *[review]*
- Functions: ≤ 30 lines target, 60 max; complexity ≤ 10 *[ruff C901]*; nesting ≤ 3; params ≤ 5 (config constructors exempt).
- Readability: guard clauses over nesting; no magic values; type hints on all public APIs *[mypy]*; comments explain **why** only; Google-style docstrings with usage examples on public API; dataclasses for structured data; fail loudly.
- Errors/logging: exceptions derive from `KitegenError`; no bare `except`; `logging.getLogger("kitegen")`, no `print`; no blocking I/O in async code.
- Tests: pytest, `tests/` mirrors `src/`; bug fixes ship a failing-first regression test; no real LLM/network calls in unit tests (fake adapters); kernel coverage ≥ 80% *[CI]*.
- Demo code follows the same standards — no exceptions.

## Current conventions to match

- `from __future__ import annotations` at top of every module.
- Module docstring: one-line purpose + usage example.
- Domain vocabulary is fixed: `Executable`, `Context`, `thread_id`, `checkpoint` — no synonyms.
- Patterns vocabulary: `kitegen.patterns` factories (`react`, `router`, `reflection`, `plan_execute`, `deep_research`) return kernel Runnables; compiled graphs are Runnables too (`run`/`stream`/`invoke`/`invoke_stream`); parallel nodes via `Graph.add_parallel`; budgets via `kg.Budget` at run time.
- Existing precedents: events are dataclasses (`NodeStart`...), retries via `RetryPolicy`/`execute_with_retry`, checkpointing via `Checkpointer` protocol.
