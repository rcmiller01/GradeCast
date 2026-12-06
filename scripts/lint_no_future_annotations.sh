#!/bin/sh
#
# Lint: ensure `from __future__ import annotations` never appears in FastAPI route files.
#
# Usage:  ./scripts/lint_no_future_annotations.sh
# Returns: exit 0 if clean, exit 1 if violations found.
#
# This can be run in CI or locally. The same check is also in .git/hooks/pre-commit.
#

REPO_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
ROUTE_DIR="$REPO_ROOT/impressable-node/app/api"

if [ ! -d "$ROUTE_DIR" ]; then
    echo "Directory $ROUTE_DIR not found."
    exit 1
fi

FOUND=0
for f in "$ROUTE_DIR"/*.py; do
    if grep -qn 'from __future__ import annotations' "$f" 2>/dev/null; then
        LINE=$(grep -n 'from __future__ import annotations' "$f" | head -1 | cut -d: -f1)
        echo "VIOLATION: $f:$LINE — 'from __future__ import annotations'"
        FOUND=1
    fi
done

if [ "$FOUND" -eq 1 ]; then
    echo ""
    echo "FastAPI route files must NOT use 'from __future__ import annotations'."
    echo "It turns type hints into strings, breaking Pydantic validation at runtime."
    exit 1
fi

echo "OK — no forbidden imports in $ROUTE_DIR"
exit 0
