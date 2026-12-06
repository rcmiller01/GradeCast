"""Number checks that do not take a bool.

bool is a subclass of int: isinstance(True, int) and isinstance(True, (int, float)) both hold, and
True then reads as 1. A JSON ``true`` in a config file, a request or a stored snapshot passes such a
check. tests/test_strict_number_checks.py fails on any isinstance(..., int) in app/ that does not
rule out bool, and points here.
"""

import math
from typing import Any, TypeGuard


def is_strict_int(value: Any) -> TypeGuard[int]:
    """An int, not a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_strict_number(value: Any) -> TypeGuard[int | float]:
    """A finite int or float, not a bool, NaN or infinity."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
