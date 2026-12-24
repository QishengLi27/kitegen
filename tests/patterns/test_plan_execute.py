"""Tests for kitegen.patterns.plan_execute -- plan/execute/replan loop."""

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


async def test_plan_execute_happy_path():
    """Plan two steps, execute both, finish with the final answer."""
    llm = FakeLLM(
        [
            '{"steps": ["gather data", "compare markets"]}',
            "data gathered",
            "comparison done",
            '{"replan": false, "final_answer": "US leads, EU second, APAC third"}',
        ]
    )
    flow = plan_execute(llm=llm)

    result = await flow.run({"input": "compare Q3 revenue across markets"})

    assert result["output"] == "US leads, EU second, APAC third"
    assert [r["step"] for r in result["step_results"]] == ["gather data", "compare markets"]
    assert result["replans"] == 0


async def test_plan_execute_replans_when_answer_incomplete():
    """A replan decision routes back to the executor with fresh steps."""
    llm = FakeLLM(
        [
            '{"steps": ["step A"]}',
            "result A",
            '{"replan": true, "reason": "missing B", "plan": ["step B"]}',
            "result B",
            '{"replan": false, "final_answer": "complete answer"}',
        ]
    )
    flow = plan_execute(llm=llm)

    result = await flow.run({"input": "do A and B"})

    assert result["replans"] == 1
    assert result["output"] == "complete answer"
    assert result["step_results"] == [{"step": "step B", "result": "result B"}]


async def test_plan_execute_respects_max_replans():
    """The loop finishes at the cap, synthesizing an answer from results."""
    llm = FakeLLM(
        [
            '{"steps": ["step A"]}',
            "result A",
            '{"replan": true, "plan": ["step B"]}',
            "result B",
            '{"replan": true, "plan": ["step C"]}',
        ]
    )
    flow = plan_execute(llm=llm, max_replans=1)

    result = await flow.run({"input": "keep going"})

    assert result["replans"] == 1
    assert "step B: result B" in result["output"]


async def test_plan_execute_executor_override():
    """A custom executor node replaces the default step runner."""
    llm = FakeLLM(
        [
            '{"steps": ["step A", "step B"]}',
            '{"replan": false, "final_answer": "done"}',
        ]
    )

    async def custom_executor(state):
        results = [{"step": s, "result": "custom"} for s in state["plan"]]
        return {**state, "step_results": results}

    flow = plan_execute(llm=llm, executor=custom_executor)

    result = await flow.run({"input": "go"})

    assert result["output"] == "done"
    assert [r["result"] for r in result["step_results"]] == ["custom", "custom"]


async def test_plan_execute_unparseable_plan_fails_loudly():
    """A non-JSON planner response raises ValueError."""
    llm = FakeLLM(["first do this, then that"])
    flow = plan_execute(llm=llm)

    with pytest.raises(ValueError, match="steps"):
        await flow.run({"input": "go"})
