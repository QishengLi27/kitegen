"""Streaming CLI for the deep_research pattern.

Run from the repo root (provider config comes from .env):

    ./venv/bin/python -m examples.deep_research.main "your research question"
    ./venv/bin/python -m examples.deep_research.main --breadth 4 --budget 100000 "..."
"""

from __future__ import annotations

import argparse
import asyncio
import os
import time

import kitegen as kg
from examples.deep_research.search import choose_search
from kitegen.patterns import deep_research


def load_env(path: str = ".env") -> None:
    """Load KEY=VALUE lines from a dotenv file, without overriding real env."""
    if not os.path.exists(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())


def print_event(event: object, counters: dict) -> None:
    """Render one stream event; token events are counted, not printed."""
    if isinstance(event, kg.NodeStart):
        print(f"\n> {event.path or event.node}")
    elif isinstance(event, kg.NodeEnd):
        print(f"[ok] {event.path or event.node}")
    elif isinstance(event, kg.NodeError):
        print(f"[x] {event.path or event.node}: {event.error}")
    elif isinstance(event, kg.ToolCallEvent):
        print(f"  [tool] {event.path or event.node} -> {event.tool}({event.arguments})")
    elif isinstance(event, kg.BudgetExceeded):
        print(f"  [budget] budget exceeded: {event.used}/{event.limit}")
    elif isinstance(event, kg.TokenEvent):
        key = event.path or event.node
        counters[key] = counters.get(key, 0) + 1
    elif isinstance(event, kg.Complete):
        print("\n-- run complete --")


def print_summary(final: dict, counters: dict, budget: kg.Budget, elapsed: float) -> None:
    print(f"\nelapsed: {elapsed:.1f}s")
    for node, count in sorted(counters.items()):
        print(f"  tokens streamed: {count:5d}  {node}")
    print(f"budget used: {budget.used} / {budget.tokens} (remaining {budget.remaining})")
    print(f"depth: {final.get('depth')}, findings: {len(final.get('findings', []))}")
    if final.get("budget_exceeded"):
        print("[!] run stopped early: budget exceeded")
    for finding in final.get("findings", []):
        for source in finding.get("sources", []):
            print(f"  [{source['id']}] {source['title']} -- {source['url']}")
    print("\n-- report --")
    print(final.get("report", "(no report)"))


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", help="the research question")
    parser.add_argument("--max-depth", type=int, default=2, help="research rounds (default 2)")
    parser.add_argument("--breadth", type=int, default=2, help="parallel searches (default 2)")
    parser.add_argument("--budget", type=int, default=30_000, help="token budget (default 30000)")
    parser.add_argument(
        "--search",
        choices=["auto", "wikipedia", "tavily"],
        default="auto",
        help="search backend (default: auto -- tavily when TAVILY_API_KEY is set)",
    )
    args = parser.parse_args()

    load_env()
    search_tool = choose_search(args.search)
    print(f"model={os.environ.get('LLM_MODEL', 'gpt-4o')} search={search_tool.name}")
    print(f"question: {args.question!r}  budget: {args.budget} tokens")

    dr = deep_research(
        llm=kg.OpenAIAdapter(),
        search_tool=search_tool,
        max_depth=args.max_depth,
        breadth=args.breadth,
    )

    budget = kg.Budget(tokens=args.budget)
    counters: dict = {}
    final: dict = {}
    started = time.time()
    async for event in dr.stream({"input": args.question}, budget=budget):
        if isinstance(event, dict):
            final = event
        else:
            print_event(event, counters)
    print_summary(final, counters, budget, time.time() - started)


if __name__ == "__main__":
    asyncio.run(main())
