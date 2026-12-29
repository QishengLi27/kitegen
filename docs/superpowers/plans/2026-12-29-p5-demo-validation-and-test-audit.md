# P5 Demo Validation of HITL + Test-Environment Audit — Implementation Spec

**Date:** 2026-12-29
**Status:** Done (P5.3 audit outcome: no further fixes needed -- all nine monkeypatch targets verified as real use sites, remaining wall-clock calls are injection seams, elapsed timers, or record timestamps; pytest green under UTC, Asia/Shanghai, and America/New_York. P5.4 added the machine guard so the flake class cannot regrow.)
**Implements:** post-P4 hardening; user-approved scope "A+B" (demo-proven HITL + CI-flake eradication). The 2026-12-20 design doc's rollout table ends at P4, so this spec is self-contained.
**Validated by:** real-LLM smoke runs (Kimi via OpenAIAdapter, 2026-12-29) for P5.1–P5.2 -- all four scenarios passed: (1) approve as-is completed with cited report; (2) edited queries were displayed correctly and honored after resume; (3) round-1 rejection skipped `search_all` entirely (`findings: 0`), ending cleanly with a thin report and no crash; (4) `plan_execute(hitl="steps")` approved the plan, skipped step 1 (`"(skipped by reviewer)"`), executed an edited step 2, looped through remaining approvals, and finished with `step_coverage == 1.0` and `assert_run_clean` green. One smoke observation: interrupting per step means a 3-step plan prompts 4 times -- expected, documented in the factory docstring. Unit tests (fake adapters) cover P5.3–P5.4.
**Gates:** `./scripts/ci.sh` green (ruff, ASCII, mypy, pytest TZ=UTC, kernel coverage >= 80%).

---

## 1. Why

P4 shipped HITL tiers and the eval harness with fake-LLM tests only. Per the repo owner's "no release until demo-proven" rule, the features must survive a real provider before v0.2. Separately, CI has now failed three times from environment drift (ASCII, timezone, wall-clock) — P5.3/P5.4 eradicate that class at the root and add a machine guard so it cannot regrow.

## 2. Scope and order

| Step | Item | Est. |
|---|---|---|
| P5.1 | `examples/deep_research --hitl plan` interactive approval CLI | 1–2h |
| P5.2 | Real-LLM smoke: HITL approve/edit/reject on deep_research + plan_execute | 1h |
| P5.3 | Wall-clock + patch-target audit in examples/src; fix findings | 1–2h |
| P5.4 | Machine guardrail (CI lint) + README sync | 0.5h |

Each step is a separate commit. P5.2 is manual validation recorded in this spec (like P3.1), not new code.

## 3. P5.1 — interactive approval in the deep_research example

`examples/deep_research/main.py` gains `--hitl plan`:

- Run with a `MemorySaver` checkpointer and a generated `thread_id`.
- On an `Interrupt` event (payload `{"kind": "queries", "depth": d, "queries": [...]}`): print the payload, prompt `[a]pprove / [e]dit / [r]eject` on stdin; edit reads a comma-separated replacement query list; then `resume({"approved": ..., "queries": ...}, thread_id=...)`.
- Default behavior (no flag) is unchanged.
- Unit-testable seam: the prompt/parse loop is a small function taking an input callable (injectable, fakeable) so tests never touch stdin. 2–3 tests with a fake input sequence; no network.

Out of scope: wiring HITL into the stock_assistant web UI (a much larger lift; revisit after the CLI proves the ergonomics).

## 4. P5.2 — real-LLM smoke (manual, recorded)

Run against the same provider used for the P3 smoke (Kimi), record outcomes in this spec:

1. `examples/deep_research --hitl plan`: approve as-is -> run completes with cited report.
2. Same, with an edited query list -> findings reflect the edit.
3. Same, rejected at round 1 -> run ends with `_hitl_rejected`, thin report, no crash.
4. `plan_execute(hitl="steps")` scratch run: approve plan, skip one step, edit another -> `step_results` reflect both.

`kg.eval.assert_run_clean(state)` plus `citation_accuracy` on run 1 serve as the pass criteria (dogfooding P4b).

## 5. P5.3 — wall-clock + patch-target audit

Two mechanical sweeps, fixes in the same commit:

- **Wall clock**: grep `date.today()`, `datetime.now()`, `time.time()` in `examples/` and `src/`. Every call site that tests (directly or indirectly) depend on gets injected — same pattern as the `tradable` fix: the dependency flows in through a parameter/context, the call site lives at the composition root. Known suspect: `paper_engine`'s `today=date.today()`.
- **Patch-target consistency**: for every `monkeypatch.setattr("module.attr", ...)` in `tests/`, verify the patched module is the module that actually *uses* the attribute at run time (the `paper_rules` class of bug). Fix either the test target or (preferably) the import structure so the seam is real.
- Any fix ships with the test that already covers it going green under both `TZ=UTC` and `TZ=Asia/Shanghai` (run pytest twice locally to prove it).

## 6. P5.4 — guardrail + README sync

- Extend the ASCII-style CI gate with a banned-pattern check: direct `date.today()` / `datetime.now()` calls outside an explicit allowlist (composition roots). Implemented as a small Python check in `scripts/ci.sh` and `ci.yml`, same style as the ASCII gate.
- README sync: add `eval.py` to the Layout section, refresh the test count, and mention the HITL tiers + eval module where the patterns table lives (one line each; the HITL section already exists).

## 7. Definition of done

- P5.1–P5.4 each committed separately; `./scripts/ci.sh` green after every step.
- P5.2 outcomes recorded in this spec; Status -> Done.
- `TZ=UTC pytest` and `TZ=Asia/Shanghai pytest` both green (P5.3 proof).
- No public API changes; no new dependencies.
