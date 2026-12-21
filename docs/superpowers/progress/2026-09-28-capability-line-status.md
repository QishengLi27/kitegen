# Progress Snapshot: Capability Track + Agentic Main Track

- Date: 2026-09-28
- Status: **Paused** (user switched to other work; resume from here)
- Related doc: `docs/superpowers/specs/2026-09-12-agentic-chat-endpoint-design.md` (agentic spec, pending review, **uncommitted**)

## One-line status

Capability track Steps 0–3 are done and committed (`d79ae15`). The agentic spec has been
through a feasibility analysis, but **6 risks have not been written back into the spec**.
The manifest direction has one **open decision** that affects the Goal design in spec §4.

---

## 1. Done: capability track (commit d79ae15)

A 5-step plan laying the groundwork for agentic nodes; the first 4 steps landed:

| Step | Content | Deliverables |
|---|---|---|
| 0 | Tool-description discipline convention + 11-tool audit | `docs/tool-description-convention.md`; boundary paragraphs added to 4 tools (`lookup_stock` / `get_fundamentals` / `get_technical_summary` / `list_my_positions`) |
| 1 | Tool metadata fields (TDD) | `src/kitegen/tool.py`: `domain` / `cost` / `side_effect`, passed through by the decorator; `tests/test_tool.py` |
| 2 | Backfill annotations on demo tools (TDD) | All 11 tools annotated; `tests/test_demo_tools.py` (pins the annotation contract) |
| 3 | Catalog rendering (TDD) | `src/kitegen/capability.py`: `capability_catalog()`, exported as `kg.capability_catalog`; `tests/test_capability.py` |

Test baseline: full suite **115 passed** (2 warnings are a pre-existing FastAPI
deprecation, unrelated).

### Key findings (don't forget when resuming)

1. **The first-paragraph rule**: `_build_description` sends only the docstring's first
   paragraph into the LLM schema. `record_position`'s carefully written trigger examples
   **never reach the model** (the analyst's goal prompt currently covers for this).
   Whether to compress trigger words into the first paragraph = changing the
   model-visible surface — **deliberately deferred to Step 4**.
2. **The `cost` field's semantics were corrected to "number of external calls"**:
   `get_technical_summary` / `compute_signal` downgraded from expensive to moderate
   (one historical fetch each); `calculate_position_size` upgraded from cheap to moderate
   (calls fetch_stock linearly in the number of positions). The three-field design
   validated cleanly, no awkward cases.
3. **Metadata never enters the LLM schema** — pinned by a dedicated test; changes to the
   model-visible surface go through Step 4 only.

### Not done: Step 4 (plan → search tool selection)

Depends on the agentic graph's structured plan output (`Plan.needed_capabilities`).
**Folded into the agentic main track — not standalone prerequisite work.** Validation =
the A/B comparison in spec §11 (all tools vs. catalog-filtered, comparing tokens and
judge scores).

## 2. Agentic spec feasibility analysis (done 2026-09-22, not written back)

**Conclusion: feasible, no blockers.** Every framework primitive the spec relies on was
verified in code (conditional edges `graph.py:112`, graph loops `graph.py:214`, natural
termination on mapping miss `graph.py:435-440`, `output_schema` ValueError semantics
`agent.py:218-253`, SSE protocol `backend.py:271-354`).

### 6 risks to write back into the spec

1. **Cost estimate is ~2× too low**: spec §6 says 2–3 LLM calls per round; in reality
   plan(1) + search-internal ReAct(≥2) + output(1) + judge(1) = **4–8 calls/round**,
   worst case 3 rounds ≈ 12–24 calls, not 9. This directly affects the expectations in
   the §11 cost comparison.
2. **Checkpoint state-merge trap**: a second request on the same thread_id merges over
   the checkpoint (`graph.py:202-206`) and inherits a stale `iteration: 3` → the router
   force-accepts on the first round. **The endpoint must explicitly reset `iteration: 0`
   and an empty `feedbacks` in the initial state**; `fetch_data`/`plan` should use
   `setdefault`. Spec §7 doesn't say this yet.
3. **`evidence` overwrite risk**: `Agent.execute` does `state[output_key] = ...` —
   an **overwrite** (`agent.py:208`). If search is registered directly with
   `output_key="evidence"` it clobbers fetch_data's data. Must use the wrapper-node
   pattern (see `_research_node`): run the agent, then append to state yourself.
4. **judge must be a wrapper node**: a `ValueError` from `output_schema` parsing is not
   caught by the graph's retry layer (`_execute_node` only catches `InterruptError` /
   `LLMRetryableError`); a bare Agent would kill the whole request. Spec §5.4's
   try/except direction is right — it needs to be stated explicitly as living in a
   wrapper node.
