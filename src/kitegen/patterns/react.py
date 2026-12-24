"""kitegen.patterns.react -- ReAct agent factory.

Usage:
    from kitegen.patterns import react

    agent = react(llm=OpenAIAdapter(), tools=[search], goal="Answer questions")
    result = await agent.run({"input": "what is the weather in Paris?"})
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kitegen.agent import Agent
from kitegen.llm import LLMAdapter, Message
from kitegen.tool import Tool


def react(
    *,
    llm: LLMAdapter,
    tools: list[Tool] | None = None,
    role: str = "assistant",
    goal: str = "Answer the user's request accurately, using tools when needed",
    personality: str | None = None,
    system_prompt: str | None = None,
    max_iterations: int = 10,
    stop_policy: Callable[[list[Message]], str | None] | None = None,
    output_schema: type | None = None,
    memory: Any | None = None,
    input_key: str = "input",
    output_key: str = "output",
) -> Agent:
    """Build a ReAct agent: model-driven tool loop, no forced-stop prompts.

    The model decides when it has enough information; ``max_iterations`` is
    a safety cap that triggers one final no-tools answer. ``stop_policy``
    optionally force-stops the loop after a tool round: it receives the
    current message list and returns a final-answer string, or None to
    continue.

    Returns:
        A ``kitegen.Agent`` -- runnable standalone or as a graph node.
    """
    return Agent(
        role=role,
        goal=goal,
        personality=personality,
        tools=tools,
        llm=llm,
        max_iterations=max_iterations,
        stop_policy=stop_policy,
        system_prompt=system_prompt,
        input_key=input_key,
        output_key=output_key,
        output_schema=output_schema,
        memory=memory,
    )
