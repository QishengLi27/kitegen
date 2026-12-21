# Agentic Flow Validation Endpoint Design (/chat/agentic)

- Date: 2026-09-12
- Status: Pending review
- Goal: validate whether the kitegen framework fits agentic flows (dynamic routing, reflective loops, structured verdicts), and compare quality/cost against the existing deterministic pipeline

## 1. Background and motivation

The existing `/chat` pipeline is a fixed three-stage graph, `research → strategy → advice`:
every question (chitchat, single stock, multi-stock comparison) takes the same path. Inside
each node the LLM calls tools autonomously, but the transitions between nodes are hard-coded —
no conditional branching, no loops.

**The primary purpose of this project is not the demo itself, but making the kitegen
framework support more complete capabilities.** The demo is the framework's proving ground
and incubator: any pattern proven general by a second use case should be distilled into a
framework API under `src/kitegen/`, not left in `demo/`.
This design therefore has two deliverables:

1. A working `/chat/agentic` endpoint (the proving ground)
2. An explicit list of framework gaps + general-purpose building blocks ready to enter the
   framework (see §4 and §10)

The new `/chat/agentic` endpoint uses the proposed hybrid architecture:

1. **Deterministic data-fetching steps** (no LLM — cheap, fast, reproducible)
2. **Agentic nodes for analysis**: plan → search → output → judge
3. **The judge decides** whether to loop for refinement or emit the final result

This pattern validates four classes of kitegen agentic capability in one shot:

- Conditional routing (`add_conditional_edges`)
- Cycles in the graph (the judge → plan back-edge)
- Structured output driving control flow (`output_schema`)
- Multi-round state accumulation and bloat control

## 2. Overall structure

```
fetch_data (no LLM, deterministic data fetch)
    ↓
plan ──────────────────────────────┐
    ↓                              │
search (Agent + tools)             │
    ↓                              │ refine (≤ MAX_ITERATIONS)
output (LLM draft)                 │
    ↓                              │
judge (LLM + output_schema) ───────┘
    ↓ accept
END (final advice)
```

Entry: `POST /chat/agentic`; request body identical to `/chat` (`message`, `thread_id`,
`risk_mode`); SSE streaming with an event protocol fully compatible with `/chat` (the
frontend renders it with zero changes).

## 3. Node responsibilities

| Node | Type | Responsibility | Writes to state |
|---|---|---|---|
| `fetch_data` | Pure function, no LLM | Parse symbol(s) from the message; call `fetch_stock` / `compute_signal` / `get_fundamentals` to prepare the data packet. A single failing data source logs a warning and continues — never blocks | `evidence` |
| `plan` | LLM, no tools | Read the question + evidence; produce an analysis plan (sub-questions, gaps). From round 2 on, it can see the judge's feedback | `plan` |
| `search` | `kg.Agent` with tools | Gather evidence per the plan (`lookup_stock` / `get_technical_summary` / `compute_signal`, etc.) | appended to `evidence` |
| `output` | LLM, no tools | Write an advice draft from the evidence, using the `BIDIRECTIONAL_PLAN` structure (EXIT / ADD-ON / DO-NOTHING) | `draft` (overwrite) |
| `judge` | LLM + `output_schema=JudgeVerdict` | Review the draft against a rubric; produce a structured verdict | `judge_verdict`, `feedbacks`, `iteration` |

### 3.1 How fetch_data differs from the existing pipeline

The existing `research` node lets the LLM decide which tools to call (unpredictable, slow,
occasionally misses data). `fetch_data` fixes data-fetching as a code path: every parsed
symbol is guaranteed to have its three data categories — price, signal, fundamentals (when
available). The LLM only consumes data; it doesn't decide what to fetch.

## 4. Goal: making "the objective" a first-class concept

plan → search → output → judge is the generic plan-execute-reflect pattern, and the piece
most worth abstracting is not the nodes but **the "goal" the judge measures against** —
what the judge receives is essentially not a "role" but a set of **acceptance criteria**.

### 4.1 The Goal data structure (candidate framework API, in `src/kitegen/goal.py`)

```python
@dataclass
class Goal:
    """A machine-checkable objective for a reflective agentic loop.

    The judge renders criteria into its rubric prompt and applies
    acceptance/threshold rules to decide accept vs refine.
    """
    criteria: list[str]       # rubric dimensions, e.g. ["evidence_support", "completeness", ...]
    min_score: int = 4        # minimum score per dimension (1-5)
    min_confidence: float = 0.7  # judge's minimum confidence in the draft's quality
    max_iterations: int = 3   # forced-convergence cap, prevents infinite loops
```

