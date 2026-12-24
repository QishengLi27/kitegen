"""kitegen.patterns.deep_research -- iterative deep research with citations.

Usage:
    from kitegen.patterns import deep_research

    dr = deep_research(llm=OpenAIAdapter(), search_tool=tavily_search)
    result = await dr.run(
        {"input": "solid-state battery supply chain landscape"},
        budget=kg.Budget(tokens=200_000),
    )
    result["report"]     # structured report with [S1]-style citations
    result["findings"]   # per-query findings with tracked sources
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from kitegen.agent import Agent
from kitegen.checkpoint import Checkpointer
from kitegen.core import ConfigError, Context, Runnable
from kitegen.graph import Graph, NodeFn, RouterFn
from kitegen.llm import LLMAdapter
from kitegen.patterns._hitl import is_rejected, make_approval_node, require_checkpointer
from kitegen.tool import Tool

DEFAULT_PLANNER_PROMPT = (
    "You are a research planner. Produce up to {breadth} focused search "
    "queries that together answer the user's research question. When gaps "
    "from a previous round are provided, target those gaps specifically. "
    "Respond with JSON only, no prose: "
    '{"queries": ["query 1", "query 2", ...]}'
)

DEFAULT_SUMMARIZER_PROMPT = (
    "You are a research assistant. Given a search query and its raw search "
    "results, extract the key facts relevant to the query. Be concise and "
    "factual; do not invent information that is not in the results."
)

DEFAULT_SYNTHESIZER_PROMPT = (
    "You are a research synthesizer. Combine the findings below into a "
    "coherent synthesis that answers the research question. Note where "
    "findings agree, conflict, or leave open questions."
)

DEFAULT_GAP_PROMPT = (
    "You are a research critic. Given the research question and the current "
    "synthesis, identify what is still missing or uncertain. Respond with "
    "JSON only, no prose: "
    '{"gaps": ["gap 1", ...]}. Use an empty list when coverage is complete.'
)

DEFAULT_REPORT_PROMPT = (
    "You are a report writer. Write a clear, well-structured report that "
    "answers the research question from the synthesis provided. Cite "
    "sources inline as [S1], [S2] wherever a claim comes from a source, "
    "and end with a Sources section listing each id with title and URL."
)

DEFAULT_REPORT_PROMPT_NO_CITATIONS = (
    "You are a report writer. Write a clear, well-structured report that "
    "answers the research question from the synthesis provided."
)


@dataclass
class _ResearchAgents:
    """The internal agents of a deep_research flow."""

    planner: Agent
    summarizer: Agent
    synthesizer: Agent
    gap_analyzer: Agent
    report_writer: Agent


def _build_agents(
    *,
    llm: LLMAdapter,
    breadth: int,
    cite_sources: bool,
    planner_prompt: str | None,
    summarizer_prompt: str | None,
    synthesizer_prompt: str | None,
    gap_prompt: str | None,
    report_prompt: str | None,
    report_schema: type | None,
) -> _ResearchAgents:
    return _ResearchAgents(
        planner=Agent(
            role="research-planner",
            goal="Plan targeted search queries",
            system_prompt=(planner_prompt or DEFAULT_PLANNER_PROMPT).replace(
                "{breadth}", str(breadth)
            ),
            llm=llm,
            input_key="_planner_input",
            output_key="_plan_raw",
        ),
        summarizer=Agent(
            role="search-summarizer",
            goal="Summarize search results for one query",
            system_prompt=summarizer_prompt or DEFAULT_SUMMARIZER_PROMPT,
            llm=llm,
            input_key="_search_input",
            output_key="summary",
        ),
        synthesizer=Agent(
            role="synthesizer",
            goal="Combine findings into a synthesis",
            system_prompt=synthesizer_prompt or DEFAULT_SYNTHESIZER_PROMPT,
            llm=llm,
            input_key="_synth_input",
            output_key="synthesis",
        ),
        gap_analyzer=Agent(
            role="gap-analyzer",
            goal="Find what the research still misses",
            system_prompt=gap_prompt or DEFAULT_GAP_PROMPT,
            llm=llm,
            input_key="_gaps_input",
            output_key="_gaps_raw",
        ),
        report_writer=Agent(
            role="report-writer",
            goal="Write the final cited report",
            system_prompt=report_prompt or _report_prompt(cite_sources, report_schema),
            llm=llm,
            input_key="_report_input",
            output_key="report",
            output_schema=report_schema,
        ),
    )


def deep_research(
    *,
    llm: LLMAdapter,
    search_tool: Tool,
    max_depth: int = 3,
    breadth: int = 4,
    cite_sources: bool = True,
    planner_prompt: str | None = None,
    searcher: Any | None = None,
    summarizer_prompt: str | None = None,
    synthesizer_prompt: str | None = None,
    gap_prompt: str | None = None,
    report_prompt: str | None = None,
    report_schema: type | None = None,
    hitl: Literal["off", "plan"] = "off",
    checkpointer: Checkpointer | None = None,
    input_key: str = "input",
) -> Runnable:
    """Build an iterative deep-research flow as a compiled Graph.

    State contract: ``input`` -> ``queries[]``, ``findings[]`` (each
    ``{query, summary, sources[{id, title, url}]}``), ``synthesis``,
    ``gaps[]``, ``depth``, ``report``.

    With ``hitl="plan"``, a human approves each round's queries before the
    search fan-out. The flow pauses on an ``Interrupt`` event with payload
    ``{"kind": "queries", "depth": d, "queries": [...]}``; resume with
    ``await dr.resume({"approved": True}, thread_id=...)`` -- the resume
    dict may carry an edited ``queries`` list. ``{"approved": False}``
    ends the run: state gets ``_hitl_rejected`` and the report is written
    from whatever findings already exist.

    Args:
        llm: Adapter shared by all internal agents.
        search_tool: User-supplied tool accepting a ``query`` argument.
        max_depth: Cap on research rounds (plan -> search -> analyze).
        breadth: Cap on parallel search branches per round.
        cite_sources: Track sources and cite them as [S1] in the report.
        planner_prompt: Override for the planner's system prompt.
        searcher: Node-level override for a search branch
            (``async fn(state, context) -> finding``).
        summarizer_prompt: Override for the per-query summarizer prompt.
        synthesizer_prompt: Override for the synthesizer's system prompt.
        gap_prompt: Override for the gap analyzer's system prompt.
        report_prompt: Override for the report writer's system prompt.
        report_schema: Optional structured-output type for the report.
        hitl: ``"off"`` (default) or ``"plan"`` (approve/edit the queries
            of every research round before searching).
        checkpointer: Required when ``hitl`` is on -- resume reads the
            checkpointed state.
        input_key: State key to read the research question from.

    Returns:
        A compiled Graph -- runnable standalone or as a nested node.

    Usage:
        dr = deep_research(llm=llm, search_tool=search, hitl="plan",
                           checkpointer=MemorySaver())
        state = await dr.invoke({"input": "..."}, thread_id="t1")
        # state["_interrupted_at"] == "approve_queries"
        state = await dr.resume({"approved": True}, thread_id="t1")
    """
    require_checkpointer(hitl, checkpointer)
    agents = _build_agents(
        llm=llm,
        breadth=breadth,
        cite_sources=cite_sources,
        planner_prompt=planner_prompt,
        summarizer_prompt=summarizer_prompt,
        synthesizer_prompt=synthesizer_prompt,
        gap_prompt=gap_prompt,
        report_prompt=report_prompt,
        report_schema=report_schema,
    )
    return _wire_graph(
        agents,
        search_tool=search_tool,
        searcher=searcher,
        breadth=breadth,
        max_depth=max_depth,
        cite_sources=cite_sources,
        hitl=hitl,
        checkpointer=checkpointer,
        input_key=input_key,
    )


def _make_approve_queries() -> NodeFn:
    """Approval node: human reviews (and may edit) the round's queries."""
    return make_approval_node(
        kind="queries",
        build_payload=lambda state: {
            "depth": state.get("depth", 0),
            "queries": list(state.get("queries", [])),
        },
        apply_decision=_apply_queries_decision,
    )


