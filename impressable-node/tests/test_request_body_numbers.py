"""No request body takes a JSON ``true`` as the number 1.

Pydantic v2 in lax mode turns ``true`` into 1 for an ``int`` field and 1.0 for a ``float`` field
(``{"a": true}`` validates as ``a=1``). Every number in a JSON request body is therefore declared
with ``IntNotBool`` / ``FloatNotBool`` from app/core/type_guards.py, which keep the lax reading of
everything else ("5", 5.0, numpy numbers) and refuse only a bool.

The walk starts from the app's routes, so a new route or a new field nested in an existing body is
checked without being listed. Multipart form bodies are skipped: form values arrive as text.
"""

import typing

import pytest
from fastapi import params
from fastapi.routing import APIRoute
from pydantic import BaseModel, ValidationError

from app.core import type_guards
from app.main import app


def _guarded(metadata) -> bool:
    return any(getattr(item, "func", None) is type_guards.refuse_bool for item in metadata)


def _loose_numbers(annotation, where: str, guarded: bool, models: list, found: list) -> None:
    """Record every int or float in ``annotation`` that is not wrapped in the bool refusal."""
    if typing.get_origin(annotation) is typing.Annotated:
        inner, *metadata = typing.get_args(annotation)
        _loose_numbers(inner, where, guarded or _guarded(metadata), models, found)
        return
    if annotation in (int, float):
        if not guarded:
            found.append(f"{where}: {annotation.__name__}")
        return
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        models.append(annotation)
        return
    for arg in typing.get_args(annotation):
        _loose_numbers(arg, where, False, models, found)


def _json_body_models() -> list:
    roots = []
    for route in app.routes:
        if isinstance(route, APIRoute) and route.body_field is not None:
            if isinstance(route.body_field.field_info, (params.Form, params.File)):
                continue
            roots.append(route.body_field.field_info.annotation)
    models, seen, found = [], set(), []
    for root in roots:
        _loose_numbers(root, "body", False, models, found)
    while models:
        model = models.pop()
        if model in seen:
            continue
        seen.add(model)
        for field in model.model_fields.values():
            _loose_numbers(field.annotation, "nested", False, models, found)
        yield model


def loose_number_fields() -> list:
    found = []
    for model in _json_body_models():
        for name, field in model.model_fields.items():
            nested: list = []
            _loose_numbers(field.annotation, f"{model.__module__}.{model.__qualname__}.{name}",
                           _guarded(field.metadata), nested, found)
    return sorted(found)


def test_every_route_with_a_json_body_is_walked():
    names = {model.__name__ for model in _json_body_models()}
    # Top-level bodies and models only reachable through another body.
    assert {"CollectionItemCreate", "AuditProposalUpsert", "ListingPricing"} <= names


def test_no_number_in_a_request_body_takes_true():
    found = loose_number_fields()
    assert not found, (
        "These request-body numbers take a JSON true as 1. Declare them IntNotBool / FloatNotBool "
        "(app/core/type_guards.py):\n" + "\n".join(found))


@pytest.mark.parametrize("model_path, field, good", [
    ("app.models.collection_models:CollectionItemCreate", "year", 1981),
    ("app.models.collection_models:OwnedDetailsCreate", "raw_grade", 9.4),
    ("app.models.audit:AuditProposalUpsert", "severity_band", 3),
])
def test_a_body_with_true_for_a_number_is_refused(model_path, field, good):
    import importlib

    module, name = model_path.split(":")
    model = getattr(importlib.import_module(module), name)
    adapter_field = model.model_fields[field]
    from pydantic import TypeAdapter

    adapter = TypeAdapter(typing.Annotated[adapter_field.annotation, adapter_field])
    assert adapter.validate_python(good) == good
    assert adapter.validate_python(str(good)) == good          # the lax reading of text stays
    with pytest.raises(ValidationError, match="not a number"):
        adapter.validate_python(True)
