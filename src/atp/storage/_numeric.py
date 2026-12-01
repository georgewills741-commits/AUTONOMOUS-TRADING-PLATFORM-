"""Amounts in PostgreSQL's `NUMERIC` columns (TEC-003, TEC-006; the Stage 2 plan's D6).

`NUMERIC` keeps a decimal value exactly, and gives it back as text, which the reader builds
again as an amount through its contract, so that a value no amount can be (a NaN, an infinity)
is refused when it is read. It writes a value without an exponent, so a value given with a
positive exponent comes back written out (1.5E+3 as 1500), and zero without a sign: equal
amounts, written otherwise.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Final

from atp.numeric import PRECISION

NUMERIC_LARGEST_SCALE: Final = 16_383
"""The most digits after the decimal point a PostgreSQL `NUMERIC` value holds."""


def numeric_holds(value: Decimal) -> bool:
    """Whether a `NUMERIC` column holds the amount `value` and gives it back, as text, as an
    amount equal to it: its exponent is at least -16,383, and written without an exponent, as
    PostgreSQL gives a `NUMERIC` back, it has at most `PRECISION` significant digits. (1.5E+3
    comes back as 1500, and -0 as 0: equal amounts, written otherwise.)"""
    _sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):
        return False
    return (
        exponent >= -NUMERIC_LARGEST_SCALE
        and len(digits) + max(exponent, 0) <= PRECISION
    )
