#!/usr/bin/env python3
"""Regenerate app/src/main/java/com/comicgrader/app/ui/theme/SlabColors.kt from the design files.

    python3 mobile/android/tools/gen_slab_colors.py            # rewrite SlabColors.kt
    python3 mobile/android/tools/gen_slab_colors.py --check    # exit 1 if the file is out of date

DESIGN.md (dark values) and DESIGN.light.md (light values) at the repo root are the single source.
SlabNightParityTest reads the same two files, so a hand edit of either side fails the build's tests.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "mobile/android/app/src/main/java/com/comicgrader/app/ui/theme/SlabColors.kt"


def colors(path):
    front = path.read_text().split("---")[1]
    block = front.split("colors:")[1].split("typography:")[0]
    return list(re.findall(r'^\s{2}([a-z0-9-]+): "([^"]+)"', block, re.M))


def kt(value):
    value = value.strip()
    if value.startswith("#"):
        hex6 = value[1:].upper()
        assert len(hex6) == 6, value
        return f"Color(0xFF{hex6})"
    m = re.match(r"rgba\(([\d.]+),\s*([\d.]+),\s*([\d.]+),\s*([\d.]+)\)", value)
    assert m, f"unsupported colour {value}"
    r, g, b, a = m.groups()
    return f"Color(red = {int(float(r))}, green = {int(float(g))}, blue = {int(float(b))}, alpha = {round(float(a) * 255)})"


def camel(name):
    head, *rest = name.split("-")
    return head + "".join(p if p.isdigit() else p.capitalize() for p in rest)


def render():
    dark = colors(ROOT / "DESIGN.md")
    light = dict(colors(ROOT / "DESIGN.light.md"))
    names = [k for k, _ in dark]
    assert set(names) == set(light), "DESIGN.md and DESIGN.light.md must define the same tokens"
    out = ['''package com.comicgrader.app.ui.theme

import androidx.compose.runtime.Immutable
import androidx.compose.ui.graphics.Color

/*
 * GENERATED from DESIGN.md (dark) and DESIGN.light.md (light), "Slab Night", approved 2026-10-08.
 * Do not edit by hand: change the design files and regenerate. SlabNightParityTest reads the same
 * two files and fails if any value here differs (audit R1: one token source, no drift).
 */

/** Every Slab Night colour token. Same names in both themes; only the values swap. */
@Immutable
class SlabColors(
''']
    out += [f"    val {camel(k)}: Color,\n" for k in names]
    out.append(''') {
    /** Token values by their design-file names (kebab-case), for the parity test. */
    fun asMap(): Map<String, Color> = mapOf(
''')
    out += [f'        "{k}" to {camel(k)},\n' for k in names]
    out.append("    )\n}\n\n")
    for ident, label, file, values in (
        ("SlabNightDark", "dark", "DESIGN.md", dict(dark)),
        ("SlabNightLight", "light", "DESIGN.light.md", light),
    ):
        out.append(f"/** The {label} values (design file: {file}). */\nval {ident} = SlabColors(\n")
        out += [f"    {camel(k)} = {kt(values[k])},\n" for k in names]
        out.append(")\n\n")
    return "".join(out).rstrip() + "\n"


if __name__ == "__main__":
    text = render()
    if "--check" in sys.argv:
        sys.exit(0 if OUT.read_text() == text else 1)
    OUT.write_text(text)
    print(f"wrote {OUT.relative_to(ROOT)}")
