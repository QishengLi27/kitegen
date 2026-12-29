"""Tests for the deep_research example's HITL approval prompt (no stdin)."""

from examples.deep_research.main import prompt_decision

PAYLOAD = {"kind": "queries", "depth": 1, "queries": ["q1", "q2"]}


def scripted(inputs: list[str]):
    """Return an input_fn replaying the given answers in order."""
    answers = iter(inputs)
    return lambda _prompt: next(answers)


def test_approve_returns_approved():
    decision = prompt_decision(PAYLOAD, scripted(["a"]))
    assert decision == {"approved": True}


def test_reject_returns_not_approved():
    decision = prompt_decision(PAYLOAD, scripted(["r"]))
    assert decision == {"approved": False}


def test_edit_returns_replacement_queries():
    decision = prompt_decision(PAYLOAD, scripted(["e", "new one; new two"]))
    assert decision == {"approved": True, "queries": ["new one", "new two"]}


def test_invalid_then_valid_retries():
    decision = prompt_decision(PAYLOAD, scripted(["x", "", "approve"]))
    assert decision == {"approved": True}


def test_edit_without_list_key_falls_through():
    payload = {"kind": "step", "index": 0, "step": "do it"}
    decision = prompt_decision(payload, scripted(["e", "a"]))
    assert decision == {"approved": True}


def test_empty_edit_retries():
    decision = prompt_decision(PAYLOAD, scripted(["e", " ; ", "r"]))
    assert decision == {"approved": False}
