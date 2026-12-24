"""kitegen.eval -- pure grading helpers for pattern runs.

No I/O, no LLM calls: every function grades an already-finished run from
its final state (and optionally its event stream). Use them in tests or
in CI to keep pattern quality honest.

Usage:
    import kitegen as kg

    state = await dr.run({"input": "solid-state battery landscape"})
    kg.eval.assert_run_clean(state)
    assert kg.eval.citation_accuracy(state["report"], state["findings"]) == 1.0
    assert not kg.eval.has_fabricated_sources(state["report"], state["findings"])
"""

from __future__ import annotations

import re
from typing import Any

from kitegen.core import BudgetExceeded, KitegenError, NodeError

CITATION_RE = re.compile(r"\[S(\d+)\]")
URL_RE = re.compile(r"https?://[^\s)\]]+")


class EvalError(KitegenError):
    """A graded run failed an eval assertion."""


def citation_accuracy(report: str, findings: list[dict[str, Any]]) -> float:
    """Return the fraction of [Sn] citations that resolve to a known source.

    Every citation id mentioned in the report (inline or in the Sources
    section) must exist among the findings' tracked sources. A report
    with no citations at all scores 1.0 -- there is nothing to check.

    Args:
        report: The report text produced by a deep_research run.
        findings: The run's ``findings`` state (sources carry S-ids).

    Returns:
        A score in [0, 1]; 1.0 means every citation resolves.
    """
    valid = _source_ids(findings)
    cited = [f"S{n}" for n in CITATION_RE.findall(report)]
    if not cited:
        return 1.0
    return sum(1 for c in cited if c in valid) / len(cited)


def has_fabricated_sources(report: str, findings: list[dict[str, Any]]) -> bool:
    """Return True when the report cites ids or URLs absent from findings.

    Fabrication signals: an [Sn] id no finding produced, or a URL in the
    report that no tracked source carried.
    """
    valid_ids = _source_ids(findings)
    if any(f"S{n}" not in valid_ids for n in CITATION_RE.findall(report)):
        return True
    valid_urls = {s.get("url", "") for f in findings for s in f.get("sources", [])}
    return any(url.rstrip(".,") not in valid_urls for url in URL_RE.findall(report))


def step_coverage(state: dict[str, Any]) -> float:
    """Return the fraction of planned steps with a recorded result.

    Grades a plan_execute final state: each entry of ``plan`` should
    appear (executed or reviewer-skipped) in ``step_results``. An empty
    plan scores 1.0.

    Args:
        state: Final state of a plan_execute run.

    Returns:
        A score in [0, 1]; 1.0 means every planned step was accounted for.
    """
    plan = state.get("plan", [])
    if not plan:
        return 1.0
    done = {r.get("step") for r in state.get("step_results", [])}
    return sum(1 for step in plan if step in done) / len(plan)


def reflection_progress(state: dict[str, Any]) -> bool:
    """Return True when a reflection run produced a scored final draft.

    Checks the reflection state contract: at least one generate/critique
    iteration ran (``iterations >= 1``) and the critic recorded a
    ``score``. Score history is not kept in state, so improvement over
    iterations cannot be graded from the final state alone.
    """
    return state.get("iterations", 0) >= 1 and state.get("score") is not None


def assert_run_clean(state: dict[str, Any], events: list[Any] | None = None) -> None:
    """Raise EvalError when a run shows failure signals.

    Failure signals: the ``budget_exceeded`` state flag, the
    ``_hitl_rejected`` marker, and ``NodeError`` / ``BudgetExceeded``
    events in the stream (when ``events`` is given).

    Args:
        state: Final state of any run.
        events: Optional collected event stream of the same run.

    Raises:
        EvalError: Listing every failure signal found.
    """
    problems: list[str] = []
    if state.get("budget_exceeded"):
        problems.append("token budget exceeded")
    if state.get("_hitl_rejected"):
        problems.append("rejected by human review")
    for event in events or []:
        if isinstance(event, NodeError):
            problems.append(f"node {event.node!r} failed: {event.error}")
        elif isinstance(event, BudgetExceeded):
            problems.append(f"token budget exceeded at {event.node!r} ({event.used}/{event.limit})")
    if problems:
        raise EvalError("; ".join(dict.fromkeys(problems)))


def _source_ids(findings: list[dict[str, Any]]) -> set[str]:
    """Collect all tracked source ids across findings."""
    return {s.get("id", "") for f in findings for s in f.get("sources", [])}
