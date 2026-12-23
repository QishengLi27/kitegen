# P3 Examples, Docs & v0.2 Release Prep — Implementation Spec

**Date:** 2026-12-23
**Status:** Approved
**Implements:** P3 of `docs/superpowers/specs/2026-12-20-patterns-library-design.md` §6.
**Validated by:** real-LLM smoke run (2026-12-23, Kimi k3-256k, 2 research rounds, 9 235 tokens, live token stream + branch paths + budget all correct).
**Gates:** `ruff check` + `ruff format --check` + `mypy` + `pytest` green; kernel coverage ≥ 80%.

---

## 1. Scope and order

| Step | Item | Est. |
|---|---|---|
| P3.1 | `examples/deep_research` — promoted smoke script + better search | 1–2h |
| P3.2 | Move stock assistant `demo/` → `examples/stock_assistant/` | 1–2h |
| P3.3 | README rewrite (patterns-first) + CHANGELOG + LICENSE | 1h |
| P3.4 | Version bump 0.2.0 + release checklist | 0.5h |

Each step is a separate commit (P3.2 is a pure move commit + a fixup commit only if needed). Actual PyPI upload is manual by the repo owner — out of scope here.

## 2. P3.1 — `examples/deep_research`

Promote `scratch/smoke_deep_research.py` (validated against a real provider) into the flagship example.

```
examples/deep_research/
├── README.md          # what it shows, how to run, sample output
├── main.py            # streaming CLI entry point
└── search.py          # search tools: Wikipedia (no key) + Tavily (TAVILY_API_KEY)
```

- **Search**: `search.py` provides `wikipedia_search` (default, no key — from the smoke run) and `tavily_search` (used when `TAVILY_API_KEY` is set; `requests` only, no SDK dependency). Selection is automatic with an explicit `--search` override.
- **Streaming display**: live node/branch progress (`search_all[1]` paths), token-event counter per node, final budget report. No new dependencies — plain stdout, no rich/web UI (a web UI duplicates the stock assistant's and adds nothing to the example's purpose).
- **CLI args** (argparse): question, `--max-depth`, `--breadth`, `--budget`, `--search`. Defaults match the validated smoke run (depth 2, breadth 2, 30k budget).
- No tests for example glue; `search.py` URL-building/response-parsing gets 2–3 small tests with mocked `requests.get` (no network), consistent with "no real network in unit tests".

## 3. P3.2 — stock assistant → `examples/stock_assistant/`

Pure mechanical move, one commit:

- `git mv demo examples/stock_assistant`; the package import name changes `demo.*` → `examples.stock_assistant.*` (add `examples/__init__.py` if needed for imports).
- Update all references: `tests/test_demo_*.py` imports (rename test files to `test_stock_assistant_*.py`), `demo` extra in pyproject → `examples` extra (or keep extra name `demo`? **Decision: rename to `stock` for clarity**), CI ruff/pytest paths, README links, `demo/README.md` moved with content.
- Python files keep working as a package: verify `python -m examples.stock_assistant.backend` boots (import-level check only; no live server test in CI).
- The smoke-proven `.env` convention stays: `examples/stock_assistant/.env.example` unchanged.

## 4. P3.3 — README + CHANGELOG + LICENSE

- **README rewrite, patterns-first**: tagline (composable agentic patterns library), 30-second `deep_research` quickstart, the five patterns table, kernel capabilities (event bus, parallel, budget, checkpoint, HITL), nesting example, examples index. Stock assistant becomes one entry under Examples, no longer the headline.
- **CHANGELOG.md**: Keep-a-Changelog format; v0.2.0 entry covering P0–P3 (unified event bus, token streaming, ReAct loop, parallel fan-out, budget, five patterns, graph split, add_node Runnable fix, demo move). v0.1.0 retro entry one-liner.
- **LICENSE**: MIT (pyproject already declares MIT; the file itself is missing — required for PyPI).

## 5. P3.4 — Version bump + release checklist

- `pyproject.toml`: `version = "0.2.0"`, description updated to patterns positioning, keywords + `deep-research`, classifiers unchanged (still Alpha).
- Verify `python -m build` (or `pip wheel`) produces a wheel containing `kitegen/patterns/`.
- Release checklist in the PR/commit message for the owner: tag v0.2.0, `twine upload`, GitHub release notes from CHANGELOG.

## 6. Definition of done

- Gates green; demo tests pass under their new paths; example READMEs accurate (commands actually run).
- `pip install -e .` exposes `kitegen.patterns` and the examples run with only `.env` configured.
- Plan marked Done; design spec §6 P3 row satisfied except the manual PyPI upload.

## 7. Out of scope

- PyPI upload, git tagging, GitHub release (owner actions).
- Web/streaming UI for deep_research beyond the CLI display.
- FastAPI `on_event` → lifespan migration in the stock assistant (separate small refactor).
- P4 (HITL tiers, eval harness).