5. **Transient API errors are not retried**: `OpenAIAdapter.chat` doesn't raise
   `LLMRetryableError`, so the graph's `max_retries=2` does nothing for it. The agentic
   path makes 3–4× more LLM calls, so mid-request failure rates rise proportionally.
   Can be handled in a demo wrapper, or logged as a framework gap in §13.
6. **Minor**: Kimi is missing from the `PRICING` table (`llm.py:17-30`), so §11's cost
   comparison would show $0 (token counts still usable — add a pricing row first or
   compare tokens); the frontend's `StageItem key={s.stage}` (`App.jsx:969`) collides on
   React keys when loop rounds reuse stage names — "zero frontend changes" doesn't hold
   when displaying loops in the UI, though curl-first validation is unaffected.

**Latency expectation**: Kimi at 2–4 min per call × ~20 calls worst case → 3 rounds could
take 10–20+ min. Recommend the demo default to `max_iterations=2`.

## 3. Open decision: the manifest direction ⏸

User's vision: skills / capabilities / nodes all declared as YAML manifests.

**Nothing is a manifest today**: capabilities are decorator annotations (in code), the
catalog renders at runtime; skills don't exist yet; nodes are Python functions +
`graph.add_node()`.

**Analysis conclusion** (full reasoning in the conversation record, key points below):

- Fit: Skill ✅ (almost pure data) > Graph wiring ✅ (edges are already a dict) >
  Capability ⚠️ (facts are configurable but the function body is always code;
  reference-by-name risks drift)
- Only one healthy shape: "**code registers implementations, the manifest selects /
  wires / fills parameters, a loader validates strictly**"
- The decisive criterion is **the number of flow variants**: 1 pipeline (today) = pure
  negative return; the cost pays off only when variants multiply
- **This decision affects spec §4**: if we go the manifest route, `Goal` needs a
  serialization interface reserved (`Goal.from_yaml()` or similar); the current plain
  dataclass is naturally compatible, no rush

**Default recommendation (if no new information when resuming)**: finish the agentic
main track in code form first; when paper trading becomes the second use case, decide
with real evidence.

## 4. Next steps on resume (in order)

1. ☐ Decide the manifest direction (default: defer, see §3)
2. ☐ Write §2's 6 risks back into the agentic spec (§6 cost estimate, §7 add the
   state-reset rule, §3 node table noting the wrapper-node pattern, §5.4 explicit judge
   wrapper, §13 candidate gaps)
3. ☐ Add capability content to the spec: plan outputs `Plan.needed_capabilities`, the
   search node uses `capability_catalog` + domain filtering (Step 4's proper home)
4. ☐ Commit the agentic spec (currently untracked; can go in with the revisions)
5. ☐ Produce an execution plan via `/superpowers:writing-plans`
6. ☐ Implement + §11 A/B comparison → backfill the §13 framework-gap list

## 5. Long-term vision notes (settled during this round of discussion)

- **Goal as a first-class citizen** (spec §4): the judge's basis is "acceptance
  criteria", not "role"; `Goal`/`JudgeVerdict`/`accepts()` go into the framework; per
  the rule of three, don't package the whole loop yet
- **Full skill packaging** (goal + criteria + plan template + capability set) waits for
  the second use case
- **Manifest vision**: skill manifest → graph wiring manifest → capabilities stay in code
- **If YAML is used, it does exactly two things**: export snapshots (read-only artifacts)
  or deploy-time overlays (strictly validated) — never the source of truth
