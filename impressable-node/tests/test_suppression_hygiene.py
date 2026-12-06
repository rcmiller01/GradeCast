"""Lint suppressions in app/ say something true, and the bug one of them hid stays fixed.

Nothing runs ruff or mypy on app/, so a ``# noqa`` or ``# type: ignore`` is never checked. One
stale ``# type: ignore[name-defined]`` sat on apply_vignette, whose mask started all zero: every
augmented image came out black (gardening report, 2026-12-05). These checks need no linter:
a ``# noqa: BLE001`` (blind except) sits on an except that really is blind, and no
``# type: ignore[name-defined]`` is left; a name used only in annotations is imported under
``if TYPE_CHECKING:``.
"""

import ast
import io
import re
import tokenize
from pathlib import Path

from PIL import Image

APP = Path(__file__).resolve().parents[1] / "app"


def _comments(source: str):
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            yield token.start[0], token.string


def _blind_excepts(tree: ast.AST) -> set:
    """Lines of except clauses that catch everything: bare, Exception or BaseException."""
    lines = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            caught = set() if node.type is None else {n.id for n in ast.walk(node.type) if isinstance(n, ast.Name)}
            if node.type is None or caught & {"Exception", "BaseException"}:
                lines.add(node.lineno)
    return lines


def test_a_blind_except_suppression_sits_on_a_blind_except():
    wrong = []
    for path in sorted(APP.rglob("*.py")):
        source = path.read_text()
        blind = _blind_excepts(ast.parse(source))
        for line, comment in _comments(source):
            if re.search(r"noqa:[^#]*\bBLE001\b", comment) and line not in blind:
                wrong.append(f"{path.relative_to(APP.parent)}:{line}")
    assert not wrong, ("# noqa: BLE001 on an except that catches named exceptions only; drop the suppression:\n"
                       + "\n".join(wrong))


def test_no_name_defined_type_ignore_is_left():
    found = [f"{path.relative_to(APP.parent)}:{line}"
             for path in sorted(APP.rglob("*.py"))
             for line, comment in _comments(path.read_text())
             if re.search(r"type:\s*ignore\[[^\]]*name-defined", comment)]
    assert not found, ("# type: ignore[name-defined]: import the name, or import it under `if TYPE_CHECKING:` "
                       "when it is only used in annotations:\n" + "\n".join(found))


def test_a_vignette_darkens_the_edges_and_keeps_the_centre():
    from app.core.image_preprocess import apply_vignette

    image = Image.new("RGB", (101, 101), (200, 200, 200))
    assert apply_vignette(image, intensity=0) is image
    out = apply_vignette(image, intensity=0.15)
    assert out.size == image.size
    centre, corner = out.getpixel((50, 50)), out.getpixel((0, 0))
    assert all(abs(channel - 200) <= 2 for channel in centre), centre
    assert all(abs(channel - 170) <= 3 for channel in corner), corner     # 15% darker at the edge
    assert all(abs(channel - 200) <= 2 for channel in apply_vignette(image, intensity=0.5).getpixel((50, 50)))
