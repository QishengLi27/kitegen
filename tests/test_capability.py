"""Tests for kitegen.capability -- capability catalog rendering.

The catalog is a prompt artifact: compact text injected into plan-node
prompts so the planner knows what capabilities exist, what they cost,
and which ones write state.
"""

import kitegen as kg
from kitegen.capability import capability_catalog


def _tools():
    @kg.tool(domain="market_data", cost="cheap")
    def lookup_stock(symbol: str) -> str:
        """Look up current stock data by symbol or company name."""
        return symbol

    @kg.tool(domain="portfolio", cost="cheap", side_effect=True)
    def record_position(symbol: str) -> str:
        """Record or update the user's stock position."""
        return symbol

    @kg.tool(domain="analysis", cost="expensive")
    def compute_signal(symbol: str) -> str:
        """Compute a composite technical signal for a stock."""
        return symbol

    return [record_position, compute_signal, lookup_stock]  # deliberately unordered


def test_catalog_groups_by_domain_with_sorted_entries():
    catalog = capability_catalog(_tools())

    lines = catalog.splitlines()
    # Domains sorted alphabetically: analysis < market_data < portfolio
    assert lines[0] == "[analysis]"
    assert "[market_data]" in lines
    assert "[portfolio]" in lines
    assert lines.index("[analysis]") < lines.index("[market_data]") < lines.index("[portfolio]")


def test_catalog_marks_cost_and_write_access():
    catalog = capability_catalog(_tools())

    assert "lookup_stock (cheap, read)" in catalog
    assert "record_position (cheap, WRITE)" in catalog
    assert "compute_signal (expensive, read)" in catalog


def test_catalog_includes_first_line_description():
    catalog = capability_catalog(_tools())

    assert "Look up current stock data" in catalog


def test_catalog_filters_by_domain():
    catalog = capability_catalog(_tools(), domain="portfolio")

    assert "record_position" in catalog
    assert "lookup_stock" not in catalog
    assert "[market_data]" not in catalog


def test_catalog_empty_tools_returns_empty_string():
    assert capability_catalog([]) == ""
