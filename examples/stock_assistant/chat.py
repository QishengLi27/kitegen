"""Chat SSE endpoints for the kitegen stock analyst demo.

/chat streams the 3-agent pipeline as Server-Sent Events; /reset clears
a session's history.
"""

from __future__ import annotations

import contextlib
import json
import re
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

import kitegen as kg
from examples.stock_assistant.agents import get_pipeline
from examples.stock_assistant.session_store import Session, save_usage, sessions
from examples.stock_assistant.tools import resolve_symbol, set_risk_mode

router = APIRouter()

# Stage metadata for the /chat SSE stream
_STAGE_LABELS = {
    "research": "Step 1 - Research",
    "strategy": "Step 2 - Strategy",
    "advice": "Step 3 - Advice",
}

# Agent roles emitted by ToolCallEvent/ToolResultEvent do not match the
# graph node names used by NodeStart/NodeEnd. Map them back so progress
# updates attach to the correct stage in the UI.
_ROLE_TO_STAGE = {
    "stock researcher": "research",
    "trading strategist": "strategy",
    "personal portfolio analyst": "advice",
}

_FORCE_RESEARCH_KEYWORDS = ("re-research", "reanalyze", "deep dive", "force")


def _sse(payload: dict) -> str:
    """One Server-Sent-Events data line."""
    return f"data: {json.dumps(payload)}\n\n"


def _build_chat_state(session: Session, msg: str) -> tuple[dict, str | None]:
    """Assemble the pipeline input state from the session and message.

    Returns ``(state, resolved_symbol)`` -- the symbol doubles as the
    research-cache key downstream.
    """
    sym = resolve_symbol(msg)
    sym_hint = f"\n[Resolved stock symbol from query: {sym}]" if sym else ""

    # Conversation history as separate context -- the current question is
    # the only thing that matters for THIS run
    history_text = ""
    if session.history:
        recent = session.history[-4:]  # last 2 exchanges, brief
        history_text = "Previous conversation (context only):\n" + "\n".join(
            f"{'User' if h['role'] == 'user' else 'Assistant'}: {h['content'][:200]}"
            for h in recent
        )

    # Force-refresh keywords bypass the research cache
    force_research = any(k in msg.lower() for k in _FORCE_RESEARCH_KEYWORDS)

    # Same thread_id per session is intentional -- kitegen's checkpoint merge
    # semantics keep saved state as the base while the new keys win.
    state = {
        "user_message": msg + sym_hint,
        "history": history_text,
        "symbol": sym,
        "force_research": force_research,
        "_node_history": [],
    }
    return state, sym


@router.post("/chat")
async def chat(request: Request):
    """Stream agent response via SSE. Send {"message": "...", "thread_id": "..."}."""
    data = await request.json()
    msg = str(data.get("message", "")).strip()
    tid = data.get("thread_id", "default")

    # Pick the mode-specific pipeline. The request's risk_mode drives both
    # the agents' goals/personalities (baked into the pipeline) and the
    # tool thresholds (set per request via set_risk_mode in the stream).
    mode = str(data.get("risk_mode", "normal")).lower().strip()
    mode = mode if mode in ("conservative", "normal", "aggressive") else "normal"
    pipeline, pipeline_saver = get_pipeline(mode)

    if not msg:

        async def empty():
            yield _sse({"type": "error", "message": "Empty message"})

        return StreamingResponse(empty(), media_type="text/event-stream")

    # Maintain session history
    session = sessions.get(tid)
    if session is None:
        session = Session()
        sessions[tid] = session

    state, sym = _build_chat_state(session, msg)

    return StreamingResponse(
        _chat_event_stream(
            pipeline=pipeline,
            pipeline_saver=pipeline_saver,
            state=state,
            thread_id=tid,
            session=session,
            message=msg,
            symbol=sym,
            stage_labels=_STAGE_LABELS,
            risk_mode=mode,
        ),
        media_type="text/event-stream",
    )


def _translate_event(event: Any, stage_labels: dict[str, str]) -> str | None:
    """Map one graph event to an SSE line (None = swallow the event)."""
    match event:
        case kg.NodeStart(node=n):
            return _sse({"type": "stage_started", "stage": n, "label": stage_labels.get(n, n)})
        case kg.NodeEnd(node=n):
            return _sse({"type": "stage_done", "stage": n})
        case kg.ToolCallEvent(node=n, tool=t, arguments=_):
            # Stream live progress so the UI does not feel frozen
            # during long tool-call round trips.
            stage = _ROLE_TO_STAGE.get(n, n)
            return _sse(
                {
                    "type": "progress",
                    "stage": stage,
                    "status": "calling",
                    "tool": t,
                    "detail": f"Calling {t}...",
                }
            )
        case kg.ToolResultEvent(node=n, tool=t, result=_):
            stage = _ROLE_TO_STAGE.get(n, n)
            return _sse(
                {
                    "type": "progress",
                    "stage": stage,
                    "status": "done",
                    "tool": t,
                    "detail": f"{t} returned",
                }
            )
        case kg.Custom(data=d):
            if isinstance(d, dict) and d.get("type") == "stage":
                return _sse({"type": "stage_output", "stage": d["stage"], "content": d["content"]})
            return None
        case kg.NodeError(node=n, error=e):
            return _sse({"type": "error", "message": f"{n}: {e}"})
        case _:
            return None


async def _chat_event_stream(
    pipeline: Any,
    pipeline_saver: Any,
    state: dict,
    thread_id: str,
    session: Session,
    message: str,
    symbol: str | None,
    stage_labels: dict[str, str] | None = None,
    risk_mode: str = "normal",
):
    """Async generator that yields SSE events for the /chat endpoint.

    Forwards graph lifecycle events plus tool-call progress so the UI stays
    responsive during long LLM/tool round trips.
    """
    # Tools derive their thresholds from the risk-mode context var. Set it
    # in this request's task so every agent/tool call in the pipeline sees
    # the mode the user picked (contextvars are task-local, so this never
    # leaks into other requests).
    set_risk_mode(risk_mode)
    labels = stage_labels if stage_labels is not None else _STAGE_LABELS

    collected = ""
    try:
        async for event in pipeline.invoke_stream(state, thread_id=thread_id):
            line = _translate_event(event, labels)
            if line:
                yield line

        # Load final state and stream the advice as tokens
        final_state = await pipeline_saver.load(thread_id)
        if final_state and final_state.get("output"):
            collected = final_state["output"]
            # Split preserving newlines/spaces -- the advice is markdown and
            # the frontend renders it; naive word-splitting would destroy
            # heading/table syntax.
            for piece in re.split(r"(\s+)", collected):
                if piece:
                    yield _sse({"type": "token", "content": piece})

        session.history.append({"role": "user", "content": message})
        if collected:
            session.history.append({"role": "assistant", "content": collected})

        # Persist usage immediately -- no waiting for the 60s autosave
        with contextlib.suppress(Exception):
            save_usage()

        yield _sse({"type": "done", "symbol": symbol})
    except Exception as e:
        err = str(e)
        # Friendly message for missing API key
        if "api_key" in err.lower() or "credentials" in err.lower():
            err = (
                "No LLM API key configured. Set OPENAI_API_KEY or LLM_API_KEY environment variable."
            )
        yield _sse({"type": "error", "message": err})


@router.post("/reset")
async def reset(request: Request):
    data = await request.json()
    sessions.pop(data.get("thread_id", "default"), None)
    return {"status": "ok"}
