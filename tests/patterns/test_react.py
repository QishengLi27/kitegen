"""Tests for kitegen.patterns.react -- ReAct factory and stop_policy."""

import kitegen as kg
from kitegen.patterns import react


class FakeLLM(kg.LLMAdapter):
    """Fake LLM that returns predefined responses."""

    def __init__(self, responses: list[kg.LLMResponse]):
        self.responses = responses
        self.calls = 0

    async def chat(self, messages, tools=None, **kwargs):
        self.calls += 1
        if not self.responses:
            return kg.LLMResponse(content="no more responses")
        return self.responses.pop(0)


def make_response(content=None, tool_calls=None):
    return kg.LLMResponse(content=content, tool_calls=tool_calls or [], usage=kg.Usage())


async def test_react_factory_builds_working_agent():
    """react() returns an Agent that runs a tool loop end to end."""
    llm = FakeLLM(
        [
            make_response(
                tool_calls=[kg.ToolCall(id="c1", name="add", arguments={"a": 1, "b": 2})]
            ),
            make_response(content="The sum is 3."),
        ]
    )

    @kg.tool
    def add(a: int, b: int) -> int:
        """Add two numbers."""
        return a + b

    agent = react(llm=llm, tools=[add], goal="compute sums")

    assert isinstance(agent, kg.Agent)
    result = await agent.run({"input": "what is 1+2?"})
    assert result["output"] == "The sum is 3."


async def test_react_stop_policy_force_stops_after_tool_round():
    """stop_policy returning a string ends the loop with that answer."""
    llm = FakeLLM(
        [
            make_response(tool_calls=[kg.ToolCall(id="c1", name="tick", arguments={})]),
            make_response(tool_calls=[kg.ToolCall(id="c2", name="tick", arguments={})]),
            make_response(content="never reached"),
        ]
    )

    @kg.tool
    def tick() -> str:
        return "tock"

    def stop_after_first_tool(messages) -> str | None:
        tool_msgs = [m for m in messages if m.role == "tool"]
        if tool_msgs:
            return "stopped by policy"
        return None

    agent = react(llm=llm, tools=[tick], goal="tick", stop_policy=stop_after_first_tool)

    result = await agent.run({"input": "go"})

    assert result["output"] == "stopped by policy"
    assert llm.calls == 1  # second LLM call never happened


async def test_react_without_stop_policy_lets_model_decide():
    """Default (no stop_policy): the model may chain multiple tool rounds."""
    llm = FakeLLM(
        [
            make_response(tool_calls=[kg.ToolCall(id="c1", name="tick", arguments={})]),
            make_response(tool_calls=[kg.ToolCall(id="c2", name="tick", arguments={})]),
            make_response(content="done after two rounds"),
        ]
    )

    @kg.tool
    def tick() -> str:
        return "tock"

    agent = react(llm=llm, tools=[tick], goal="tick")

    result = await agent.run({"input": "go"})

    assert result["output"] == "done after two rounds"
    assert llm.calls == 3
