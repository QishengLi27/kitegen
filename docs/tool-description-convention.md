# Tool Description Convention (the model-side contract for capabilities)

- Date: 2026-09-22
- Status: In effect
- Scope: every function decorated with `@kg.tool` (in `demo/` and future framework contrib)

A tool's docstring is the **only basis** the LLM has for choosing and using the tool — it is
API documentation written for the model, not a comment for humans. This convention defines
the paragraph structure of that docstring.

## 1. The key mechanism: only the first paragraph reaches the schema

`kitegen.tool._build_description` takes only the **first paragraph** of the docstring
(everything before the first `\n\n`) as the `description` sent to the LLM. Later paragraphs
currently do not reach the OpenAI/Anthropic schema.

Hard rules that follow:

- **The first paragraph must be self-contained**: what it does + when to use it, compressed
  into one paragraph. Guidance the model can't see is guidance that doesn't exist.
- **Later paragraphs** are for humans, and are reserved for rendering by the capability
  catalog (Step 3, `capability_catalog()`) — boundaries, costs, examples go here.

## 2. The three-paragraph structure

```python
@kg.tool
def compute_signal(symbol: str, risk_mode: str | None = None) -> str:
    """Compute a composite technical signal for a stock.      ← ¶1: what + when to use
    Use whenever giving short-term trading advice.

    ¶2 (optional): boundaries and costs — overlap with other tools, the division
    of labor between them, when NOT to use this one, whether external
    dependencies are slow or flaky.

    ¶3 (optional): examples for ambiguous trigger phrases.     ← record_position is the model
    """
```

## 3. Requirements per paragraph

| Paragraph | Content | Visible to the model |
|---|---|---|
| ¶1 | What it does (one sentence) + when to use it (one sentence). Trigger words must be concrete ("stop loss", not "risk settings") | ✅ (the only one) |
| ¶2 | Boundaries: division of labor with similar tools (coarse vs. fine, fast vs. slow); scenarios where it should NOT be used | ❌ (reserved for catalog) |
| ¶3 | Trigger-phrase examples, especially colloquial phrasings | ❌ (reserved for catalog) |

Anti-patterns:

- ¶1 says only "Get the user's current position" while the trigger conditions live in ¶2
  — the model never sees them
- Plenty of examples, all after ¶1 — same problem

## 4. Audit results, 2026-09-22 (11 tools)

| Tool | Finding | Action |
|---|---|---|
| `record_position` | Complete structure (triggers + examples), **but triggers and examples all start in ¶2, so the model effectively only sees the first sentence** | Boundary notes added to ¶2 in this pass; whether to compress triggers into ¶1 deferred to a Step 3/4 decision (changing ¶1 = changing the model-visible surface) |
| `compute_signal` | Excellent: what, when, principle, output all present | Leave as is |
| `calculate_position_size` | Excellent: formula + parameter notes | Leave as is |
| `set_stop_loss` / `set_take_profit` / `remove_position` | Triggers and examples present | Leave as is |
| `get_my_position` | Has when-to-use | Leave as is |
| `lookup_stock` | ⚠️ Didn't say what it returns vs. doesn't return | ✅ ¶2 added (division of labor vs. fundamentals/technicals) |
| `get_fundamentals` | ⚠️ Didn't say the external dependency is slow, or that A-share/HK coverage is spotty | ✅ ¶2 added |
| `get_technical_summary` | ⚠️ One sentence only; boundary with `compute_signal` unclear (biggest gap) | ✅ ¶2 added (raw indicators vs. composite verdict) |
| `list_my_positions` | ⚠️ Division of labor with `get_my_position` unstated | ✅ ¶2 added |

## 5. Relationship to metadata

The description convention governs "how the model understands a tool"; the `domain` /
`cost` / `side_effect` metadata (Step 1, `src/kitegen/tool.py`) governs "how the framework
organizes tools". The two complement each other:

- Metadata never enters the LLM schema (keeps the model-visible surface stable)
- When the catalog renders, metadata labels and the ¶2 boundary notes are presented
  together to the plan node
