import json

import pytest

from app.services.visual_triage_head import (
    TRIAGE_HEAD_SCHEMA,
    binomial_miss_upper_95,
    load_validated_head,
    triage_decision,
    view_group,
)


def test_exact_miss_bound_requires_sufficient_human_positives():
    assert binomial_miss_upper_95(0, 0) == 1.0
    assert binomial_miss_upper_95(0, 100) > .01
    assert binomial_miss_upper_95(0, 300) < .01


def test_unsupported_and_missing_embedding_abstain():
    artifact = {"schema_version": TRIAGE_HEAD_SCHEMA, "cells": {}}
    assert triage_decision(artifact, family="tear_chip", view="front_angled", features=[0])["action"] == "uncertain"
    assert view_group("front_angled") == "angled"
    assert view_group("unknown") == "unsupported"


def test_validated_cell_can_defer_but_invalid_input_fails_open(tmp_path):
    cell = {
        "promoted": True, "human_holdout_sha256": "a" * 64,
        "miss_upper_95": .005, "severe_or_high_impact_misses": 0,
        "canary_report_sha256": "b" * 64,
        "canary_p90_seconds": 900, "canary_miss_upper_95": .005,
        "feature_mean": [0.0], "feature_scale": [1.0], "weights": [1.0],
        "intercept": 0.0, "defer_below_probability": .5,
    }
    artifact = {"schema_version": TRIAGE_HEAD_SCHEMA, "backbone_revision": "rev-1",
                "cells": {"tear_chip/front_flat": cell}}
    path = tmp_path / "head.json"
    path.write_text(json.dumps(artifact))
    loaded = load_validated_head(path)
    assert loaded is not None
    assert triage_decision(loaded, family="tear_chip", view="front_flat", features=[-2])["action"] == "defer"
    assert triage_decision(loaded, family="tear_chip", view="front_flat", features=[2])["action"] == "forward"
    assert triage_decision(loaded, family="tear_chip", view="front_flat", features=[float("nan")])["action"] == "uncertain"
    assert triage_decision(loaded, family="tear_chip", view="front_flat", features=None)["action"] == "uncertain"
    artifact["cells"]["tear_chip/front_flat"]["miss_upper_95"] = .02
    path.write_text(json.dumps(artifact))
    assert load_validated_head(path) is None
