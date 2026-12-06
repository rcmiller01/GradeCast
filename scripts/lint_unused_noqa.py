#!/usr/bin/env python3
"""Fail on a `# noqa` that suppresses nothing (ruff RUF100), and on a bare `# noqa`.

Ruff can only tell that a `# noqa: CODE` is unused when CODE's rule is enabled. This enables exactly
the codes some `# noqa` names, keeps only the RUF100 findings and ignores the rest, so the rules
themselves stay off. Run from anywhere; ruff must be the pinned version (another version may judge a
noqa differently), from PATH or the RUFF environment variable:

    pip install ruff==0.17.6 && python scripts/lint_unused_noqa.py
    RUFF="uvx ruff@0.17.6" python scripts/lint_unused_noqa.py

Exit 0: clean. Exit 1: stale or bare noqa, listed. Exit 2: ruff missing or not the pinned version.
Tests: tests/test_lint_unused_noqa.py.
"""

import io
import json
import os
import re
import shlex
import subprocess
import sys
import tokenize
from pathlib import Path

RUFF_VERSION = "0.17.6"
ROOT = Path(__file__).resolve().parents[1]
CHECKED = [ROOT / "impressable-node" / "app", ROOT / "impressable-node" / "scripts"]
NOQA = re.compile(r"#\s*noqa\b(?P<colon>\s*:\s*(?P<codes>[A-Z]+[0-9]+(?:\s*,\s*[A-Z]+[0-9]+)*))?", re.IGNORECASE)


def noqa_codes(folders) -> tuple[set, list]:
    """Codes named by `# noqa:` comments under ``folders``, and where a bare `# noqa` sits."""
    codes, bare = set(), []
    for folder in folders:
        for path in sorted(Path(folder).rglob("*.py")):
            source = path.read_text(encoding="utf-8", errors="replace")
            try:
                tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
            except (tokenize.TokenError, SyntaxError):
                continue
            for token in tokens:
                if token.type != tokenize.COMMENT:
                    continue
                match = NOQA.search(token.string)
                if not match:
                    continue
                if match.group("codes"):
                    codes.update(code.strip().upper() for code in match.group("codes").split(","))
                else:
                    bare.append(f"{path}:{token.start[0]}")
    return codes, bare


def _shown(path: Path, root: Path) -> Path:
    return path.relative_to(root) if path.is_relative_to(root) else path


def unused_noqa(report: str, root: Path) -> list:
    """RUF100 findings from ruff's JSON output, as ``path:line: message``."""
    return sorted(f"{_shown(Path(item['filename']), root)}:{item['location']['row']}: {item['message']}"
                  for item in json.loads(report or "[]") if item.get("code") == "RUF100")


def main() -> int:
    ruff = shlex.split(os.environ.get("RUFF", "ruff"))
    install = f"install it with `pip install ruff=={RUFF_VERSION}` or set RUFF=\"uvx ruff@{RUFF_VERSION}\""
    try:
        version = subprocess.run([*ruff, "--version"], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        print(f"lint_unused_noqa: ruff not found; {install}", file=sys.stderr)
        return 2
    if version != f"ruff {RUFF_VERSION}":
        print(f"lint_unused_noqa: found {version!r}, need ruff {RUFF_VERSION}; {install}", file=sys.stderr)
        return 2

    codes, bare = noqa_codes(CHECKED)
    report = subprocess.run(
        [*ruff, "check", *map(str, CHECKED), "--isolated", "--no-cache", "--exit-zero", "--output-format", "json",
         "--select", ",".join(["RUF100", *sorted(codes)])],
        capture_output=True, text=True, check=True).stdout
    problems = unused_noqa(report, ROOT)
    for entry in bare:
        path, line = entry.rsplit(":", 1)
        problems.append(f"{_shown(Path(path), ROOT)}:{line}: bare `# noqa`; name the code it suppresses")
    if problems:
        print("These # noqa comments suppress nothing (drop the code, or the comment), or name no code:")
        print("\n".join(problems))
        return 1
    print(f"lint_unused_noqa: {len(codes)} noqa codes checked with ruff {RUFF_VERSION}, none stale")
    return 0


if __name__ == "__main__":
    sys.exit(main())
