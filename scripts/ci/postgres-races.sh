#!/usr/bin/env bash
# Run from impressable-node inside a throwaway pg_virtualenv cluster.
set -euo pipefail
case "${PGHOST:?private cluster required}" in
    localhost|127.0.0.1) ;;
    *) echo "PostgreSQL must be on loopback" >&2; exit 1 ;;
esac
: "${PGPORT:?private cluster port required}"
createdb hosted_limits_test_ci
createdb two_account_test_ci
export HOSTED_LIMITS_TEST_DATABASE_URL="postgresql://${PGHOST}:${PGPORT}/hosted_limits_test_ci"
export TWO_ACCOUNT_TEST_DATABASE_URL="postgresql://${PGHOST}:${PGPORT}/two_account_test_ci"

report=$(mktemp)
trap 'rm -f "$report"' EXIT
python -m pytest -q --junitxml="$report" tests/test_hosted_limits_postgres.py \
    tests/test_market_values.py::test_overlapping_startup_and_scheduled_refresh_fetch_each_comic_once
python - "$report" <<'PY'
import sys
import xml.etree.ElementTree as ET

cases = ET.parse(sys.argv[1]).findall(".//testcase")
hosted = [c for c in cases if c.get("classname", "").endswith(".test_hosted_limits_postgres")]
pricing = [c for c in cases if c.get("name") == "test_overlapping_startup_and_scheduled_refresh_fetch_each_comic_once"]
if len(hosted) < 10 or len(pricing) != 1 or any(c.find("skipped") is not None for c in cases):
    sys.exit("Required PostgreSQL coverage is incomplete")
print(f"PostgreSQL passed: {len(hosted)} hosted-limit cases and {len(pricing)} pricing race.")
PY
