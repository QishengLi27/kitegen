# P4 HITL Tiers & Eval Harness — Implementation Spec

**Date:** 2026-12-24
**Status:** Done
**Implements:** P4 of `docs/superpowers/specs/2026-12-20-patterns-library-design.md` §6.
**Validated by:** 212 unit tests green (fake adapters, no network) on 2026-12-24, including 16 HITL interrupt/resume tests and 5 golden runs; eval.py at 100% coverage, kernel total 84%. Demo-level validation deferred until the patterns stabilize per the repo owner's "no release until demo-proven" rule.
**Gates:** `ruff check` + `ruff format --check` + `mypy` (strict defs) + `pytest` green; kernel coverage ≥ 80%; pure ASCII in all `.py` files.

---

## 1. Goal

Two capabilities that make the patterns trustworthy in real use:

- **P4a — HITL tiers**: let a human approve (or edit) what a pattern is about to do, without any new runtime machinery.
- **P4b — eval harness**: a small, pure-function module for grading pattern outputs (citations, plan coverage, clean runs), usable in tests and in user CI.

Both are additive: no breaking changes, no kernel modifications.

## 2. Scope and order

| Step | Item | Est. |
|---|---|---|
| P4.1 | Approval-node helper + `plan_execute(hitl=...)` | 1–2h |
| P4.2 | `deep_research(hitl=...)` | 1h |
| P4.3 | `kitegen.eval` module (pure grading functions) | 1–2h |
| P4.4 | Golden-case tests wiring eval to all five patterns | 1h |

Each step is a separate commit. P4.1 and P4.2 are independent of P4.3/P4.4 and could ship in either order; the table order is recommended because P4.1 establishes the approval-node idiom that P4.2 reuses.

## 3. P4a — HITL tiers

### 3.1 Design constraint

The kernel already has everything needed: `kg.interrupt(payload)` raises `InterruptError`, the runner checkpoints `state["_interrupted_at"]`, and `app.resume(data, thread_id=...)` re-executes the interrupted node with `state["_resume_data"] = data`. **No kernel changes.** The approval point is just a node.

### 3.2 Approval-node idiom (new private helper)

One shared helper, `src/kitegen/patterns/_hitl.py` (private to patterns, not exported from `kitegen`):

```python
def make_approval_node(
    *,
    name: str,
    build_payload: Callable[[dict], dict],
    apply_decision: Callable[[dict, dict], dict],
) -> NodeSpec:
    """Build an idempotent approval node.

    First execution: build_payload(state) -> payload, then kg.interrupt(payload).
    Re-execution after resume: read state["_resume_data"], apply_decision(state, data).

    Resume data contract:
        {"approved": bool, ...optional edited fields...}
    Rejection: apply_decision sets state["_hitl_rejected"] = True and clears the
    pending work; the downstream router checks the marker and ends the run.
    """
```

The node is idempotent by construction: the interrupt path never mutates state, so re-execution after resume is safe (same rule the kernel docs already state for interrupted nodes).

### 3.3 API surface

Two factories gain one keyword-only parameter. No other signatures change.

**`plan_execute(..., hitl: Literal["off", "plan", "steps"] = "off")`**

| Value | Behavior |
|---|---|
| `"off"` | Current behavior, unchanged. Default. |
| `"plan"` | One approval node after the planner: human approves/edits the step list before any execution. Payload: `{"kind": "plan", "steps": [...]}`. Resume may carry edited `steps`. |
| `"steps"` | Plan approval **plus** one approval node before each step execution (loop). Payload per step: `{"kind": "step", "index": i, "step": ..., "remaining": n}`. Resume may carry an edited `step` (replaced in place) or skip via `{"approved": true, "skip": true}`. |

**`deep_research(..., hitl: Literal["off", "plan"] = "off")`**

