"""Tests for kitegen.eval -- pure grading helpers for pattern runs."""

import pytest

import kitegen as kg

FINDINGS = [
    {
        "query": "q1",
        "summary": "facts",
        "sources": [
            {"id": "S1", "title": "Doc One", "url": "https://example.com/one"},
            {"id": "S2", "title": "Doc Two", "url": "https://example.com/two"},
        ],
    }
]


def test_citation_accuracy_all_valid():
    """Citations that all resolve score 1.0."""
    report = "Claims [S1] and more [S2].\n\nSources:\n[S1] Doc One\n[S2] Doc Two"
    assert kg.eval.citation_accuracy(report, FINDINGS) == 1.0


def test_citation_accuracy_partial():
    """Unresolvable citations drag the score down proportionally."""
    report = "Good [S1], bad [S9]."
    assert kg.eval.citation_accuracy(report, FINDINGS) == 0.5


def test_citation_accuracy_no_citations():
    """A report without citations has nothing to check."""
    assert kg.eval.citation_accuracy("plain prose", FINDINGS) == 1.0


def test_has_fabricated_sources_clean_report():
    """Ids and URLs straight from the findings are not fabricated."""
    report = "Fact [S1].\n\nSources:\n[S1] Doc One -- https://example.com/one"
    assert kg.eval.has_fabricated_sources(report, FINDINGS) is False


def test_has_fabricated_sources_unknown_id():
    """An [Sn] id no finding produced is a fabrication signal."""
    assert kg.eval.has_fabricated_sources("invented [S7]", FINDINGS) is True


def test_has_fabricated_sources_unknown_url():
    """A URL no tracked source carried is a fabrication signal."""
    report = "see https://evil.example.org/fake"
    assert kg.eval.has_fabricated_sources(report, FINDINGS) is True


def test_step_coverage_full():
    """Every planned step accounted for scores 1.0."""
    state = {
        "plan": ["a", "b"],
        "step_results": [{"step": "a", "result": "x"}, {"step": "b", "result": "y"}],
    }
    assert kg.eval.step_coverage(state) == 1.0


def test_step_coverage_partial_and_empty():
    """Missing results score proportionally; an empty plan scores 1.0."""
    state = {"plan": ["a", "b"], "step_results": [{"step": "a", "result": "x"}]}
    assert kg.eval.step_coverage(state) == 0.5
    assert kg.eval.step_coverage({"plan": [], "step_results": []}) == 1.0


def test_reflection_progress():
    """Progress needs at least one iteration and a recorded score."""
    assert kg.eval.reflection_progress({"iterations": 2, "score": 9}) is True
    assert kg.eval.reflection_progress({"iterations": 0, "score": 9}) is False
    assert kg.eval.reflection_progress({"iterations": 2}) is False


def test_assert_run_clean_passes_on_clean_run():
    """No failure signals, no exception."""
    kg.eval.assert_run_clean({"output": "ok"}, events=[kg.NodeStart(node="n")])


def test_assert_run_clean_flags_budget():
    """The budget_exceeded state flag is a failure signal."""
    with pytest.raises(kg.eval.EvalError, match="budget"):
        kg.eval.assert_run_clean({"budget_exceeded": True})


def test_assert_run_clean_flags_rejection():
    """The _hitl_rejected marker is a failure signal."""
    with pytest.raises(kg.eval.EvalError, match="rejected"):
        kg.eval.assert_run_clean({"_hitl_rejected": True})


def test_assert_run_clean_flags_event_failures():
    """NodeError and BudgetExceeded events are failure signals."""
    events = [
        kg.NodeError(node="planner", error="boom"),
        kg.BudgetExceeded(node="search", used=10, limit=5),
    ]
    with pytest.raises(kg.eval.EvalError, match="planner"):
        kg.eval.assert_run_clean({}, events=events)


def test_eval_error_derives_from_kitegen_error():
    """EvalError fits the library error hierarchy."""
    assert issubclass(kg.eval.EvalError, kg.KitegenError)