def _apply_queries_decision(state: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
    queries = decision.get("queries")
    if queries is not None:
        state["queries"] = [str(q) for q in queries]
    return state


def _after_approval(state: dict[str, Any]) -> str:
    """Route query approval: rejected ends the run at the report writer."""
    return "rejected" if is_rejected(state) else "approved"


def _make_planner(agents: _ResearchAgents, *, breadth: int, input_key: str) -> NodeFn:
    """Node: turn the question (plus known gaps) into up to ``breadth`` queries."""

    async def _plan(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
        planner_input = f"Research question: {state.get(input_key, '')}"
        if state.get("gaps"):
            planner_input += "\n\nKnown gaps to address: " + "; ".join(state["gaps"])
        result = await agents.planner.execute({**state, "_planner_input": planner_input}, ctx)
        # Blank plan (e.g. budget-flagged agent) parses to [] and degrades.
        result["queries"] = _parse_string_list(result.get("_plan_raw") or "", "queries")[:breadth]
        result["depth"] = result.get("depth", 0) + 1
        return result

    return _plan


def _make_search_branch(agents: _ResearchAgents, search_tool: Tool) -> NodeFn:
    """Branch node: run one query through the search tool and summarize it."""

    async def _search_branch(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
        query = state["item"]
        raw = await search_tool.invoke({"query": query}, ctx)
        search_input = (
            f"Query: {query}\n\nSearch results:\n{raw}\n\n"
            "Summarize the key facts relevant to the query."
        )
        result = await agents.summarizer.execute({**state, "_search_input": search_input}, ctx)
        return {
            "query": query,
            "summary": result.get("summary", ""),
            "sources": _extract_sources(raw),
        }

    return _search_branch


def _make_synthesizer(agents: _ResearchAgents, *, input_key: str) -> NodeFn:
    """Node: merge the round's findings into ``findings`` and synthesize."""

    async def _synthesize(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
        prior = state.get("findings", [])
        valid = _valid_round_findings(state.get("_round_findings", []))
        state["findings"] = prior + _assign_source_ids(valid, _source_count(prior))
        synth_input = _format_findings(str(state.get(input_key, "")), state["findings"])
        return await agents.synthesizer.execute({**state, "_synth_input": synth_input}, ctx)

    return _synthesize


def _make_gap_analyzer(agents: _ResearchAgents, *, input_key: str) -> NodeFn:
    """Node: list what the current synthesis still misses."""

    async def _analyze_gaps(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
        payload = (
            f"Research question: {state.get(input_key, '')}\n\n"
            f"Current synthesis:\n{state.get('synthesis', '')}"
        )
        result = await agents.gap_analyzer.execute({**state, "_gaps_input": payload}, ctx)
        result["gaps"] = _parse_string_list(result.get("_gaps_raw") or "", "gaps")
        return result

    return _analyze_gaps


def _make_router(*, max_depth: int) -> RouterFn:
    """Router: loop while gaps remain and the depth cap is not reached."""

    def _route(state: dict[str, Any]) -> str:
        has_gaps = bool(state.get("gaps"))
        under_cap = state.get("depth", 0) < max_depth
        return "research" if has_gaps and under_cap else "done"

    return _route


def _make_report_writer(agents: _ResearchAgents, *, cite_sources: bool, input_key: str) -> NodeFn:
    """Node: write the final report from the synthesis (plus sources)."""

    async def _report(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
        payload = (
            f"Research question: {state.get(input_key, '')}\n\n"
            f"Synthesis:\n{state.get('synthesis', '')}"
        )
        if cite_sources:
            payload += "\n\nSources:\n" + _format_sources(state.get("findings", []))
        return await agents.report_writer.execute({**state, "_report_input": payload}, ctx)

    return _report


def _wire_graph(
    agents: _ResearchAgents,
    *,
    search_tool: Tool,
    searcher: Any | None,
    breadth: int,
    max_depth: int,
    cite_sources: bool,
    hitl: str,
    checkpointer: Checkpointer | None,
    input_key: str,
) -> Runnable:
    """Assemble planner -> parallel search -> synthesize -> gaps -> report."""
    g = Graph()
    g.add_node("planner", _make_planner(agents, breadth=breadth, input_key=input_key))
    g.add_parallel(
        "search_all",
        over="queries",
        node=searcher or _make_search_branch(agents, search_tool),
        into="_round_findings",
        on_error="collect_errors",
    )
    g.add_node("synthesizer", _make_synthesizer(agents, input_key=input_key))
    g.add_node("gap_analyzer", _make_gap_analyzer(agents, input_key=input_key))
    g.add_node(
        "report_writer",
        _make_report_writer(agents, cite_sources=cite_sources, input_key=input_key),
    )
    g.set_entry_point("planner")
    if hitl == "plan":
        g.add_node("approve_queries", _make_approve_queries())
        g.add_edge("planner", "approve_queries")
        g.add_conditional_edges(
            "approve_queries",
            _after_approval,
            {"approved": "search_all", "rejected": "report_writer"},
        )
    else:
        g.add_edge("planner", "search_all")
    g.add_edge("search_all", "synthesizer")
    g.add_edge("synthesizer", "gap_analyzer")
    g.add_conditional_edges(
        "gap_analyzer",
        _make_router(max_depth=max_depth),
        {"research": "planner", "done": "report_writer"},
    )
    return g.compile(checkpointer=checkpointer)


def _report_prompt(cite_sources: bool, report_schema: type | None) -> str:
    prompt = DEFAULT_REPORT_PROMPT if cite_sources else DEFAULT_REPORT_PROMPT_NO_CITATIONS
    if report_schema is not None:
        prompt += "\n\nRespond with JSON matching the required schema."
    return prompt


def _parse_string_list(raw: str, key: str) -> list[str]:
    """Parse a JSON ``{key: [...]}`` (or bare list) payload; raise loudly.

    Blank input (a budget-flagged agent produced nothing) yields an empty
    list; malformed non-empty input raises.
    """
    if not raw.strip():
        return []
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.MULTILINE)
    try:
        data = json.loads(cleaned)
        items = data[key] if isinstance(data, dict) else data
        return [str(s) for s in items]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        raise ConfigError(f"Unparseable {key} payload: {raw[:200]!r}") from e


def _extract_sources(raw: Any) -> list[dict[str, str]]:
    """Best-effort source extraction from raw search tool output."""
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return []
    if isinstance(data, dict):
        data = data.get("results", [])
    if not isinstance(data, list):
        return []
    return [
        {"title": str(item.get("title", "")), "url": str(item.get("url", ""))}
        for item in data
        if isinstance(item, dict)
    ]


def _source_count(findings: list[dict[str, Any]]) -> int:
    return sum(len(f.get("sources", [])) for f in findings)


def _valid_round_findings(round_findings: list[Any]) -> list[dict[str, Any]]:
    """Keep only successful branch results (collect_errors entries drop out)."""
    return [f for f in round_findings if isinstance(f, dict) and "summary" in f]


def _assign_source_ids(findings: list[dict[str, Any]], start: int) -> list[dict[str, Any]]:
    """Assign global S1..Sn ids to the sources of a fresh round of findings."""
    n = start
    for finding in findings:
        for source in finding.get("sources", []):
            n += 1
            source["id"] = f"S{n}"
    return findings


def _format_findings(question: str, findings: list[dict[str, Any]]) -> str:
    parts = [f"Research question: {question}", ""]
    for f in findings:
        source_ids = ", ".join(s["id"] for s in f.get("sources", [])) or "none"
        parts.append(f"Query: {f['query']}\nSummary: {f['summary']}\nSources: {source_ids}")
    return "\n\n".join(parts)


def _format_sources(findings: list[dict[str, Any]]) -> str:
    lines = []
    for f in findings:
        for s in f.get("sources", []):
            lines.append(f"[{s['id']}] {s['title']} -- {s['url']}")
    return "\n".join(lines) or "none"
