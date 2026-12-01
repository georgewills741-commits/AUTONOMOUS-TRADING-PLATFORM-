"""The names the settings and the market-data contracts share: a venue's identifier, and the
instrument types of PLT-011.

They are kept in the kernel so that `atp.config` reads them without importing a system's module,
and `atp.storage`, which reads `atp.config`, can serve `atp.marketdata` without an import cycle
(the Stage 2 plan's U6; Gate 3's J-08 at checkpoint A). `atp.marketdata` gives them under the
same names.
"""

from __future__ import annotations

import enum
from typing import Final

VENUE_PATTERN: Final = r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$"
"""A venue's identifier: lowercase letters and digits, in parts joined by hyphens."""


class InstrumentType(enum.Enum):
    """An instrument type of PLT-011."""

    SPOT = "spot"
    PERPETUAL = "perpetual"
    MARGIN = "margin"
