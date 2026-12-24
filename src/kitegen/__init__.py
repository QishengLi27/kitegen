"""kitegen -- A lightweight agent framework.

Composable agents, tasks, crews, and graphs. Bring your own LLM and tools.

Usage:
    import kitegen as kg

    @kg.tool
    def search(query: str) -> str:
        return "..."

    agent = kg.Agent(
        role="researcher",
        goal="Find facts",
        tools=[search],
        llm=kg.OpenAIAdapter(model="gpt-4o"),
    )

    result = await agent.run({"topic": "AI"})
"""

from kitegen import eval as eval
from kitegen.agent import Agent
from kitegen.capability import capability_catalog
from kitegen.checkpoint import Checkpointer, MemorySaver, PostgresSaver

# Backward compatibility: legacy direct LLM helpers
from kitegen.contrib.llm import ChatResponse, chat, chat_stream, chat_structured
from kitegen.core import (
    Budget,
    BudgetExceeded,
    BudgetExceededError,
    Complete,
    ConfigError,
    Context,
    Custom,
    Executable,
    ExecutableTypeError,
    FunctionExecutable,
    Interrupt,
    InterruptError,
    KitegenError,
    LLMRetryableError,
    NodeEnd,
    NodeError,
    NodeStart,
    NodeTrace,
    RetryPolicy,
    Runnable,
    TokenEvent,
    ToolCallEvent,
    ToolResultEvent,
    as_executable,
    execute_with_retry,
    interrupt,
)
from kitegen.deploy import to_worker
from kitegen.graph import Graph, stream_event
from kitegen.llm import (
    LLM,
    AnthropicAdapter,
    LiteLLMAdapter,
    LLMAdapter,
    LLMResponse,
    LLMStreamChunk,
    Message,
    OpenAIAdapter,
    ToolCall,
    Usage,
)
from kitegen.memory import BufferMemory, Memory
from kitegen.resilience import CircuitBreaker, CircuitOpenError, TokenTracker
from kitegen.tool import Tool, tool

__version__ = "0.1.0"

__all__ = [
    # Core
    "Context",
    "Executable",
    "Runnable",
    "FunctionExecutable",
    "as_executable",
    "execute_with_retry",
    "RetryPolicy",
    "KitegenError",
    "ConfigError",
    "ExecutableTypeError",
    "LLMRetryableError",
    "InterruptError",
    "interrupt",
    "NodeTrace",
    "NodeStart",
    "NodeEnd",
    "NodeError",
    "Interrupt",
    "Complete",
    "Budget",
    "BudgetExceeded",
    "BudgetExceededError",
    "Custom",
    "TokenEvent",
    "ToolCallEvent",
    "ToolResultEvent",
    # Graph
    "Graph",
    "Agent",
    "stream_event",
    # Tools
    "Tool",
    "tool",
    # Capability
    "capability_catalog",
    # LLM adapters
    "LLM",
    "LLMAdapter",
    "OpenAIAdapter",
    "AnthropicAdapter",
    "LiteLLMAdapter",
    "LLMResponse",
    "LLMStreamChunk",
    "Message",
    "ToolCall",
    "Usage",
    # Resilience
    "CircuitBreaker",
    "CircuitOpenError",
    "TokenTracker",
    # Checkpoints
    "Checkpointer",
    "MemorySaver",
    "PostgresSaver",
    # Deployment
    "to_worker",
    # Eval
    "eval",
    # Memory
    "Memory",
    "BufferMemory",
    # Legacy compatibility
    "ChatResponse",
    "chat",
    "chat_stream",
    "chat_structured",
]
