"""Pending human approvals for paper-trading decisions.

When ``PaperConfig.require_approval`` is on, the tick pauses after the
agent proposes decisions: they are persisted here (surviving restarts)
until a human approves or rejects them via the API. Forced stop-loss
sweeps never wait -- they run in every tick regardless of pending state.

At most one record exists at a time: while one is pending, ticks skip
agent decision-making entirely (no LLM spend).

File: data/paper/pending_approval.json (gitignored).
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from datetime import datetime  # wall clock -- declared seam (see allowlist)
from pathlib import Path
from typing import Any

from examples.stock_assistant import paper
from examples.stock_assistant.paper import _load_json, _save_json


@dataclass
class PendingApproval:
    """One set of proposed decisions awaiting a human."""

    id: str
    created_at: str
    decisions: list[dict]
    proposed_equity: float


def _pending_path() -> Path:
    # Read DATA_DIR lazily: tests monkeypatch paper.DATA_DIR per case.
    return paper.DATA_DIR / "pending_approval.json"


def load_pending() -> PendingApproval | None:
    """Return the pending record, or None when nothing awaits approval."""
    data = _load_json(_pending_path(), None)
    if data is None:
        return None
    try:
        return PendingApproval(**data)
    except TypeError:
        return None  # corrupt record -- treat as absent


def save_pending(decisions: list[dict], proposed_equity: float) -> PendingApproval:
    """Persist the proposed decisions; returns the created record."""
    pending = PendingApproval(
        id=uuid.uuid4().hex[:10],
        created_at=datetime.now().isoformat(timespec="seconds"),
        decisions=decisions,
        proposed_equity=round(proposed_equity, 2),
    )
    _save_json(_pending_path(), asdict(pending))
    return pending


def clear_pending() -> None:
    """Drop the pending record (after resolve or reject)."""
    _pending_path().unlink(missing_ok=True)


def decision_to_dict(decision: Any) -> dict:
    """Normalize a TradeDecision (pydantic/dataclass/namespace) to a dict."""
    return {
        "symbol": str(getattr(decision, "symbol", "")).upper().strip(),
        "action": str(getattr(decision, "action", "hold")).lower().strip(),
        "shares": int(getattr(decision, "shares", 0) or 0),
        "reason": str(getattr(decision, "reason", "") or "")[:200],
    }
