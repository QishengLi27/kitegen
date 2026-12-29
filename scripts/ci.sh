#!/usr/bin/env bash
# Local replica of .github/workflows/ci.yml -- run before every push.
# Usage: ./scripts/ci.sh
set -euo pipefail
cd "$(dirname "$0")/.."

VENV=./venv/bin

echo "== 1/6 ruff (lint + format) =="
"$VENV/ruff" check src tests examples
"$VENV/ruff" format --check src tests examples

echo "== 2/6 ASCII-only Python source =="
"$VENV/python" -c "
import pathlib, sys
bad = [str(p) for base in ('src', 'tests', 'examples')
       for p in pathlib.Path(base).rglob('*.py')
       if not p.read_text(encoding='utf-8').isascii()]
sys.exit('non-ASCII in: ' + ', '.join(bad) if bad else 0)
"

echo "== 3/6 mypy =="
"$VENV/mypy" src/kitegen

echo "== 4/6 wall-clock injection check =="
"$VENV/python" scripts/check_wall_clock.py

echo "== 5/6 tests (TZ=UTC, matching CI runners) =="
TZ=UTC "$VENV/pytest" --cov=src/kitegen --cov-report=term-missing

echo "== 6/6 kernel coverage gate (>= 80%) =="
"$VENV/coverage" report \
  --include="src/kitegen/core.py,src/kitegen/graph.py,src/kitegen/_runner.py,src/kitegen/agent.py,src/kitegen/tool.py" \
  --fail-under=80

echo "All local CI gates passed."
