"""Parity guards: mobile/wire_contract_v1.md must match the live OpenAPI spec.

Test A: every endpoint line in the doc exists verbatim (path + method) in the
live spec. Test B: every mobile-relevant live path appears somewhere in the
doc. Test C: field-presence pins keep new response fields documented.
Test D (alpha plan M4.5): every route the Android app declares (its Retrofit
@GET/@POST/@PUT/@DELETE/@PATCH annotations) is an endpoint line of the doc's
"Routes the Android app calls" section, and that section names nothing else.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DOC_PATH = REPO_ROOT.parent / "mobile" / "wire_contract_v1.md"
ANDROID_SOURCES = REPO_ROOT.parent / "mobile" / "android" / "app" / "src" / "main" / "java"
ANDROID_SECTION = "## Routes the Android app calls"

MOBILE_PATH_FILTERS = (
    "grading-pipeline",
    "quality",
    "slot-plans",
    "guide-strings",
    "premium/jobs",
    "premium/uploads",
)


def _doc_text() -> str:
    return DOC_PATH.read_text(encoding="utf-8")


def _spec() -> dict:
    from app.main import app

    return app.openapi()


def _relevant_paths(spec: dict) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for path, item in spec["paths"].items():
        if not any(f in path for f in MOBILE_PATH_FILTERS):
            continue
        methods = {
            m.upper()
            for m in item
            if m.upper() in {"GET", "POST", "PUT", "DELETE", "PATCH"}
        }
        if methods:
            out[path] = methods
    return out


def _doc_endpoint_lines(doc: str) -> dict[str, set[str]]:
    """Exact METHOD + path endpoint lines (no substring matching)."""
    pattern = re.compile(r"^(GET|POST|PUT|DELETE|PATCH) (\S+)", re.MULTILINE)
    out: dict[str, set[str]] = {}
    for m in pattern.finditer(doc):
        out.setdefault(m.group(2), set()).add(m.group(1))
    return out


def test_doc_endpoint_lines_exist_in_openapi():
    doc = _doc_text()
    spec = _spec()
    lines = _doc_endpoint_lines(doc)
    assert lines, "no endpoint lines found in wire contract doc"
    missing = []
    for path, methods in lines.items():
        item = spec.get("paths", {}).get(path, {})
        spec_methods = {x.upper() for x in item}
        if item is None or not methods.issubset(spec_methods):
            missing.append(f"{sorted(methods)} {path}")
    assert not missing, f"documented endpoints absent from OpenAPI spec: {missing}"


def test_all_mobile_relevant_openapi_paths_appear_as_endpoint_lines():
    """Test B (audit fix): exact endpoint-line match, no substring overmatch."""
    doc_lines = _doc_endpoint_lines(_doc_text())
    absent = []
    for path, methods in _relevant_paths(_spec()).items():
        if path not in doc_lines or not methods.issubset(doc_lines[path]):
            absent.append(path)
    assert not absent, f"live mobile-relevant paths missing from doc endpoint lines: {absent}"


def _resolve_schema(spec: dict, ref: dict) -> dict:
    """Deref a single level of $ref into components/schemas."""
    if "$ref" in ref:
        path = ref["$ref"].removeprefix("#/components/schemas/")
        ref = spec["components"]["schemas"].get(path, {})
    return ref


def test_doc_pins_required_response_fields():
    """Test C (audit fix, round 2): typed pins must fail when schema vanishes.

    TYPED_PINS bind to a concrete OpenAPI component; if the response model
    or its schema is removed from the spec, this test FAILS rather than
    silently skipping (gpt P2: None conflated free-form with missing).
    FREE_FORM_PINS name fields on endpoints that legitimately return
    untyped JSON; those pins verify doc-text presence only.
    """
    spec = _spec()
    typed_pins = {
        "effective_plan": ("post", "/grading-pipeline/upload"),
        "intake_classification_blocked": ("post", "/grading-pipeline/upload"),
        "plan_switch_reason": ("get", "/grading-pipeline/session/{comic_id}"),
        "plan_switched_at": ("get", "/grading-pipeline/session/{comic_id}"),
        "slot_plan": ("get", "/grading-pipeline/session/{comic_id}"),
    }
    free_form_pins = {
        "guide": ("get", "/grading-pipeline/slot-plans/{name}"),
        "catalog_version": ("get", "/grading-pipeline/guide-strings"),
        "policy_version": ("get", "/quality/thresholds"),
    }
    absent = []
    for field, (method, path) in typed_pins.items():
        op = spec["paths"].get(path, {}).get(method)
        assert op is not None, f"{method.upper()} {path} vanished from spec"
        schema = op.get("responses", {}).get("200", {}).get("content", {}) \
            .get("application/json", {}).get("schema")
        assert schema is not None, (
            f"{method.upper()} {path} has no 200 application/json schema; "
            f"cannot pin field '{field}'"
        )
        resolved = _resolve_schema(spec, schema)
        props = resolved.get("properties") or {}
        if field not in props:
            absent.append(f"{field} not in {method.upper()} {path} schema")
    assert not absent, f"typed field pins missing from live schemas: {absent}"

    doc = _doc_text()
    all_pins = {**typed_pins, **free_form_pins}
    missing_doc = [f for f in all_pins if f not in doc]
    assert not missing_doc, f"field pins no longer documented: {missing_doc}"


_RETROFIT_ROUTE = re.compile(r'@(GET|POST|PUT|DELETE|PATCH)\(\s*"([^"]+)"\s*\)')


def _shape(path: str) -> str:
    """A path with its parameter names dropped, so `{job_id}` and `{id}` compare equal."""
    return re.sub(r"\{[^}]+\}", "{}", path)


def _android_routes() -> set[tuple[str, str]]:
    """(METHOD, /path) for every Retrofit route declared in the Android app's main sources."""
    routes = set()
    for source in sorted(ANDROID_SOURCES.rglob("*.kt")):
        for match in _RETROFIT_ROUTE.finditer(source.read_text(encoding="utf-8")):
            routes.add((match.group(1), "/" + match.group(2).lstrip("/")))
    return routes


def _android_section_lines() -> set[tuple[str, str]]:
    doc = _doc_text()
    start = doc.find(ANDROID_SECTION)
    assert start >= 0, f"wire contract has no '{ANDROID_SECTION}' section"
    following = doc.find("\n## ", start + len(ANDROID_SECTION))
    section = doc[start: following if following >= 0 else len(doc)]
    return {
        (method, path)
        for path, methods in _doc_endpoint_lines(section).items()
        for method in methods
    }


def test_every_route_the_android_app_declares_is_in_its_section_of_the_doc():
    """Test D: the doc lists the routes the Android app really calls (alpha plan M4.5)."""
    declared = _android_routes()
    assert len(declared) >= 30, f"found only {len(declared)} Retrofit routes under {ANDROID_SOURCES}"
    listed = {(method, _shape(path)) for method, path in _android_section_lines()}
    missing = sorted(f"{method} {path}" for method, path in declared if (method, _shape(path)) not in listed)
    assert not missing, f"Android routes missing from '{ANDROID_SECTION}': {missing}"


def test_the_android_section_names_only_routes_the_app_declares():
    declared = {(method, _shape(path)) for method, path in _android_routes()}
    extra = sorted(
        f"{method} {path}" for method, path in _android_section_lines() if (method, _shape(path)) not in declared
    )
    assert not extra, f"'{ANDROID_SECTION}' lists routes the Android app does not declare: {extra}"
