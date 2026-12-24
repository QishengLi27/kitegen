"""Risk-mode context for the kitegen analyst demo.

The backend/chat layer sets the active risk mode per request via
set_risk_mode(). Tool defaults (position sizing, signal thresholds) then
derive from the active profile so LLM agents do not need to hard-code
numeric values.
"""

from __future__ import annotations

import contextvars
import os

RISK_MODES = {"conservative", "normal", "aggressive"}

RISK_PROFILES = {
    "conservative": {
        "risk_pct": 0.5,  # % of equity risked per trade
        "rsi_bull": 60,  # need stronger momentum to vote bullish
        "rsi_bear": 40,
        "atr_stop_mult": 1.0,
        "atr_tp_mult": 1.5,
    },
    "normal": {
        "risk_pct": 1.0,
        "rsi_bull": 55,
        "rsi_bear": 45,
        "atr_stop_mult": 1.0,
        "atr_tp_mult": 2.0,
    },
    "aggressive": {
        "risk_pct": 2.0,  # larger position for bigger returns / faster recovery
        "rsi_bull": 50,  # easier to trigger a bullish vote
        "rsi_bear": 50,
        "atr_stop_mult": 1.5,  # wider stop to ride volatility
        "atr_tp_mult": 3.0,  # farther target for bigger payoff
    },
}

_RISK_MODE_VAR: contextvars.ContextVar[str] = contextvars.ContextVar(
    "risk_mode",
    default=os.getenv("RISK_MODE", "normal").lower().strip(),  # noqa: B039 -- str is immutable
)


def get_risk_mode() -> str:
    """Return the active risk mode for the current execution context."""
    mode = _RISK_MODE_VAR.get()
    return mode if mode in RISK_MODES else "normal"


def set_risk_mode(mode: str) -> None:
    """Set the active risk mode for the current execution context."""
    mode = mode.lower().strip()
    if mode not in RISK_MODES:
        raise ValueError(f"Invalid risk_mode '{mode}'. Must be one of: {sorted(RISK_MODES)}")
    _RISK_MODE_VAR.set(mode)


def risk_profile(mode: str | None = None) -> dict[str, float]:
    """Return the numeric profile for a risk mode (active mode by default)."""
    mode = (mode or get_risk_mode()).lower().strip()
    return dict(RISK_PROFILES.get(mode, RISK_PROFILES["normal"]))
