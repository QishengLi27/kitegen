"""kitegen.patterns.plan_execute -- plan, execute steps, replan if needed.

Usage:
    from kitegen.patterns import plan_execute

    flow = plan_execute(llm=OpenAIAdapter(), tools=[search, calculator])
    result = await flow.run({"input": "Compare Q3 revenue across our top 3 markets"})
    result["output"]        # final answer
    result["step_results"]  # [{step, result}, ...] actually executed
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from kitegen.agent import Agent
from kitegen.checkpoint import Checkpointer
from kitegen.core import ConfigError, Context, Runnable
from kitegen.graph import Graph, NodeFn
from kitegen.llm import LLMAdapter
from kitegen.patterns._hitl import is_rejected, make_approval_node
from kitegen.tool import Tool

DEFAULT_PLANNER_PROMPT = (
    "You are a planner. Break the user's request into a short ordered list "
    "of concrete, self-contained steps. Respond with JSON only, no prose: "
    '{"steps": ["step 1", "step 2", ...]}'
)

DEFAULT_REPLANNER_PROMPT = (
    "You review plan execution. Given the original request and the result "
    "of each executed step, decide whether the request is fully answered. "
    "If yes, respond with JSON: "
    '{"replan": false, "final_answer": "<complete answer>"}. '
    "If important information is missing, respond with JSON: "
    '{"replan": true, "reason": "<what is missing>", '
    '"plan": ["new step 1", ...]}. '
    "Respond with JSON only, no prose."
)


def plan_execute(
    *,
    llm: LLMAdapter,
    tools: list[Tool] | None = None,
    max_replans: int = 2,
    planner_prompt: str | None = None,
    replanner_prompt: str | None = None,
    executor: Any | None = None,
    hitl: Literal["off", "plan", "steps"] = "off",
    checkpointer: Checkpointer | None = None,
    input_key: str = "input",
    output_key: str = "output",
) -> Runnable:
    """Build a plan -> execute -> replan loop as a compiled Graph.

    The planner turns the request into steps; the executor runs each step
    with a ReAct agent (tools enabled); the replanner decides -- finish with
    a final answer, or replan with fresh steps (capped at ``max_replans``).

    With ``hitl`` enabled, a human approves work before it runs. The flow
    pauses on an ``Interrupt`` event carrying the pending artifact; resume
    with ``await flow.resume({"approved": True}, thread_id=...)`` -- the
    resume dict may carry edits (``steps`` for a plan, ``step`` or ``skip``
    for a single step). ``{"approved": False}`` ends the run: state gets
    ``_hitl_rejected`` and the output synthesizes whatever already ran.

    Args:
        llm: Adapter shared by planner, step executor, and replanner.
        tools: Tools available to the step executor.
        max_replans: Cap on replans after the initial plan.
        planner_prompt: Override for the planner's system prompt.
        replanner_prompt: Override for the replanner's system prompt.
        executor: Node-level override for the step executor
            (``async fn(state, context) -> state``). Incompatible with
            ``hitl="steps"`` -- per-step approval needs the built-in loop.
        hitl: ``"off"`` (default), ``"plan"`` (approve the step list before
            execution and after every replan), or ``"steps"`` (plan approval
            plus approval before each step).
        checkpointer: Required when ``hitl`` is on -- resume reads the
            checkpointed state.
        input_key: State key to read the request from.
        output_key: State key that receives the final answer.

    Returns:
        A compiled Graph -- runnable standalone or as a nested node.

    Usage:
        flow = plan_execute(llm=llm, hitl="plan", checkpointer=MemorySaver())
        state = await flow.invoke({"input": "..."}, thread_id="t1")
        # state["_interrupted_at"] == "approve_plan"; the Interrupt event
        # payload is {"kind": "plan", "steps": [...]}
        state = await flow.resume({"approved": True}, thread_id="t1")
    """
    _validate_hitl(hitl, executor=executor, checkpointer=checkpointer)
    agents = _build_agents(
        llm,
        tools=tools,
        planner_prompt=planner_prompt,
        replanner_prompt=replanner_prompt,
        input_key=input_key,
    )
    return _wire_graph(
        agents,
        executor=executor,
        max_replans=max_replans,
        hitl=hitl,
        checkpointer=checkpointer,
        input_key=input_key,
        output_key=output_key,
    )


def _validate_hitl(hitl: str, *, executor: Any | None, checkpointer: Checkpointer | None) -> None:
    """Fail loudly on HITL configurations that cannot work."""
    if hitl == "off":
        return
    if checkpointer is None:
        raise ConfigError(f'hitl="{hitl}" requires a checkpointer to resume from')
    if hitl == "steps" and executor is not None:
        raise ConfigError('hitl="steps" is incompatible with a custom executor')


@dataclass
class _PlanAgents:
    """The internal agents of a plan_execute flow."""

    planner: Agent
    step_runner: Agent
    replanner: Agent


def _build_agents(
    llm: LLMAdapter,
    *,
    tools: list[Tool] | None,
    planner_prompt: str | None,
    replanner_prompt: str | None,
    input_key: str,
) -> _PlanAgents:
    return _PlanAgents(
        planner=Agent(
            role="planner",
            goal="Break requests into steps",
            system_prompt=planner_prompt or DEFAULT_PLANNER_PROMPT,
            llm=llm,
            input_key=input_key,
            output_key="_plan_raw",
        ),
        step_runner=Agent(
            role="executor",
            goal="Execute one plan step with tools",
            tools=tools,
            llm=llm,
            input_key="_step",
            output_key="_step_result",
        ),
        replanner=Agent(
            role="replanner",
            goal="Judge results and decide whether to replan",
            system_prompt=replanner_prompt or DEFAULT_REPLANNER_PROMPT,
            llm=llm,
            input_key="_replan_input",
            output_key="_replan_raw",
        ),
    )


def _make_planner(agents: _PlanAgents) -> NodeFn:
    """Node: parse the initial step list and reset execution bookkeeping."""

    async def _plan(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
        result = await agents.planner.execute(state, ctx)
        result["plan"] = _parse_steps(result.get("_plan_raw") or "")
        result["step_results"] = []
        result["replans"] = 0
        result["_step_index"] = 0
        return result

    return _plan


def _make_execute(agents: _PlanAgents) -> NodeFn:
    """Node: run every planned step through the executor agent."""

    async def _execute(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
        results = list(state.get("step_results", []))
        for step in state.get("plan", []):
            ran = await agents.step_runner.execute({**state, "_step": step}, ctx)
            results.append({"step": step, "result": ran.get("_step_result", "")})
        state["step_results"] = results
        return state

    return _execute


def _make_execute_step(agents: _PlanAgents) -> NodeFn:
    """Node: run the single step at ``_step_index`` (hitl="steps" loop)."""

    async def _execute_step(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
        index = state.get("_step_index", 0)
        step = state["plan"][index]
        results = list(state.get("step_results", []))
        if state.pop("_skip_step", False):
            results.append({"step": step, "result": "(skipped by reviewer)"})
        else:
            ran = await agents.step_runner.execute({**state, "_step": step}, ctx)
            results.append({"step": step, "result": ran.get("_step_result", "")})
        state["step_results"] = results
        state["_step_index"] = index + 1
        return state

    return _execute_step


def _make_approve_plan() -> NodeFn:
    """Approval node: human reviews (and may edit) the planned steps."""
    return make_approval_node(
        kind="plan",
        build_payload=lambda state: {"steps": list(state.get("plan", []))},
        apply_decision=_apply_plan_decision,
    )


def _apply_plan_decision(state: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
    steps = decision.get("steps")
    if steps is not None:
        state["plan"] = [str(s) for s in steps]
        state["_step_index"] = 0
    return state


def _make_approve_step() -> NodeFn:
    """Approval node: human reviews (may edit or skip) the next step."""
    return make_approval_node(
        kind="step",
        build_payload=_step_payload,
        apply_decision=_apply_step_decision,
    )


def _step_payload(state: dict[str, Any]) -> dict[str, Any]:
    index = state.get("_step_index", 0)
    plan = state.get("plan", [])
    return {"index": index, "step": plan[index], "remaining": len(plan) - index}


def _apply_step_decision(state: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
    if decision.get("skip"):
        state["_skip_step"] = True
    elif decision.get("step") is not None:
        state["plan"][state.get("_step_index", 0)] = str(decision["step"])
    return state


def _make_replan(agents: _PlanAgents, *, max_replans: int, input_key: str) -> NodeFn:
    """Node: judge step results; finish or replan (capped at ``max_replans``)."""

    async def _replan(state: dict[str, Any], ctx: Context) -> dict[str, Any]:
        payload = (
            f"Original request:\n{state.get(input_key, '')}\n\n"
            f"Executed steps and results:\n"
            f"{json.dumps(state.get('step_results', []), indent=2)}"
        )
        result = await agents.replanner.execute({**state, "_replan_input": payload}, ctx)
        decision = _parse_decision(result.get("_replan_raw") or "")
        if decision["replan"] and result.get("replans", 0) >= max_replans:
            decision = {"replan": False, "final_answer": None}  # capped: finish
        result["_decision"] = decision
        if decision["replan"]:
            result["replans"] = result.get("replans", 0) + 1
            result["plan"] = decision["plan"]
            result["step_results"] = []
            result["_step_index"] = 0
        return result

    return _replan


def _route(state: dict[str, Any]) -> str:
    """Loop back to the executor while the replanner asks for more steps."""
    return "replan" if state.get("_decision", {}).get("replan") else "done"


def _after_approval(state: dict[str, Any]) -> str:
    """Route an approval node: rejected ends the run, approved continues."""
    return "rejected" if is_rejected(state) else "approved"


def _after_plan_approval(state: dict[str, Any]) -> str:
    """Route plan approval in steps mode; an empty plan skips to the replanner."""
    if is_rejected(state):
        return "rejected"
    return "approved" if state.get("plan") else "empty"


def _route_steps(state: dict[str, Any]) -> str:
    """Loop back to step approval while unexecuted steps remain."""
    return "next" if state.get("_step_index", 0) < len(state.get("plan", [])) else "done"


def _make_finalize(*, output_key: str) -> NodeFn:
    """Node: emit the replanner's answer (or a step-result synthesis)."""

    async def _finalize(state: dict[str, Any]) -> dict[str, Any]:
        answer = state.get("_decision", {}).get("final_answer") or _synthesize(state)
        return {**state, output_key: answer}

    return _finalize


