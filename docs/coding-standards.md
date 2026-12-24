# kitegen Coding Standards

**Date:** 2026-12-20
**Status:** Approved
**Applies to:** all code in this repo — human-written or AI-generated, new features, bug fixes, and refactors.
**Enforcement:** ruff (lint+format) is already configured in `pyproject.toml` and is the baseline. Items marked *[review]* rely on code review rather than tooling.

> Rationale: in spec-driven / AI-assisted development, the standards file is the AI's long-term memory. Every rule here should be mechanically checkable where possible, and unambiguous where not.

---

## 1. Naming

Based on PEP 8 + Google Python Style Guide.

| Kind | Convention | Example |
|---|---|---|
| Variables / functions / methods | `snake_case` | `execute_with_retry` |
| Classes / exceptions | `PascalCase` | `CircuitBreaker`, `KitegenError` |
| Constants | `UPPER_SNAKE` | `DEFAULT_TIMEOUT` |
| Private members | leading `_` | `_stream_queue` |
| Modules | short `snake_case` | `checkpoint.py` |

Rules:

1. **Booleans read as questions**: `is_grounded`, `has_budget`, `should_retry`. Never `flag`, `check`.
2. **Functions are verb phrases** (`create_platform`, `emit_event`); **classes are noun phrases** (`PostgresSaver`, `TokenTracker`).
3. **No abbreviations** except industry-universal ones (`llm`, `id`, `url`, `cfg`). Write `checkpointer`, not `ckptr`.
4. **No single-letter names** except loop indices and comprehensions of ≤ 1 line.
5. **Use domain vocabulary consistently**: `Executable`, `Context`, `thread_id`, `checkpoint` mean one thing each. Don't introduce synonyms (`session_id` vs `thread_id`). *[review]*
6. **Test names describe behavior**: `test_resume_merges_saved_state_under_new_state` — unit, scenario, expectation. *[review]*
7. Exceptions end with `Error`; events (dataclasses in core) are bare nouns: `NodeStart`, `ToolCallEvent`.
8. **English only**: all code, comments, docstrings, docs, examples, and string literals are native US English. Non-ASCII text may appear only as external data at runtime (e.g. API responses), never in the source. Python files (src/tests/examples) are pure ASCII — em/en dashes, arrows, box-drawing, and emoji are replaced by ASCII equivalents (`--`, `->`, `-`). Markdown docs may keep standard English typography. *[CI: ASCII gate on .py]*

---

## 2. File Length

AI-generated code tends to bloat files; small files also fit review and context windows better.

| Threshold | Lines | Action |
|---|---|---|
| Target | ≤ 300 | — |
| Warning | 300–1000 | justify or split at next touch |
| Hard cap | 1000 | must split before merge |

- `graph.py` was split into `graph.py` (builder) + `_runner.py` (compiled runner) — done (see §9 decisions).
- **One primary responsibility per file.** Helper classes serving the primary class may live in the same file; a second unrelated class gets its own file.
- Exempt: generated code and long literal data tables (put those in dedicated modules).
- Module docstring at top: one-line purpose + usage example for non-trivial modules (existing convention, keep it). *[review]*

---

## 3. Function Length & Complexity

Based on Clean Code / Code Complete guidance.

| Metric | Target | Hard cap |
|---|---|---|
| Function body length | ≤ 30 lines | 60 lines |
| Cyclomatic complexity | ≤ 10 | 15 |
| Nesting depth (if/for/try) | ≤ 3 | 4 |
| Parameters | ≤ 5 | 8 (use config dataclass beyond) |

- **One function, one job.** If you describe what it does with "and", split it.
- Long `execute()` methods (the Executable pattern) are the natural exception candidate — split internal stages into private helpers named `_do_<stage>()` (precedent: `Agent._render_system_prompt`, `_finalize_output`).
- Constructor parameter lists may exceed the cap when the object is a configuration surface (e.g. `Agent.__init__`); logic functions may not.

---

## 4. Readability

