"""kitegen.patterns.reflection — generator/critic improvement loop.

Usage:
    from kitegen.patterns import reflection

    flow = reflection(llm=OpenAIAdapter(), threshold=8, max_iterations=3)
    result = await flow.run({"input": "Write a tagline for a reusable bottle"})
    result["output"]      # the best draft
    result["iterations"]  # how many generate/critique rounds ran
"""

from __future__ import annotations

import json
import re
from typing import Any

from kitegen.agent import Agent
from kitegen.core import ConfigError, Context
from kitegen.graph import Graph
from kitegen.llm import LLMAdapter

DEFAULT_GENERATOR_PROMPT = (
    "You are a writer. Produce the best possible response to the user's "
    "request. When you receive a critique of your previous draft, revise the "
    "draft to address every point in it. Output only the draft itself."
)

DEFAULT_CRITIC_PROMPT = (
    "You are a strict critic. Evaluate the draft against the user's request "
    "and score it from 1 to 10 ({threshold} or above means acceptable). "
    "Respond with JSON only, no prose: "
    '{{"score": <integer>, "critique": "<what to improve>"}}'
)


def reflection(
    *,
    llm: LLMAdapter,
    generator_prompt: str | None = None,
    critic_prompt: str | None = None,
    threshold: int = 8,
    max_iterations: int = 3,
    input_key: str = "input",
    output_key: str = "output",
):
    """Build a generator ↔ critic reflection loop as a compiled Graph.

    The generator drafts; the critic scores (1–10) with a critique; the
    loop repeats while ``score < threshold`` and ``iterations <
    max_iterations``. The last draft becomes ``state[output_key]``.

    Args:
        llm: Adapter shared by generator and critic.
        generator_prompt: Override for the generator's system prompt.
        critic_prompt: Override for the critic's system prompt.
        threshold: Quality bar (1–10) the critic scores against.
        max_iterations: Cap on generate/critique rounds.
        input_key: State key to read the request from.
        output_key: State key that receives the final draft.

    Returns:
        A compiled Graph — runnable standalone or as a nested node.
    """
    gen_prompt = generator_prompt or DEFAULT_GENERATOR_PROMPT
    crit_prompt = (critic_prompt or DEFAULT_CRITIC_PROMPT).replace("{threshold}", str(threshold))

    generator = Agent(
        role="generator",
        goal="Produce and revise drafts",
        system_prompt=gen_prompt,
        llm=llm,
        input_key="_gen_input",
        output_key="draft",
    )
    critic = Agent(
        role="critic",
        goal="Score drafts and write critiques",
        system_prompt=crit_prompt,
        llm=llm,
        input_key="_critic_input",
        output_key="_critic_raw",
    )

    async def _generate(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
        gen_input = str(state.get(input_key, ""))
        if state.get("critique"):
            gen_input += (
                f"\n\nPrevious draft:\n{state.get('draft', '')}"
                f"\n\nCritique to address:\n{state['critique']}"
            )
        return await generator.execute({**state, "_gen_input": gen_input}, ctx)

    async def _criticize(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
        critic_input = (
            f"User request:\n{state.get(input_key, '')}\n\nDraft:\n{state.get('draft', '')}"
        )
        result = await critic.execute({**state, "_critic_input": critic_input}, ctx)
        parsed = _parse_critique(result.get("_critic_raw") or "")
        result["score"] = parsed["score"]
        result["critique"] = parsed["critique"]
        result["iterations"] = result.get("iterations", 0) + 1
        return result

    def _should_retry(state: dict[str, Any]) -> str:
        below_bar = state.get("score", 0) < threshold
        under_cap = state.get("iterations", 0) < max_iterations
        return "retry" if below_bar and under_cap else "done"

    async def _finalize(state: dict[str, Any]) -> dict[str, Any]:
        return {**state, output_key: state.get("draft", "")}

    g = Graph()
    g.add_node("generator", _generate)
    g.add_node("critic", _criticize)
    g.add_node("finalize", _finalize)
    g.set_entry_point("generator")
    g.add_edge("generator", "critic")
    g.add_conditional_edges("critic", _should_retry, {"retry": "generator", "done": "finalize"})
    return g.compile()


def _parse_critique(raw: str) -> dict[str, Any]:
    """Parse the critic's strict JSON verdict; raise loudly on failure."""
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.MULTILINE)
    try:
        data = json.loads(cleaned)
        return {"score": int(data["score"]), "critique": str(data["critique"])}
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as e:
        raise ConfigError(f"Critic returned unparseable verdict: {raw[:200]!r}") from e
