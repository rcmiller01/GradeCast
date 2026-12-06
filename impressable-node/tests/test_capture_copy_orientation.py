"""Capture copy must match the backend's orientation spec.

Spec (where the spine sits on the book as photographed, per the backend):
- front_flat: LEFT  (_FLAT_SPINE_EDGE, app/services/harness_pipeline.py; judge
  "Cover side: front (spine is on the LEFT edge)", app/harness/agents.py, lanes.py)
- back_flat:  RIGHT (_FLAT_SPINE_EDGE; judge "Cover side: back (spine is on the RIGHT edge)")
- front_angled / back_angled: the judge prompt uses the same LEFT / RIGHT by cover side;
  the angled frame itself is projected into the flat one, so copy may also say where
  the camera stands ("nearest you"), but any left/right it names must match.
- centerfold: no spine side.

Fails if any flat-slot copy says "sideways" or names a spine side that differs from the
spec, on the served strings (guide_strings.json), the Android app copy or the PWA copy.
CAPTURE_COPY_ROOT points at another checkout to run the same check on its files.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(os.environ.get("CAPTURE_COPY_ROOT") or Path(__file__).resolve().parents[2])
SPEC = {"front_flat": "left", "back_flat": "right", "front_angled": "left", "back_angled": "right"}
FLAT = ("front_flat", "back_flat")
SIDE = re.compile(
    r"spine\s+(?:is\s+)?(?:on|along)\s+the\s+(?:long\s+)?(left|right|top|bottom)\b"
    r"|(left|right|top|bottom)\s+spine\s+edge"
    r"|spine\s+on\s+the\s+(left|right)",
    re.IGNORECASE,
)


def named_sides(text: str) -> set[str]:
    return {next(g for g in m.groups() if g).lower() for m in SIDE.finditer(text)}


def served_copy() -> dict[str, str]:
    strings = json.loads((ROOT / "impressable-node/app/config/guide_strings.json").read_text())["strings"]
    return {slot: " ".join(str(v) for v in strings.get(f"guide.{slot}", {}).values())
            for slot in (*FLAT, "front_angled", "back_angled")}


def android_copy() -> dict[str, str]:
    base = ROOT / "mobile/android/app/src/main/java/com/comicgrader/app/ui/capture"
    text = "\n".join(p.read_text() for p in (base / "StockCaptureView.kt", base / "UprightGuide.kt") if p.exists())
    for name, value in re.findall(r'const val (\w+) = "([^"]*)"', text):  # expand "$NAME" templates
        text = text.replace("$" + name, value)
    found: dict[str, list[str]] = {}
    for m in re.finditer(r'"back_flat"\W{0,60}?"([^"]{20,})"', text):
        found.setdefault("back_flat", []).append(m.group(1))
    for m in re.finditer(r'"back_flat"\W{0,60}?"[^"]{20,}"\s*else(?:\s*->)?\s*"([^"]{20,})"', text):
        found.setdefault("front_flat", []).append(m.group(1))
    for m in re.finditer(r'else\s*->\s*"([^"]{20,}SPINE[^"]*)"', text):
        found.setdefault("front_flat", []).append(m.group(1))
    for m in re.finditer(r'Archetype\.ANGLED\s*->\s*"([^"]{20,})"', text):
        found.setdefault("front_angled", []).append(m.group(1))
        found.setdefault("back_angled", []).append(m.group(1))
    return {slot: " | ".join(dict.fromkeys(texts)) for slot, texts in found.items()}


def pwa_copy() -> dict[str, str]:
    text = (ROOT / "impressable-pwa/src/routes/CollectorUploadPage.tsx").read_text()
    return {slot: m.group(1) for slot in SPEC for m in [re.search(rf"\b{slot}:\s*'([^']*)'", text)] if m}


CLIENTS = {"served": served_copy, "android": android_copy, "pwa": pwa_copy}


@pytest.mark.parametrize("client", sorted(CLIENTS))
def test_copy_is_found_for_every_flat_slot(client):
    copy = CLIENTS[client]()
    assert set(FLAT) <= set(copy), f"{client}: could not read flat copy, found {sorted(copy)}"


@pytest.mark.parametrize("client", sorted(CLIENTS))
def test_flat_copy_never_says_sideways(client):
    copy = CLIENTS[client]()
    bad = {slot: copy[slot] for slot in FLAT if slot in copy and "sideways" in copy[slot].lower()}
    assert not bad, f"{client} flat copy says sideways: {bad}"


@pytest.mark.parametrize("client", sorted(CLIENTS))
def test_named_spine_sides_match_the_backend(client):
    copy = CLIENTS[client]()
    wrong = {}
    for slot, text in copy.items():
        sides = named_sides(text)
        allowed = {SPEC[slot]} | ({"bottom"} if slot not in FLAT else set())  # angled: camera side
        if sides - allowed:
            wrong[slot] = (sorted(sides), text)
    assert not wrong, f"{client} copy names a spine side the backend does not expect: {wrong}"
