"""Tests for token streaming -- LLMStreamChunk, chat_stream, TokenEvent flow."""

from types import SimpleNamespace
from typing import Any

import kitegen as kg


class ScriptedStreamLLM(kg.LLMAdapter):
    """Fake LLM that replays scripted chat_stream chunks, one script per call."""

    def __init__(self, scripts: list[list[kg.LLMStreamChunk]]):
        self.scripts = scripts

    async def chat(self, messages, tools=None, **kwargs):
        # Only reached by the capped final-answer path, which never streams.
        return kg.LLMResponse(content="final answer", usage=kg.Usage())

    async def chat_stream(self, messages, tools=None, **kwargs):
        script = self.scripts.pop(0) if self.scripts else []
        for chunk in script:
            yield chunk


def make_response(content=None, tool_calls=None):
    return kg.LLMResponse(content=content, tool_calls=tool_calls or [], usage=kg.Usage())


async def collect(stream) -> tuple[list[Any], dict]:
    events: list[Any] = []
    state: dict = {}
    async for event in stream:
        if isinstance(event, dict):
            state = event
        else:
            events.append(event)
    return events, state


async def test_agent_emits_token_events_in_order():
    """Scripted deltas arrive as TokenEvents; output is the concatenation."""
    llm = ScriptedStreamLLM(
        [
            [
                kg.LLMStreamChunk(content="Hello"),
                kg.LLMStreamChunk(content=", "),
                kg.LLMStreamChunk(content="world"),
                kg.LLMStreamChunk(
                    usage=kg.Usage(prompt_tokens=1, completion_tokens=2, total_tokens=3)
                ),
            ]
        ]
    )
    agent = kg.Agent(role="echo", goal="echo", llm=llm)

    events, state = await collect(agent.stream({"input": "hi"}))

    tokens = [e.content for e in events if isinstance(e, kg.TokenEvent)]
    assert tokens == ["Hello", ", ", "world"]
    assert state["output"] == "Hello, world"


async def test_streaming_tool_calls_execute_normally():
    """A streamed tool-call delta drives normal tool execution."""
    llm = ScriptedStreamLLM(
        [
            [
                kg.LLMStreamChunk(
                    tool_call_delta=kg.ToolCall(id="c1", name="add", arguments={"a": 1, "b": 2})
                )
            ],
            [kg.LLMStreamChunk(content="The sum is 3.")],
        ]
    )

    @kg.tool
    def add(a: int, b: int) -> int:
        """Add two numbers."""
        return a + b

    agent = kg.Agent(role="calc", goal="add", tools=[add], llm=llm)

    events, state = await collect(agent.stream({"input": "1+2?"}))

    tool_calls = [e for e in events if isinstance(e, kg.ToolCallEvent)]
    assert len(tool_calls) == 1
    assert tool_calls[0].arguments == {"a": 1, "b": 2}
    assert state["output"] == "The sum is 3."


async def test_adapter_without_chat_stream_still_streams_one_chunk():
    """The default chat_stream fallback yields the whole response once."""

    class PlainFakeLLM(kg.LLMAdapter):
        async def chat(self, messages, tools=None, **kwargs):
            return make_response(content="full answer")

    agent = kg.Agent(role="test", goal="test", llm=PlainFakeLLM())

    events, state = await collect(agent.stream({"input": "hi"}))

    tokens = [e.content for e in events if isinstance(e, kg.TokenEvent)]
    assert tokens == ["full answer"]
    assert state["output"] == "full answer"


# -- OpenAI-style stream accumulation ---------------------------------------


def make_chunk(content=None, tool_deltas=None, usage=None):
    """Build a fake OpenAI stream chunk."""
    delta = SimpleNamespace(content=content, tool_calls=tool_deltas)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)], usage=usage)


class FakeOpenAIStream:
    def __init__(self, chunks):
        self._chunks = chunks

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._chunks:
            raise StopAsyncIteration
        return self._chunks.pop(0)


def make_openai_client(chunks):
    async def create(**kwargs):
        return FakeOpenAIStream(list(chunks))

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


async def test_openai_stream_accumulates_tool_call_fragments():
    """Tool-call JSON fragments accumulate into one complete ToolCall."""
    chunks = [
        make_chunk(
            tool_deltas=[
                SimpleNamespace(id="c1", function=SimpleNamespace(name="add", arguments='{"a": '))
            ]
        ),
        make_chunk(
            tool_deltas=[
                SimpleNamespace(
                    id=None, function=SimpleNamespace(name=None, arguments='1, "b": 2}')
                )
            ]
        ),
        make_chunk(usage=SimpleNamespace(prompt_tokens=5, completion_tokens=7, total_tokens=12)),
    ]
    adapter = kg.OpenAIAdapter(client=make_openai_client(chunks))

    result = [chunk async for chunk in adapter.chat_stream([kg.Message(role="user", content="hi")])]

    final = result[-1]
    assert final.tool_call_delta is not None
    assert final.tool_call_delta.id == "c1"
    assert final.tool_call_delta.name == "add"
    assert final.tool_call_delta.arguments == {"a": 1, "b": 2}
    assert final.usage is not None
    assert final.usage.total_tokens == 12


async def test_openai_stream_records_usage_once():
    """The tracker records usage exactly once per streamed call."""
    chunks = [
        make_chunk(content="Hi"),
        make_chunk(content=" there"),
        make_chunk(usage=SimpleNamespace(prompt_tokens=5, completion_tokens=7, total_tokens=12)),
    ]
    tracker = kg.TokenTracker()
    adapter = kg.OpenAIAdapter(client=make_openai_client(chunks), tracker=tracker)

    result = [chunk async for chunk in adapter.chat_stream([kg.Message(role="user", content="hi")])]

    contents = [c.content for c in result if c.content]
    assert contents == ["Hi", " there"]
    assert len(tracker._records) == 1
    assert tracker._records[0]["prompt_tokens"] == 5
    assert tracker._records[0]["completion_tokens"] == 7
