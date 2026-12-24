"""kitegen.agent -- Role-based LLM agent with tools.

Usage:
    agent = Agent(
        role="researcher",
        goal="Find accurate information about a topic",
        tools=[search, calculator],
        llm=OpenAIAdapter(model="gpt-4o"),
    )
    result = await agent.run({"input": "quantum computing"})

Agents are Executables -- they can be graph nodes, task runners, or standalone.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from kitegen.core import (
    BudgetExceeded,
    BudgetExceededError,
    ConfigError,
    Context,
    Runnable,
    TokenEvent,
    ToolCallEvent,
    ToolResultEvent,
)
from kitegen.llm import LLMAdapter, LLMResponse, Message, OpenAIAdapter, ToolCall, Usage
from kitegen.tool import Tool

_log = logging.getLogger("kitegen.agent")


class Agent(Runnable):
    """A role-based LLM agent with tools.

    Runs a ReAct-style loop: call LLM -> execute tools -> feed results -> repeat.
    Implements ``Runnable``, so it works standalone or as a graph node.
    """

    def __init__(
        self,
        role: str,
        goal: str,
        *,
        personality: str | None = None,
        tools: list[Tool] | None = None,
        llm: LLMAdapter | None = None,
        max_iterations: int = 5,
        stop_policy: Callable[[list[Message]], str | None] | None = None,
        system_prompt: str | None = None,
        input_key: str = "input",
        output_key: str = "output",
        output_schema: type | None = None,
        memory: Any | None = None,
    ):
        """Configure the agent; see class docstring for the full option list."""
        self.role = role
        self.goal = goal
        self.personality = personality
        self.tools = tools or []
        self.llm = llm or OpenAIAdapter()
        self.max_iterations = max_iterations
        # Optional force-stop hook: evaluated with the message list after
        # each tool round; returning a string ends the loop with that string
        # as the final answer. None (default) = standard ReAct -- the model
        # decides when to stop.
        self.stop_policy = stop_policy
        self._system_prompt = system_prompt
        self.input_key = input_key
        self.output_key = output_key
        # Structured output: the final answer is parsed into an instance of
        # this type (Pydantic BaseModel via model_validate_json, or any class
        # constructed from the parsed dict). Parse failures raise ValueError.
        self.output_schema = output_schema
        # Pluggable memory (see kitegen.memory): previous exchanges are
        # injected between the system prompt and the current user message.
        self.memory = memory

    # -- System prompt --------------------------------------------------

    def _render_system_prompt(self) -> str:
        if self._system_prompt:
            return self._system_prompt

        parts = [
            f"You are a {self.role}.",
            f"Your goal: {self.goal}",
        ]
        if self.personality:
            parts.append(f"Your personality: {self.personality}")

        if self.tools:
            parts.append(
                "TOOL USAGE:\n"
                "- Call a tool only when you need information you don't have.\n"
                "- When you have enough information, give your final answer "
                "without calling more tools."
            )
        else:
            parts.append("Provide a clear, direct answer.")

        return "\n\n".join(parts)

    # -- Input extraction -----------------------------------------------

    def _build_user_message(self, state: dict[str, Any]) -> str:
        """Extract the user's input from state."""
        if self.input_key in state:
            return str(state[self.input_key])
        # Fallback: use the whole state as context
        public = {k: v for k, v in state.items() if not k.startswith("_")}
        return str(public) if public else ""

    # -- Execute --------------------------------------------------------

    async def execute(
        self, state: dict[str, Any], context: Context | None = None
    ) -> dict[str, Any]:
        """Run the agent's tool-calling loop. Updates and returns state.

        ``context`` is optional -- standalone runs get a fresh one. When the
        agent runs as a graph node, the graph passes a context carrying the
        shared event bus, so this agent's tool events flow into the graph
        stream naturally.
        """
        if context is None:
            context = Context()
        node_name = context.node_name or self.role

        user_text = self._build_user_message(state)
        messages = self._initial_messages(user_text)
        tool_schemas = [t.to_openai_schema() for t in self.tools] if self.tools else None

        try:
            state = await self._loop(state, messages, tool_schemas, user_text, context, node_name)
            return state
        except BudgetExceededError as e:
            _log.warning(
                "[%s] token budget exceeded (%d/%d) -- returning partial state",
                self.role,
                e.used,
                e.limit,
            )
            context.stream(BudgetExceeded(node=node_name, used=e.used, limit=e.limit))
            state["budget_exceeded"] = True
            return state

    async def _loop(
        self,
        state: dict[str, Any],
        messages: list[Message],
        tool_schemas: list[dict[str, Any]] | None,
        user_text: str,
        context: Context,
        node_name: str,
    ) -> dict[str, Any]:
        """Run the ReAct loop; may raise BudgetExceededError mid-flight."""
        for iteration in range(self.max_iterations):
            _log.info(
                "[%s] iteration %d/%d, %d messages",
                self.role,
                iteration + 1,
                self.max_iterations,
                len(messages),
            )

            response = await self._chat(messages, tool_schemas, context, node_name)

            _log.info(
                "[%s] LLM response: content=%s, tool_calls=%s",
                self.role,
                (response.content or "")[:100],
                [tc.name for tc in (response.tool_calls or [])],
            )

            if response.tool_calls:
                await self._run_tool_calls(response, messages, context, node_name)
                if self.stop_policy is not None:
                    forced = self.stop_policy(messages)
                    if forced is not None:
                        _log.info("[%s] stop_policy forced final answer", self.role)
                        state[self.output_key] = self._finalize_output(forced, user_text)
                        return state
                continue  # Loop: feed results back to LLM

            # Final answer -- no tool calls
            _log.info("[%s] final answer (%d chars)", self.role, len(response.content or ""))
            content = response.content or ""
            state[self.output_key] = self._finalize_output(content, user_text)
            return state

        # Standard ReAct: on hitting the iteration cap, make one final call
        # without tools so the model summarizes what it gathered instead of
        # silently returning a truncated tool-loop state.
        _log.warning(
            "[%s] max iterations (%d) reached -- requesting final answer",
            self.role,
            self.max_iterations,
        )
        content = await self._final_answer(messages, user_text)
        state[self.output_key] = self._finalize_output(content, user_text)
        return state

    def _initial_messages(self, user_text: str) -> list[Message]:
        """Build the opening message list: system prompt, memory, user input."""
        messages: list[Message] = [Message(role="system", content=self._render_system_prompt())]
        if self.memory is not None:
            messages.extend(self.memory.get())  # previous exchanges as context
        messages.append(Message(role="user", content=user_text))
        return messages

    async def _chat(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None,
        context: Context,
        node_name: str,
    ) -> LLMResponse:
        """Call the LLM, enforcing the run's token budget if one is set.

        The budget is checked before the call and charged after it, so a
        call that crosses the limit happens exactly once and raises only
        after its usage is accounted.
        """
        if context.budget is not None:
            context.budget.check()
        if context._stream_queue is None:
            response = await self.llm.chat(messages, tools=tools)
        else:
            response = await self._stream_chat(messages, tools, context, node_name)
        if context.budget is not None:
            context.budget.add(response.usage)
        return response

    async def _stream_chat(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None,
        context: Context,
        node_name: str,
    ) -> LLMResponse:
        """Consume chat_stream(), emitting a TokenEvent per text delta.

        Chunks are accumulated into a complete response so downstream tool
        handling is identical to the non-streaming path.
        """
        content_parts: list[str] = []
        tool_call: ToolCall | None = None
        usage = Usage()
        async for chunk in self.llm.chat_stream(messages, tools=tools):
            if chunk.content:
                content_parts.append(chunk.content)
                context.stream(TokenEvent(node=node_name, content=chunk.content))
            if chunk.tool_call_delta is not None:
                tool_call = chunk.tool_call_delta
            if chunk.usage is not None:
                usage = chunk.usage
        return LLMResponse(
            content="".join(content_parts) or None,
            tool_calls=[tool_call] if tool_call else [],
            usage=usage,
        )

    async def _run_tool_calls(
        self,
        response: LLMResponse,
        messages: list[Message],
        context: Context,
        node_name: str,
    ) -> None:
        """Execute every tool call in the response and append the exchanges.

        Tool failures become ``"Error: ..."`` results fed back to the model,
        so a broken tool degrades the answer instead of crashing the run.
        """
        messages.append(Message(role="assistant", tool_calls=response.tool_calls))
        tool_map = {t.name: t for t in self.tools}

        for tc in response.tool_calls or []:
            context.stream(ToolCallEvent(node=node_name, tool=tc.name, arguments=tc.arguments))

            tool = tool_map.get(tc.name)
            if tool is None:
                result: Any = f"Error: unknown tool '{tc.name}'"
            else:
                try:
                    result = await tool.invoke(tc.arguments, context)
                except Exception as exc:
                    _log.error("[%s] tool '%s' failed: %s", self.role, tc.name, exc)
                    result = f"Error: {exc}"

            context.stream(ToolResultEvent(node=node_name, tool=tc.name, result=result))
            messages.append(Message(role="tool", content=str(result), tool_call_id=tc.id))

    async def _final_answer(self, messages: list[Message], user_text: str) -> str:
        """Ask for a final answer without tools after the iteration cap."""
        messages.append(
            Message(
                role="user",
                content=(
                    "You have reached the iteration limit. Based on the "
                    "information gathered so far, provide your final answer now."
                ),
            )
        )
        response = await self.llm.chat(messages, tools=None)
        return response.content or "Unable to complete analysis."

    def _finalize_output(self, content: str, user_text: str) -> Any:
        """Parse structured output if a schema is set.

        The exchange is recorded in memory only after a successful parse --
        a failed parse must not pollute the agent's memory with garbage.
        """
        if self.output_schema is None:
            if self.memory is not None:
                self.memory.add("user", user_text)
                self.memory.add("assistant", content)
            return content

        import json
        import re

        cleaned = re.sub(
            r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.MULTILINE
        ).strip()

        # Pydantic BaseModel
        if hasattr(self.output_schema, "model_validate_json"):
            parsed = self.output_schema.model_validate_json(cleaned)
        else:
            # Plain dataclass / constructor -- parse dict and splat
            try:
                data = json.loads(cleaned)
                parsed = self.output_schema(**data)
            except Exception as e:
                raise ConfigError(
                    f"Failed to parse structured output as "
                    f"{getattr(self.output_schema, '__name__', self.output_schema)}: {e}\n"
                    f"Raw output: {content[:300]}"
                ) from e

        if self.memory is not None:
            self.memory.add("user", user_text)
            self.memory.add("assistant", content)
        return parsed
