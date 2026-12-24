"""Tests for plan_execute HITL tiers -- plan and per-step human approval."""

import pytest

import kitegen as kg
from kitegen.patterns import plan_execute


class FakeLLM(kg.LLMAdapter):
    """Fake LLM that returns scripted responses in order."""

    def __init__(self, responses: list[str]):
        self.responses = responses

    async def chat(self, messages, tools=None, **kwargs):
        content = self.responses.pop(0) if self.responses else "fallback"
        return kg.LLMResponse(content=content, usage=kg.Usage())


def _flow(llm: FakeLLM, hitl: str) -> kg.Runnable:
    return plan_execute(llm=llm, hitl=hitl, checkpointer=kg.MemorySaver())  # type: ignore[arg-type]


async def test_hitl_requires_checkpointer():
    """hitl without a checkpointer cannot resume -- fail at build time."""
    with pytest.raises(kg.ConfigError, match="checkpointer"):
        plan_execute(llm=FakeLLM([]), hitl="plan")


async def test_hitl_steps_rejects_custom_executor():
    """Per-step approval needs the built-in loop, not a custom executor."""

    async def custom(state):
        return state

    with pytest.raises(kg.ConfigError, match="custom executor"):
        plan_execute(
            llm=FakeLLM([]),
            hitl="steps",
            executor=custom,
            checkpointer=kg.MemorySaver(),
        )


async def test_hitl_plan_interrupt_payload():
    """The interrupt payload carries the kind and the planned steps."""
    llm = FakeLLM(['{"steps": ["s1", "s2"]}'])
    flow = _flow(llm, "plan")

    payload = None
    async for event in flow.invoke_stream({"input": "go"}, thread_id="t1"):
        if isinstance(event, kg.Interrupt):
            payload = event.payload

    assert payload == {"kind": "plan", "steps": ["s1", "s2"]}


async def test_hitl_plan_approve_runs_plan():
    """Approving the plan executes it as planned."""
    llm = FakeLLM(
        [
            '{"steps": ["s1", "s2"]}',
            "r1",
            "r2",
            '{"replan": false, "final_answer": "answer"}',
        ]
    )
    flow = _flow(llm, "plan")

    interrupted = await flow.invoke({"input": "go"}, thread_id="t2")
    assert interrupted["_interrupted_at"] == "approve_plan"

    result = await flow.resume({"approved": True}, thread_id="t2")
    assert result["output"] == "answer"
    assert [r["step"] for r in result["step_results"]] == ["s1", "s2"]


async def test_hitl_plan_edited_steps_are_executed():
    """An approved resume may replace the step list."""
    llm = FakeLLM(
        [
            '{"steps": ["s1", "s2"]}',
            "edited result",
            '{"replan": false, "final_answer": "answer"}',
        ]
    )
    flow = _flow(llm, "plan")

    await flow.invoke({"input": "go"}, thread_id="t3")
    result = await flow.resume({"approved": True, "steps": ["edited s1"]}, thread_id="t3")

    assert [r["step"] for r in result["step_results"]] == ["edited s1"]


async def test_hitl_plan_reject_ends_run():
    """Rejecting the plan ends the run before any step executes."""
    llm = FakeLLM(['{"steps": ["s1"]}'])
    flow = _flow(llm, "plan")

    await flow.invoke({"input": "go"}, thread_id="t4")
    result = await flow.resume({"approved": False}, thread_id="t4")

    assert result["_hitl_rejected"] is True
    assert result["hitl_rejection"]["kind"] == "plan"
    assert result["step_results"] == []
    assert llm.responses == []  # executor and replanner never ran


async def test_hitl_steps_approves_each_step():
    """steps mode interrupts before the plan and before every step."""
    llm = FakeLLM(
        [
            '{"steps": ["s1", "s2"]}',
            "r1",
            "r2",
            '{"replan": false, "final_answer": "answer"}',
        ]
    )
    flow = _flow(llm, "steps")

    state = await flow.invoke({"input": "go"}, thread_id="t5")
    assert state["_interrupted_at"] == "approve_plan"

    state = await flow.resume({"approved": True}, thread_id="t5")
    assert state["_interrupted_at"] == "approve_step"

    state = await flow.resume({"approved": True}, thread_id="t5")
    assert state["_interrupted_at"] == "approve_step"
    assert state["_step_index"] == 1

    result = await flow.resume({"approved": True}, thread_id="t5")
    assert result["output"] == "answer"
    assert [r["result"] for r in result["step_results"]] == ["r1", "r2"]


async def test_hitl_steps_edit_and_skip():
    """A step approval may edit the step text or skip it."""
    llm = FakeLLM(
        [
            '{"steps": ["s1", "s2"]}',
            "r1",
            '{"replan": false, "final_answer": "answer"}',
        ]
    )
    flow = _flow(llm, "steps")

    await flow.invoke({"input": "go"}, thread_id="t6")
    await flow.resume({"approved": True}, thread_id="t6")
    await flow.resume({"approved": True, "step": "edited s1"}, thread_id="t6")
    result = await flow.resume({"approved": True, "skip": True}, thread_id="t6")

    assert result["step_results"][0] == {"step": "edited s1", "result": "r1"}
    assert result["step_results"][1]["result"] == "(skipped by reviewer)"


async def test_hitl_steps_reject_midway_keeps_partial_results():
    """Rejecting step 2 of 2 ends the run with step 1's result kept."""
    llm = FakeLLM(['{"steps": ["s1", "s2"]}', "r1"])
    flow = _flow(llm, "steps")

    await flow.invoke({"input": "go"}, thread_id="t7")
    await flow.resume({"approved": True}, thread_id="t7")
    await flow.resume({"approved": True}, thread_id="t7")
    result = await flow.resume({"approved": False}, thread_id="t7")

    assert result["_hitl_rejected"] is True
    assert result["hitl_rejection"]["kind"] == "step"
    assert result["step_results"] == [{"step": "s1", "result": "r1"}]
    assert "s1: r1" in result["output"]


async def test_hitl_plan_replan_triggers_new_approval():
    """A replan loops back to plan approval, not straight to execution."""
    llm = FakeLLM(
        [
            '{"steps": ["s1"]}',
            "r1",
            '{"replan": true, "reason": "more", "plan": ["s2"]}',
            "r2",
            '{"replan": false, "final_answer": "answer"}',
        ]
    )
    flow = _flow(llm, "plan")

    await flow.invoke({"input": "go"}, thread_id="t8")
    state = await flow.resume({"approved": True}, thread_id="t8")
    assert state["_interrupted_at"] == "approve_plan"  # re-approval of the replan

    result = await flow.resume({"approved": True}, thread_id="t8")
    assert result["output"] == "answer"
    assert result["replans"] == 1
