r"""kitegen.capability -- capability catalog rendering for plan nodes.

The catalog is a *prompt artifact*, not a runtime: a compact text block
injected into a planning node's prompt so the planner can see what
capabilities exist, what they cost, and which ones write state -- before
deciding which tools an execution node should receive.

Tool metadata (`domain` / `cost` / `side_effect`) is annotated at
decoration time (see ``kitegen.tool``); this module only renders it.

Usage:
    catalog = capability_catalog(agent_tools)
    plan_prompt = f"Available capabilities:\n{catalog}\n\nPlan the analysis."
"""

from __future__ import annotations

from kitegen.tool import Tool

__all__ = ["capability_catalog"]


def capability_catalog(tools: list[Tool], *, domain: str | None = None) -> str:
    """Render tools as a compact, domain-grouped catalog for LLM prompts.

    Output shape (domains and entries sorted for deterministic prompts):

        [analysis]
        - compute_signal (expensive, read): Compute a composite technical signal.
        [portfolio]
        - record_position (cheap, WRITE): Record or update the user's stock position.

    Args:
        tools: Tools to render. Only their metadata and first-line
            descriptions are used.
        domain: If given, only render tools in this domain.

    Returns:
        The catalog text, or "" when no tools match.
    """
    selected = [t for t in tools if domain is None or t.domain == domain]
    if not selected:
        return ""

    by_domain: dict[str, list[Tool]] = {}
    for t in selected:
        by_domain.setdefault(t.domain, []).append(t)

    lines: list[str] = []
    for dom in sorted(by_domain):
        lines.append(f"[{dom}]")
        for t in sorted(by_domain[dom], key=lambda t: t.name):
            access = "WRITE" if t.side_effect else "read"
            first_line = t.description.splitlines()[0] if t.description else t.name
            lines.append(f"- {t.name} ({t.cost}, {access}): {first_line}")
    return "\n".join(lines)
