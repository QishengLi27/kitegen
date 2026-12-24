"""kitegen.patterns -- Prebuilt, composable agentic patterns.

Each factory returns a kernel Runnable (an Agent or a compiled Graph) that
runs standalone via ``.run()`` / ``.stream()`` or nests inside any graph as
a node. Patterns contain no new runtime machinery -- they are prebuilt
compositions of the kitegen kernel.

Usage:
    from kitegen.patterns import react

    agent = react(llm=OpenAIAdapter(), tools=[search], goal="Answer questions")
    result = await agent.run({"input": "..."})
"""

from kitegen.patterns.deep_research import deep_research
from kitegen.patterns.plan_execute import plan_execute
from kitegen.patterns.react import react
from kitegen.patterns.reflection import reflection
from kitegen.patterns.router import router

__all__ = ["deep_research", "plan_execute", "react", "reflection", "router"]
