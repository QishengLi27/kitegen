"""kitegen.patterns._hitl -- shared human-approval node for the patterns.

Private to kitegen.patterns; not part of the public API.

Usage:
    from kitegen.patterns._hitl import is_rejected, make_approval_node

    approve = make_approval_node(
        kind="plan",
        build_payload=lambda state: {"steps": list(state.get("plan", []))},
        apply_decision=lambda state, d: {**state, "plan": d.get("steps", state["plan"])},
    )
    g.add_node("approve_plan", approve)
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kitegen.core import ConfigError, interrupt
from kitegen.graph import NodeFn

REJECTED_KEY = "_hitl_rejected"
REJECTION_KEY = "hitl_rejection"


def require_checkpointer(hitl: str, checkpointer: Any) -> None:
    """Fail loudly when HITL is on but no checkpointer was given."""
    if hitl != "off" and checkpointer is None:
        raise ConfigError(f'hitl="{hitl}" requires a checkpointer to resume from')


def is_rejected(state: dict[str, Any]) -> bool:
    """Return True when an approval node rejected the pending work."""
    return bool(state.get(REJECTED_KEY))


def make_approval_node(
    *,
    kind: str,
    build_payload: Callable[[dict[str, Any]], dict[str, Any]],
    apply_decision: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
) -> NodeFn:
    """Build an idempotent human-approval node.

    First execution: assemble ``{"kind": kind, **build_payload(state)}`` and
    raise it via ``kg.interrupt()`` -- the runner checkpoints and the caller
    receives an ``Interrupt`` event. The node never mutates state before
    interrupting, so re-execution after resume is safe.

    On resume, the runner re-executes this node with the resume data in
    ``state["_resume_data"]``. The data must be a dict with an ``approved``
    flag; any extra keys are passed on to ``apply_decision`` (for example an
    edited step list). ``{"approved": false}`` marks the state rejected --
    route on ``is_rejected()`` to end the run instead of continuing.

    Args:
        kind: Payload discriminator, e.g. ``"plan"`` or ``"step"``.
        build_payload: State -> payload fields sent to the reviewer.
        apply_decision: (state, approved resume data) -> new state.

    Returns:
        A node function taking and returning the run state.
    """

    async def _approve(state: dict[str, Any]) -> dict[str, Any]:
        resume = state.pop("_resume_data", None)
        if resume is not None:
            decision = resume if isinstance(resume, dict) else {"approved": bool(resume)}
            if not decision.get("approved", False):
                state[REJECTED_KEY] = True
                state[REJECTION_KEY] = {"kind": kind, "decision": decision}
                return state
            return apply_decision(state, decision)
        await interrupt({"kind": kind, **build_payload(state)})
        return state  # unreachable: interrupt() always raises

    return _approve
