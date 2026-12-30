"""Ban direct wall-clock reads outside declared composition-root seams.

Calendar logic must receive the time via injection -- paper.py's
``now or datetime.now()`` parameters and the paper engine's
``_TradeContext(today=..., tradable=...)`` are the model. Direct calls
elsewhere re-create the timezone flake class that made CI green or red
depending on the hour it ran. Adding a seam to the allowlist is a
deliberate act: the file owns the clock for everyone else.

Usage: ./venv/bin/python scripts/check_wall_clock.py
"""

from __future__ import annotations

import pathlib
import sys

ALLOWLIST = {
    "examples/stock_assistant/paper.py",
    "examples/stock_assistant/paper_engine.py",
    "examples/stock_assistant/paper_approvals.py",
    "examples/stock_assistant/cache.py",
    "examples/stock_assistant/monitor.py",
}
PATTERNS = ("date.today()", "datetime.now(")
SCAN_ROOTS = ("src", "examples")


def main() -> int:
    """Scan production code; fail listing every non-allowlisted match."""
    violations: list[str] = []
    for root in SCAN_ROOTS:
        for path in sorted(pathlib.Path(root).rglob("*.py")):
            rel = path.as_posix()
            if rel in ALLOWLIST:
                continue
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if any(pattern in line for pattern in PATTERNS):
                    violations.append(f"{rel}:{lineno}: {line.strip()}")
    for violation in violations:
        print(violation)
    if violations:
        print(f"\n{len(violations)} direct wall-clock read(s) outside the allowlist.")
        print("Inject the time instead, or add the file to ALLOWLIST in this script.")
        return 1
    print("wall-clock check: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