def _wire_graph(
    agents: _PlanAgents,
    *,
    executor: Any | None,
    max_replans: int,
    hitl: str,
    checkpointer: Checkpointer | None,
    input_key: str,
    output_key: str,
) -> Runnable:
    """Assemble plan -> execute -> replan (loop) -> finalize and compile."""
    g = Graph()
    g.add_node("planner", _make_planner(agents))
    g.add_node("replanner", _make_replan(agents, max_replans=max_replans, input_key=input_key))
    g.add_node("finalize", _make_finalize(output_key=output_key))
    g.set_entry_point("planner")
    execution_entry = _wire_execution(g, agents, executor=executor, hitl=hitl)
    g.add_edge("planner", execution_entry)
    g.add_conditional_edges("replanner", _route, {"replan": execution_entry, "done": "finalize"})
    return g.compile(checkpointer=checkpointer)


def _wire_execution(g: Graph, agents: _PlanAgents, *, executor: Any | None, hitl: str) -> str:
    """Add executor and approval nodes; return the node following the planner."""
    if hitl == "off":
        g.add_node("executor", executor or _make_execute(agents))
        g.add_edge("executor", "replanner")
        return "executor"
    g.add_node("approve_plan", _make_approve_plan())
    if hitl == "plan":
        g.add_node("executor", executor or _make_execute(agents))
        g.add_edge("executor", "replanner")
        g.add_conditional_edges(
            "approve_plan", _after_approval, {"approved": "executor", "rejected": "finalize"}
        )
        return "approve_plan"
    g.add_node("approve_step", _make_approve_step())
    g.add_node("executor", _make_execute_step(agents))
    g.add_conditional_edges(
        "approve_plan",
        _after_plan_approval,
        {"approved": "approve_step", "empty": "replanner", "rejected": "finalize"},
    )
    g.add_conditional_edges(
        "approve_step", _after_approval, {"approved": "executor", "rejected": "finalize"}
    )
    g.add_conditional_edges("executor", _route_steps, {"next": "approve_step", "done": "replanner"})
    return "approve_plan"


def _strip_fences(raw: str) -> str:
    return re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.MULTILINE).strip()


def _parse_steps(raw: str) -> list[str]:
    """Parse the planner's JSON step list; raise loudly on failure."""
    try:
        data = json.loads(_strip_fences(raw))
        steps = data["steps"] if isinstance(data, dict) else data
        return [str(s) for s in steps]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        raise ConfigError(f"Planner returned unparseable steps: {raw[:200]!r}") from e


def _parse_decision(raw: str) -> dict[str, Any]:
    """Parse the replanner's JSON decision; raise loudly on failure."""
    try:
        data = json.loads(_strip_fences(raw))
        replan = bool(data["replan"])
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        raise ConfigError(f"Replanner returned unparseable decision: {raw[:200]!r}") from e
    decision: dict[str, Any] = {"replan": replan, "final_answer": data.get("final_answer")}
    if replan:
        decision["plan"] = [str(s) for s in data.get("plan", [])]
    return decision


def _synthesize(state: dict[str, Any]) -> str:
    """Fallback answer built from step results when none was given."""
    parts = [f"{r['step']}: {r['result']}" for r in state.get("step_results", [])]
    return "\n".join(parts) or "No results."
