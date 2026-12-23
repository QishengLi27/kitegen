"""Tests for the deep_research example's search helpers (no network)."""

import pytest

from examples.deep_research.search import (
    _tavily_results,
    _wikipedia_results,
    choose_search,
)


def test_wikipedia_results_parses_mediawiki_payload():
    payload = {
        "query": {
            "search": [
                {
                    "title": "Solid-state battery",
                    "snippet": 'A <span class="searchmatch">solid-state</span> battery...',
                }
            ]
        }
    }

    results = _wikipedia_results(payload)

    assert results == [
        {
            "title": "Solid-state battery",
            "url": "https://en.wikipedia.org/wiki/Solid-state_battery",
            "snippet": "A solid-state battery...",
        }
    ]


def test_wikipedia_results_handles_empty_payload():
    assert _wikipedia_results({}) == []


def test_tavily_results_parses_response():
    payload = {
        "results": [
            {"title": "News", "url": "https://news.example/1", "content": "summary"},
            {"url": "https://untitled.example/2"},
        ]
    }

    results = _tavily_results(payload)

    assert results[0] == {"title": "News", "url": "https://news.example/1", "snippet": "summary"}
    assert results[1] == {"title": "", "url": "https://untitled.example/2", "snippet": ""}


def test_choose_search_auto_without_key_picks_wikipedia(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)

    assert choose_search("auto").name == "wikipedia_search"


def test_choose_search_auto_with_key_picks_tavily(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")

    assert choose_search("auto").name == "tavily_search"


def test_choose_search_explicit_and_invalid():
    assert choose_search("wikipedia").name == "wikipedia_search"
    assert choose_search("tavily").name == "tavily_search"
    with pytest.raises(ValueError, match="Unknown search backend"):
        choose_search("bing")
