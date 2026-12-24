"""Tests for demo tool capability metadata -- locks the Step 2 annotations.

The annotation table is the contract consumed by the capability catalog
(Step 3): every demo tool must have a non-default domain, and write tools
must be marked side_effect=True so plan-time filtering can keep mutations
out of read-only analysis nodes.
"""

from examples.stock_assistant import agents, tools

ALL_TOOLS = [
    tools.lookup_stock,
    tools.get_fundamentals,
    tools.calculate_position_size,
    tools.get_technical_summary,
    tools.compute_signal,
    agents.get_my_position,
    agents.list_my_positions,
    agents.record_position,
    agents.remove_position,
    agents.set_stop_loss,
    agents.set_take_profit,
]

WRITE_TOOLS = [
    agents.record_position,
    agents.remove_position,
    agents.set_stop_loss,
    agents.set_take_profit,
]


def test_every_demo_tool_has_explicit_domain():
    """No demo tool stays on the 'general' default."""
    for t in ALL_TOOLS:
        assert t.domain != "general", f"{t.name} missing domain annotation"


def test_write_tools_marked_side_effect():
    for t in WRITE_TOOLS:
        assert t.side_effect is True, f"{t.name} writes state, must be side_effect=True"


def test_read_tools_have_no_side_effect():
    for t in ALL_TOOLS:
        if t not in WRITE_TOOLS:
            assert t.side_effect is False, f"{t.name} is read-only"


def test_cost_is_a_known_level():
    for t in ALL_TOOLS:
        assert t.cost in ("cheap", "moderate", "expensive"), f"{t.name}: bad cost {t.cost!r}"
