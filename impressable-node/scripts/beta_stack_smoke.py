#!/usr/bin/env python
"""Smoke check for the MacBook-hosted beta stack."""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any, Dict

import requests


def _status_code(status: str) -> int:
    if status == "ok":
        return 0
    if status == "degraded":
        return 2
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--api-url",
        default=os.getenv("PUBLIC_API_URL", "http://localhost:5031"),
        help="Base URL for the FastAPI backend.",
    )
    args = parser.parse_args()

    url = args.api_url.rstrip("/") + "/health/readiness"
    try:
        response = requests.get(url, timeout=10)
        response.raise_for_status()
        payload: Dict[str, Any] = response.json()
    except Exception as exc:  # noqa: BLE001
        print(f"beta stack smoke failed: {exc}", file=sys.stderr)
        return 1

    print(f"beta stack status: {payload.get('status', 'unknown')}")
    for check in payload.get("checks", []):
        name = check.get("name", "unknown")
        status = check.get("status", "unknown")
        detail = check.get("detail", "")
        print(f"- {name}: {status} {detail}".rstrip())

    return _status_code(str(payload.get("status", "unhealthy")))


if __name__ == "__main__":
    raise SystemExit(main())
