"""Tests for kitegen.tool -- Tool metadata (capability annotation)."""

import kitegen as kg


def test_tool_metadata_defaults():
    """Plain @kg.tool gets general/moderate/read-only defaults."""

    @kg.tool
    def noop(x: str) -> str:
        """Do nothing."""
        return x

    assert noop.domain == "general"
    assert noop.cost == "moderate"
    assert noop.side_effect is False


def test_tool_metadata_explicit():
    """Decorator kwargs set capability metadata."""

    @kg.tool(domain="portfolio", cost="cheap", side_effect=True)
    def record(symbol: str) -> str:
        """Record something."""
        return symbol

    assert record.domain == "portfolio"
    assert record.cost == "cheap"
    assert record.side_effect is True


def test_tool_metadata_not_in_llm_schemas():
    """Capability metadata is framework-internal: it must not leak into
    the OpenAI/Anthropic tool schemas sent to the model."""

    @kg.tool(domain="analysis", cost="expensive", side_effect=False)
    def analyze(x: str) -> str:
        """Analyze something."""
        return x

    for schema in (analyze.to_openai_schema(), analyze.to_anthropic_schema()):
        text = str(schema)
        assert "domain" not in text
        assert "expensive" not in text
        assert "side_effect" not in text