1. **Guard clauses over nesting**: return/raise early; the happy path stays at the left margin. *[review]*
2. **No magic values**: timeouts, limits, ratios are named constants or constructor params. `max_iterations=5` in a signature is fine; `if iteration > 5:` is not. *[review]*
3. **Explicit over clever**: no one-liners that require re-reading; no double negations; no side effects inside expressions.
4. **Type hints on all public APIs** — signatures of public functions/methods are fully annotated (`from __future__ import annotations` per existing convention). Private helpers: annotate when non-obvious. *[review until checker adopted — see §8]*
5. **Comments explain why, never what.** The code says what; history says when; comments say *why it's this way*. Remove commented-out code instead of committing it. *[review]*
6. **Docstrings**: public classes and public methods of user-facing API (`Agent`, `Graph`, `tool`, checkpoint savers) get a docstring with a minimal usage example. Internal helpers: one line if the name isn't self-explanatory. Style: Google. *[review]*
7. **Dataclasses for structured data** (precedent: events, `NodeTrace`, `RetryPolicy`). No bare tuples with 3+ fields.
8. **Fail loudly**: invalid input raises immediately with a clear message (precedent: structured-output parse failures raise). No silent `except: pass`, no returning `None` to signal errors.

---

## 5. Error Handling & Logging

1. Domain exceptions derive from `KitegenError`; catch specific exceptions only, never bare `except`.
2. Retries go through `RetryPolicy` / `execute_with_retry` — don't hand-roll retry loops.
3. Logging via `logging.getLogger("kitegen[.sub]")`; no `print` in library code. Levels: `debug` internal state, `info` lifecycle (run start/end), `warning` recoverable anomalies, `error` failures that surface.
4. Async code never calls blocking I/O directly (wrap with `asyncio.to_thread` if unavoidable).

---

## 6. Testing

1. Framework: pytest with `asyncio_mode = "auto"` (configured).
2. Every bug fix ships with a failing-first regression test. *[review]*
3. Every public behavior change ships with tests; internals may be tested through the public API.
4. Structure: `tests/` mirrors `src/kitegen/` module layout; one test file per module.
5. Pattern: Arrange–Act–Assert, one behavior per test.
6. No network/LLM calls in unit tests — fake adapters (extend the existing fake-LLM test pattern).
7. Coverage: kernel modules (`core`, `graph`, `_runner`, `agent`, `tool`) ≥ 80% line coverage; new code may not decrease it. *[CI]*

---

## 7. Spec-Driven Workflow Rules (AI collaboration)

These govern *how changes are made*, not just the code:

1. **Spec before code**: any change touching ≥ 2 files or adding a public API starts as a spec/plan doc under `docs/superpowers/specs/` or `plans/`, approved before implementation. Bug fixes touching one file may go straight to code.
2. **One concern per change**: a PR/commit does one thing. Renames, moves, and formatting sweeps are separate commits from logic changes — never mixed. *[review]*
3. **Diff discipline**: AI-generated changes aim for ≤ 400 changed lines per step; larger work is split into stacked steps (as in the P0–P4 plan).
4. **Docs move with code**: if behavior changes, the same commit updates docstrings, README examples, and any spec that described the old behavior. *[review]*
5. **Definition of done**: `ruff check` + `ruff format` clean, tests green, no dead code or unused imports left behind.
6. **Commit messages**: imperative mood, scoped (`graph: add parallel fan-out`, `agent: remove forced final-answer prompt`).

---

## 8. Tooling (adopt with this document)

| Tool | Purpose | Status |
|---|---|---|
| ruff (lint + format) | style baseline, import order | ✅ configured (line-length 100) |
| ruff `C901` | complexity cap (§3) | ✅ adopted: max-complexity = 10 |
| mypy | type checking (§4.4) | ✅ adopted, strict-ish (`disallow_untyped_defs`) on `src/kitegen` |
| pytest-cov + CI | coverage gate (§6.7) | ✅ adopted: kernel ≥ 80%, enforced in CI |
| GitHub Actions | run lint + types + tests + coverage on every push/PR | ✅ adopted |

---

## 9. Decisions (approved 2026-12-20)

1. **File hard cap = 1000 lines** (not 500). Target ≤ 300 remains.
2. **`graph.py` (442) split** — done: builder stays in `graph.py`, compiled runner moved to `_runner.py` (private module; public imports unchanged).
3. **`Agent.execute` (~110 lines) refactored** into stage helpers — the demonstration case for §3.
4. **Type checker = mypy**, scoped to `src/kitegen` with `check_untyped_defs` + `disallow_untyped_defs` — every def is fully annotated. Ratchet further toward `strict` over time.
5. **Coverage gate 80% on kernel enforced in CI now** (not measure-only).
6. **Docstrings: Google style** confirmed.
7. **`demo/` follows the same standards** — no relaxation.
