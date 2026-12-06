"""Number checks that do not take a bool.

bool is a subclass of int: isinstance(True, int) and isinstance(True, (int, float)) both hold, and
True then reads as 1. A JSON ``true`` in a config file, a request or a stored snapshot passes such a
check. tests/test_strict_number_checks.py fails on any isinstance(..., int) in app/ that does not
rule out bool, and points here.

Pydantic does the same in lax mode: an int field reads ``true`` as 1, a float field as 1.0. Request
body numbers are declared IntNotBool / FloatNotBool (tests/test_request_body_numbers.py).
"""

import math
from typing import Annotated, Any, TypeGuard

from pydantic import BeforeValidator


def is_strict_int(value: Any) -> TypeGuard[int]:
    """An int, not a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_strict_number(value: Any) -> TypeGuard[int | float]:
    """A finite int or float, not a bool, NaN or infinity."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def refuse_bool(value: Any) -> Any:
    """Pydantic before-validator: a bool is refused, anything else goes on to the number check."""
    if isinstance(value, bool):
        raise ValueError("a boolean is not a number")
    return value


# int and float as Pydantic reads them in lax mode ("5", 5.0, numpy numbers), except a bool.
IntNotBool = Annotated[int, BeforeValidator(refuse_bool)]
FloatNotBool = Annotated[float, BeforeValidator(refuse_bool)]