| Value | Behavior |
|---|---|
| `"off"` | Current behavior, unchanged. Default. |
| `"plan"` | One approval node after the planner, each round: human approves/edits that round's queries before the parallel search fan-out. Payload: `{"kind": "queries", "depth": d, "queries": [...]}`. Resume may carry edited `queries`. |

Why only these two patterns: `react`/`router`/`reflection` have no distinct plan artifact a human can meaningfully approve — their decisions are single LLM calls, and interrupting each one is the existing "interrupt any node" recipe, already documented. The tiers target artifacts (plans, query batches), not individual calls.

### 3.4 Rejection semantics

`{"approved": false}` means "stop here": the approval node sets `state["_hitl_rejected"] = True` with the payload echoed under `state["hitl_rejection"]`, and the pattern's existing conditional edge routes to the end node instead of continuing. The run completes normally (not an exception) so the caller can inspect state. This is documented in each factory's docstring with a resume example.

### 3.5 Naming decisions (open for review)

- Parameter name `hitl` and value set above — chosen over `approval=`/`human_in_the_loop=` for brevity and because "HITL" is the established term in the kernel docs.
- Rejection marker keys `_hitl_rejected` / `hitl_rejection` — the underscore form marks "internal control flow", matching `_interrupted_at` precedent.

## 4. P4b — eval harness

### 4.1 Placement

New module `src/kitegen/eval.py`, exported from `kitegen` (`kg.eval`). It is a library capability (users grade their own agents in their CI), so it lives in `src` — with full docstrings, type hints, and the ASCII/pydocstyle gates that implies. Pure functions only: no I/O, no LLM calls, no kernel imports beyond event/state types.

### 4.2 API (all pure, all `-> float` in [0, 1] or `-> bool`/`None`)

```python
def citation_accuracy(report: str, findings: list[dict]) -> float:
    """Fraction of [Sn] citations in report that resolve to a finding source."""

def has_fabricated_sources(report: str, findings: list[dict]) -> bool:
    """True if the Sources section lists URLs/titles absent from findings."""

def step_coverage(state: dict) -> float:
    """Fraction of plan_execute steps with a recorded executor result."""

def reflection_progress(state: dict) -> bool:
    """True if the reflection score improved or max iterations was respected."""

def assert_run_clean(state: dict, events: list[Event]) -> None:
    """Raise EvalError if the run hit budget_exceeded, NodeError, or _hitl_rejected."""
```

`EvalError` derives from `KitegenError` (per error-hierarchy rule). Exact signatures finalized at implementation; the set above is the committed surface.

### 4.3 Golden-case tests (P4.4)

`tests/golden/` with recorded fake-LLM transcripts: one per pattern, asserting the eval metrics hold on a known-good run (e.g. deep_research golden run has `citation_accuracy == 1.0` and `not has_fabricated_sources`). Fakes, no network — same rule as all unit tests.

## 5. Files touched (forecast)

| Step | Files |
|---|---|
| P4.1 | `patterns/_hitl.py` (new), `patterns/plan_execute.py`, `tests/test_hitl_plan_execute.py` (new) |
| P4.2 | `patterns/deep_research.py`, `tests/test_hitl_deep_research.py` (new) |
| P4.3 | `src/kitegen/eval.py` (new), `src/kitegen/__init__.py`, `tests/test_eval.py` (new) |
| P4.4 | `tests/golden/*` (new) |

README gets one short section per feature in the same commit as P4.2 and P4.3 (docs move with code). No pyproject changes, no new dependencies.

## 6. Definition of done

- All four steps committed separately, each green on: ruff check + format, mypy strict defs, full pytest, kernel coverage ≥ 80%.
- Every new public name has a Google-style docstring with a usage example.
- HITL resume flows tested end-to-end with `InMemoryCheckpointer`: interrupt -> resume approve -> completes; interrupt -> resume reject -> ends with rejection marker; edited steps/queries honored.
- This spec's Status updated to Done with the validating test run noted.
