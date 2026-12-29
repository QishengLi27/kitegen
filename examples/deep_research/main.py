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
import uuid
from collections.abc import Callable
from typing import Any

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


def prompt_decision(payload: dict[str, Any], input_fn: Callable[[str], str] = input) -> dict:
    """Ask the human to approve, edit, or reject one HITL interrupt payload.

    ``input_fn`` is injectable so tests never touch stdin. Returns the
    resume dict for ``resume()``: ``{"approved": ...}`` plus an optional
    edited list under the payload's list key (``queries`` or ``steps``).
    """
    edit_key = next((k for k in ("queries", "steps") if k in payload), None)
    print(f"\n[hitl] approval required -- kind={payload.get('kind')}")
    for i, item in enumerate(payload.get(edit_key, []) if edit_key else [], 1):
        print(f"  {i}. {item}")
    while True:
        choice = input_fn("[a]pprove / [e]dit / [r]eject > ").strip().lower()
        if choice in ("a", "approve"):
            return {"approved": True}
        if choice in ("r", "reject"):
            return {"approved": False}
        if choice in ("e", "edit") and edit_key:
            edited = _read_edit(edit_key, input_fn)
            if edited:
                return {"approved": True, edit_key: edited}
        print("please enter a, e, or r")


def _read_edit(edit_key: str, input_fn: Callable[[str], str]) -> list[str]:
    """Read a ';'-separated replacement list from the reviewer."""
    raw = input_fn(f"new {edit_key}, separated by ';' > ")
    return [item.strip() for item in raw.split(";") if item.strip()]


async def run_with_approval(
    dr: Any,
    *,
    thread_id: str,
    question: str,
    budget: kg.Budget,
    counters: dict,
    checkpointer: kg.Checkpointer,
    input_fn: Callable[[str], str] = input,
) -> dict:
    """Stream the run; on every Interrupt, prompt and resume until done.

    Resumed runs stream events but no final state dict, so the completed
    state is backfilled from the checkpoint the runner saves at the end.
    """
    stream = dr.stream({"input": question}, thread_id=thread_id, budget=budget)
    while True:
        decision, final = None, {}
        async for event in stream:
            if isinstance(event, dict):
                final = event
            elif isinstance(event, kg.Interrupt):
                decision = prompt_decision(event.payload, input_fn)
            else:
                print_event(event, counters)
        if decision is None:
            return final or await checkpointer.load(thread_id) or {}
        stream = dr.resume_stream(decision, thread_id=thread_id)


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
    parser.add_argument(
        "--hitl",
        choices=["off", "plan"],
        default="off",
        help="human approval of each round's queries before searching (default off)",
    )
    args = parser.parse_args()

    load_env()
    search_tool = choose_search(args.search)
    print(f"model={os.environ.get('LLM_MODEL', 'gpt-4o')} search={search_tool.name}")
    print(f"question: {args.question!r}  budget: {args.budget} tokens")

    checkpointer = kg.MemorySaver() if args.hitl != "off" else None
    dr = deep_research(
        llm=kg.OpenAIAdapter(),
        search_tool=search_tool,
        max_depth=args.max_depth,
        breadth=args.breadth,
        hitl=args.hitl,
        checkpointer=checkpointer,
    )

    budget = kg.Budget(tokens=args.budget)
    counters: dict = {}
    started = time.time()
    if checkpointer is not None:
        final = await run_with_approval(
            dr,
            thread_id=uuid.uuid4().hex[:12],
            question=args.question,
            budget=budget,
            counters=counters,
            checkpointer=checkpointer,
        )
    else:
        final = {}
        async for event in dr.stream({"input": args.question}, budget=budget):
            if isinstance(event, dict):
                final = event
            else:
                print_event(event, counters)
    print_summary(final, counters, budget, time.time() - started)


if __name__ == "__main__":
    asyncio.run(main())