Paired with a generic verdict function:

```python
def accepts(verdict: JudgeVerdict, goal: Goal) -> bool:
    """accept iff every dimension >= min_score and confidence >= min_confidence."""
```

### 4.2 JudgeVerdict goes into the framework too

`JudgeVerdict` (verdict/confidence/scores/feedback) is domain-agnostic — it goes into
`src/kitegen/goal.py` alongside Goal. The demo only supplies the criteria text.

### 4.3 The judge node is written around Goal

The judge's system prompt is generated from `goal.criteria`; its verdict logic calls
`accepts()`. Different tasks (chat advice, paper-trading decisions, the morning briefing)
just swap in a different Goal instance — the judge node code itself doesn't change. That
is what it means for "the objective" to go from scattered prompt text to **testable,
reusable, comparable first-class data**.

### 4.4 What we deliberately don't do yet (rule of three)

A one-call package of the whole loop (e.g. `kg.reflection_loop(plan=..., search=..., ...)`)
is **deferred**: we don't yet know what varies and what stays fixed across scenarios, and
abstracting early would freeze incidental details into the framework. This round only puts
Goal/JudgeVerdict — the two building blocks already argued to be general — into the
framework; when a second use case appears (e.g. retrofitting paper-trading decisions),
we'll extract the loop skeleton.

## 5. Judge design

### 5.1 Structured output

Use the framework's `JudgeVerdict` (see §4.2):

```python
class JudgeVerdict(BaseModel):   # src/kitegen/goal.py
    verdict: Literal["accept", "refine"]
    confidence: float          # 0-1, judge's confidence in the draft's quality
    scores: dict[str, int]     # per rubric dimension, 1-5
    feedback: str              # on refine, must state concretely what is missing
```

### 5.2 The Goal instance for this task (demo side)

```python
ADVICE_GOAL = Goal(
    criteria=[
        "evidence_support",  # every conclusion backed by data in evidence (no invented numbers)
        "completeness",      # EXIT / ADD-ON / DO-NOTHING all present, with concrete price levels
        "relevance",         # answers the user's actual question (no generic filler)
        "risk_honesty",      # risks stated explicitly, stop-loss concrete
    ],
    min_score=4,
    min_confidence=0.7,
    max_iterations=3,
)
```

The judge's system prompt is generated from these criteria; the verdict goes through
`accepts(verdict, ADVICE_GOAL)`.

### 5.3 The LLM instance

The judge reuses `_get_llm()` (same as existing agents); its token consumption flows into
`llm_tracker` automatically, making cost comparison with the deterministic pipeline easy.
No separate model configuration is introduced.

### 5.4 Parse-failure policy

An `output_schema` parse failure raises `ValueError`. The judge node catches it:
the first occurrence counts as a refine (feedback = "judge output unparseable");
if it happens again, force-accept the current draft — a judge malfunction must not
fail the whole request.

## 6. Loop control (router)

The router no longer has a standalone MAX_ITERATIONS constant — the cap comes from Goal:

```python
def make_judge_router(goal: Goal):
    """Return a router closing the judge → plan loop per the goal's limits."""
    def judge_router(state) -> str:
        if state["iteration"] >= goal.max_iterations:
            return "accept"      # forced output at the cap, prevents infinite loops
        return "accept" if state.get("judge_verdict") == "accept" else "refine"
    return judge_router
```

- `add_conditional_edges("judge", make_judge_router(goal), {"refine": "plan"})`;
  when the router returns `"accept"`, `mapping.get("accept")` is None → the graph ends
  naturally (per `graph.py:435-440`; no explicit END node needed)
- On the loop back to plan, state carries: this round's `feedback`, the previous `draft`
  (for reference), and the accumulated `evidence`
- Cost estimate: ~2–3 LLM calls per round (plan/output/judge; search depends on tool
  calls), worst case 3 rounds ≈ 9 calls; at Kimi's current speed, ~2–4 minutes per request

## 7. State schema and bloat control

```python
{
    "user_message": str,
    "risk_mode": str,
    "evidence": str,        # data packet accumulated by fetch_data + search (append-only)
    "plan": str,            # current round's analysis plan (overwritten)
    "draft": str,           # latest advice draft (overwritten)
    "feedbacks": list[str], # judge feedback per round (appended)
    "judge_verdict": str,   # "accept" | "refine"
    "iteration": int,
}
```

