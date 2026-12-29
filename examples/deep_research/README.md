# Deep Research Example

The flagship [kitegen](../../README.md) example: iterative deep research with
parallel searches, gap analysis, and a cited final report — built from one
`deep_research()` call.

```
planner → [searcher × breadth] (parallel) → synthesizer
       → gap_analyzer ─┬─ gaps & depth < max_depth → planner (next round)
                       └─ done → report_writer
```

## Setup

```bash
pip install -e ".[examples]"
cp .env.example .env   # or reuse your existing .env
# .env needs an OpenAI-compatible provider:
#   LLM_API_KEY=...
#   LLM_API_BASE=https://api.deepseek.com/v1   # any OpenAI-compatible endpoint
#   LLM_MODEL=deepseek-v4-flash
# optional, better search results:
#   TAVILY_API_KEY=tvly-...
```

## Run

```bash
python -m examples.deep_research.main "solid-state battery technology and major companies"
python -m examples.deep_research.main --breadth 4 --max-depth 3 --budget 100000 "..."
python -m examples.deep_research.main --search wikipedia "..."
python -m examples.deep_research.main --hitl plan "..."   # approve/edit/reject each round's queries
```

With `--hitl plan`, every research round pauses before searching and shows
its queries; answer `[a]pprove` to run them as-is, `[e]dit` to type a
replacement list, or `[r]eject` to end the run early.

You will see the live event stream (node/branch paths like `search_all[1]`),
a per-node streamed-token count, budget accounting, tracked sources
(`[S1]`, `[S2]`, …), and the final cited report.

## What it demonstrates

| Capability | Where |
|---|---|
| `deep_research` pattern | `kitegen.patterns.deep_research` |
| Parallel fan-out / fan-in | branches run concurrently, results join in order |
| Unified event bus | every node/branch/token event in one stream, path-qualified |
| Token budget | `kg.Budget` caps the run mid-flight, gracefully |
| Swappable search backend | `search.py`: Wikipedia (no key) or Tavily |
| HITL query approval | `--hitl plan`: interrupt/resume between planning and searching |

Search results feed the report's citations, so result quality matters:
Wikipedia works out of the box but is weak on news/company topics;
`TAVILY_API_KEY` gives much better coverage.
