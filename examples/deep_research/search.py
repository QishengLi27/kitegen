"""Search tools for the deep_research example.

``wikipedia_search`` works without keys; ``tavily_search`` activates when
``TAVILY_API_KEY`` is set. Both return ``[{title, url, snippet}]`` -- the
shape ``deep_research`` extracts citation sources from.
"""

from __future__ import annotations

import os
import re

import requests

import kitegen as kg

_WIKIPEDIA_URL = "https://en.wikipedia.org/w/api.php"
_TAVILY_URL = "https://api.tavily.com/search"
_USER_AGENT = {"User-Agent": "kitegen-example/0.2"}


@kg.tool
def wikipedia_search(query: str) -> list[dict]:
    """Search Wikipedia for articles about a query."""
    resp = requests.get(
        _WIKIPEDIA_URL,
        params={
            "action": "query",
            "list": "search",
            "srsearch": query,
            "format": "json",
            "srlimit": 3,
        },
        headers=_USER_AGENT,
        timeout=15,
    )
    resp.raise_for_status()
    return _wikipedia_results(resp.json())


@kg.tool
def tavily_search(query: str) -> list[dict]:
    """Search the web via Tavily (requires TAVILY_API_KEY)."""
    key = os.environ.get("TAVILY_API_KEY")
    if not key:
        raise RuntimeError("TAVILY_API_KEY is not set")
    resp = requests.post(
        _TAVILY_URL,
        json={"api_key": key, "query": query, "max_results": 3},
        timeout=15,
    )
    resp.raise_for_status()
    return _tavily_results(resp.json())


def choose_search(name: str = "auto") -> kg.Tool:
    """Pick the search backend: explicit choice, or Tavily when its key is set."""
    if name == "tavily" or (name == "auto" and os.environ.get("TAVILY_API_KEY")):
        return tavily_search
    if name not in ("auto", "wikipedia"):
        raise ValueError(f"Unknown search backend: {name}")
    return wikipedia_search


def _wikipedia_results(payload: dict) -> list[dict]:
    """Normalize the MediaWiki search response to {title, url, snippet}."""
    results = payload.get("query", {}).get("search", [])
    return [
        {
            "title": r["title"],
            "url": f"https://en.wikipedia.org/wiki/{r['title'].replace(' ', '_')}",
            "snippet": re.sub(r"<[^>]+>", "", r["snippet"]),
        }
        for r in results
    ]


def _tavily_results(payload: dict) -> list[dict]:
    """Normalize the Tavily search response to {title, url, snippet}."""
    return [
        {
            "title": r.get("title", ""),
            "url": r.get("url", ""),
            "snippet": r.get("content", ""),
        }
        for r in payload.get("results", [])
    ]