Bloat-control rules:
- `draft` / `plan` keep only the latest version (overwritten); history never enters state
- `feedbacks` appends per round, but each entry is limited to one concrete
  missing-piece description from the judge
- `evidence` is append-only, but the search node is instructed to add only *new* evidence,
  never repeat what's already there

## 8. SSE events

Reuse the existing event types; the frontend needs no changes (`StageItem` already
supports arbitrary stage names):

| Event | Notes |
|---|---|
| `stage_started` / `stage_done` | Stage names: `fetch_data` / `plan` / `search` / `output` / `judge`; on loop round N the label carries the round (e.g. `🔁 Judge (round 2)`) |
| `progress` | search-node tool calls (the existing ToolCallEvent mechanism works automatically) |
| `stage_output` | the final draft emitted when the judge accepts |
| `token` / `done` | unchanged from the existing protocol |

The `role_to_stage` mapping needs entries added for the agentic graph's agent roles.

## 9. Files involved

Framework building blocks go in `src/kitegen/`; the demo keeps only domain logic — this is
the "the demo serves the framework" principle applied directly:

| File | Change |
|---|---|
| `src/kitegen/goal.py` | **New (framework)**: `Goal`, `JudgeVerdict`, `accepts()`, `make_judge_router()` |
| `src/kitegen/__init__.py` | Export the new symbols |
| `demo/agentic.py` | **New (demo)**: graph definition, node functions, the `ADVICE_GOAL` instance |
| `demo/backend.py` | New `POST /chat/agentic`, reusing `_chat_event_stream`; extend the role_to_stage mapping |
| `tests/test_goal.py` | **New (framework tests)**: accepts thresholds, router convergence |
| `tests/test_demo_agentic.py` | **New (demo tests)** (see §10) |
| `demo/frontend/src/App.jsx` | No change in this phase; validate with curl first. A UI toggle for A/B comparison can come later |

## 10. Test plan (mocked LLM, no real API calls)

Framework layer (`tests/test_goal.py`):

1. `accepts()`: all dimensions pass + high confidence → True; any dimension below
   min_score → False; low confidence → False
2. `make_judge_router()`: iteration at the cap forces accept; verdict=refine below the
   cap → refine

Demo layer (`tests/test_demo_agentic.py`):

3. **Pass first try**: judge accepts on round 1 → full chain runs, exactly 1 iteration
4. **Loop once**: judge refines on round 1 (with feedback) → round-2 plan receives the
   feedback → accept; verify the feedback actually entered round-2 plan's prompt
5. **Forced convergence**: judge refines forever → forced accept at
   goal.max_iterations; verify no infinite loop
6. **Deterministic node**: `fetch_data` parses AAPL out of "Analyze Apple" without
   calling the LLM; a failing data source logs a warning and continues
7. **Judge parse failure**: first time handled as refine, second time force-accept,
   the request as a whole doesn't error
8. **SSE shape**: the event sequence matches the existing protocol (reuse the
   `_chat_event_stream` test pattern)
9. **State bloat**: after 3 loop rounds, state contains no historical drafts

## 11. Validation outcomes (answering "is kitegen a good fit for agentic flows")

After implementation, run the same question (e.g. "Tesla vs BYD") through both `/chat`
and `/chat/agentic`, and compare:

- Output quality: does the judge mechanism actually improve advice completeness
  (manual side-by-side + judge scores)
- Latency / token cost: reuse the `/usage` stats
- Framework experience: do conditional edges + cycles + structured output feel natural
  to write; do they expose framework gaps (e.g. parallel fan-out, dynamic nodes,
  cross-round Memory support)

**The framework-gap list is a first-class deliverable**: every "the framework doesn't
support this / this is awkward" point found during validation goes into §13 with a
proposed API shape, as roadmap input for kitegen's next phase.

Conclusions go into the "Validation results" section of this file (to be filled in
after implementation).

## 12. Explicit exclusions (YAGNI)

- No parallel fan-out / fan-in (the framework's current `edges: dict[str, str]` doesn't
  support it; this validation doesn't touch it)
- No supervisor-style dynamic multi-agent orchestration
- No human-in-the-loop approval (`interrupt()`/`resume()` reserved for the next round
  of validation)
- No replacement of the existing `/chat` pipeline — the two paths coexist
- No new frontend UI (curl validation first)
- No one-call framework packaging of the whole loop (`kg.reflection_loop(...)`) —
  extract it after the second use case appears

## 13. Validation results and framework-gap list

(To be filled in after implementation and comparison testing)
