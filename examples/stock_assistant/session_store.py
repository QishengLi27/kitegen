"""Chat session store and LLM-usage persistence for the analyst demo."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from examples.stock_assistant.monitor import DATA_DIR, _save_json


@dataclass
class Session:
    history: list[dict] = field(default_factory=list)


sessions: dict[str, Session] = {}


async def _autosave_usage() -> None:
    """Persist LLM usage history every 60s (survives restarts)."""
    while True:
        try:
            save_usage()  # sync -- file write is fast, don't block the loop on it
        except Exception:
            logging.getLogger("kitegen").exception("[usage] autosave failed")
        await asyncio.sleep(60)


def save_usage() -> None:
    """Write the token tracker to data/usage.json."""

    from examples.stock_assistant.agents import llm_tracker

    path = DATA_DIR / "usage.json"
    _save_json(path, llm_tracker.to_dict())
