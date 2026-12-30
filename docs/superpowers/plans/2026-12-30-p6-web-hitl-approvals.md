# P6 Web-UI HITL for Paper Trading — Implementation Spec

**Date:** 2026-12-30
**Status:** Done
**Implements:** user-approved direction "Web UI 接 HITL" (deferred from P5 scope). Self-contained; extends the stock_assistant example.
**Validated by:** unit tests with the existing fake-trader fixtures (no network); manual browser smoke recorded in this spec (P6.3).
**Gates:** `./scripts/ci.sh` green; frontend `npm run build` succeeds.

---

## 1. Goal and architecture decision

When enabled, paper-trading decisions proposed by the agent wait for a human in the web UI: approve (all or a subset), reject, and only then execute under the usual rule enforcement.

**Architecture: app-level pending approvals, not kernel graph interrupt.** The paper engine is a hand-written orchestration function triggered over HTTP and by a scheduler -- there is no live graph run to pause, and a pending approval must survive a server restart. The kernel's interrupt/resume was already dogfooded with a real LLM in P5.2; here the right pattern is a persisted pending record with explicit resolve endpoints. This is the standard web architecture for human approval and keeps the demo honest rather than contorting the kernel.

**Safety invariant: forced stop-loss sweeps never wait for approval.** Stops are agent-independent protection; they run in every tick regardless of pending state.

## 2. Scope and order

| Step | Item | Est. |
|---|---|---|
| P6.1 | Backend: config flag, pending store, engine gate, resolve endpoints | 2h |
| P6.2 | Frontend: approvals panel + config toggle (App.jsx split) | 1–2h |
| P6.3 | Manual browser smoke, record outcome in this spec | 0.5h |

Each step is a separate commit.

## 3. P6.1 — backend

**Config**: `PaperConfig` gains `require_approval: bool = False`. `update_config_from_dict` handles it; existing validation untouched. Default off = current behavior exactly.

**New module `paper_approvals.py`** (~120 lines): pending-approval store at `data/paper/pending_approval.json`.

- `PendingApproval` dataclass: `id` (timestamp-based), `created_at`, `decisions` (raw dicts: symbol/action/shares/reason), `proposed_equity`, `status` (`"pending"` only -- resolution deletes the record).
- `load_pending() -> PendingApproval | None`, `save_pending(...)`, `clear_pending()`. Atomic write (temp + `os.replace`), same discipline as cache.py.
- At most one pending approval: a new one is never created while one exists (the tick gate below enforces this).

**Engine gate** (`paper_engine._paper_tick_locked`): after the agent proposes decisions (step 3) and before rule execution (step 4):

- If `require_approval` and a pending record exists: skip agent decision-making entirely (no LLM call), run the stop-loss sweep, return `status: "awaiting_approval"` with the pending id.
- If `require_approval` and decisions are non-empty: save pending, run the stop-loss sweep only, return `status: "awaiting_approval"` (executed/blocked reflect stops only).
- If `require_approval` and zero decisions: proceed as today (nothing to approve).
- Flag off: unchanged.

**New endpoints** in `paper_routes.py`:

- `GET /paper/pending` -> the pending record with its decisions, or `{"pending": null}`.
- `POST /paper/approve` with optional body `{"decisions": [index, ...]}` (default: all): loads pending, fetches **fresh prices** via `_fetch_all` (never trust proposal-time prices), rebuilds `_TradeContext` with a fresh account load, runs `_apply_decision` per approved decision (unlisted indices are treated as rejected), snapshots + saves, clears pending, returns the execution summary including per-decision blocked reasons. Serialized under the same `_tick_lock` as ticks.
- `POST /paper/reject`: clears pending, returns `{"status": "rejected"}`. No account mutation.

**Tests** (`tests/test_stock_assistant_paper_approvals.py`, reusing the `isolated` fixture family): flag off = no pending ever; tick creates pending and executes nothing but still sweeps stops; approve-all executes under fresh prices; approve-subset skips the rest; reject clears and mutates nothing; second tick while pending makes no LLM call (`paper_trader.run` not invoked); pending survives a simulated reload.

## 4. P6.2 — frontend

App.jsx is at 998/1000 lines, so the panel is a new component, not an append:

- New `frontend/src/components/PaperApprovals.jsx` (~120 lines): fetches `GET /paper/pending` alongside the existing paper refresh; renders each decision (symbol, action, shares, reason) with a checkbox (default checked); buttons "Approve selected" and "Reject all"; shows resolve result (executed/blocked) via the existing summary display path.
- `App.jsx`: mount `<PaperApprovals/>` in the paper section, pass a refresh callback; add the `require_approval` toggle to the paper config form (one checkbox row, same pattern as existing fields).
- `npm run build` must succeed; `frontend/dist` is the served artifact (backend static mount is intentionally disabled, dev via Vite).

## 5. P6.3 — manual smoke

Boot backend + Vite dev server, enable `require_approval` in the UI, run a forced tick with a real provider if keys allow (else fake decision injection via the config endpoint is acceptable -- record which): pending panel appears, approve subset, account reflects only approved trades, reject clears. Record outcome + screenshots path in this spec.

**Outcome (2026-12-30, real Kimi provider, uvicorn :8000 + Vite :5174):** combined API + browser smoke, all expectations met.

- A forced tick with `require_approval` on produced a pending record holding two real LLM decisions (sell 000725.SZ in full; hold AAPL with reasoning); nothing executed, `status: "awaiting_approval"`.
- `POST /paper/approve` with subset `[0]` re-fetched prices and re-ran rules: the sell was blocked with "CN market closed" (rules re-applied at resolve time, by design); the record resolved and cleared.
- `POST /paper/reject` cleared the pending record without touching the account.
- Browser smoke caught one real bug, fixed before commit: the 15s poll in `PaperApprovals.jsx` re-seeded the checkbox selection to all-checked, clobbering the user's partial selection. The component now only seeds selections when the pending id changes. Re-verified in the browser: unchecked MSFT survived across a 16s poll boundary, and approving the remainder produced a blocked row for AAPL only, with MSFT correctly excluded.
- The user's paper data under `data/paper/` was restored from a pre-smoke backup afterwards.

## 6. Explicitly out of scope

- Editing share counts in the UI (v1 is approve/reject per decision).
- Pending expiry/TTL and multi-pending queues (one record, FIFO by design).
- Rewriting the paper engine as a kernel Graph (ruled out in §1).
- Chat-flow HITL (different surface; no decision artifacts there).

## 7. Definition of done

- P6.1–P6.3 each committed separately; `./scripts/ci.sh` green after each.
- New backend behavior covered by fake-fixture tests including the "no LLM call while pending" assertion.
- Smoke outcome recorded; Status -> Done.
