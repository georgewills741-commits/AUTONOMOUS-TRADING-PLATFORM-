"""SYS-02 Market-Data Infrastructure: the canonical market-data contracts and evidence identifiers.

Requirements: ARCH-025, EXA-013, MKD-001, MKD-003, MKD-004, MKD-005, MKD-006, MKD-007, MKD-008,
MKD-009, MKD-010, MKD-011, MKD-012, MKD-013, HLT-014, TEC-006, TEC-012. The contracts are the
canonical objects adapters (SYS-01, `atp.exchange`) translate venue data into (EXA-013), defined
before the adapters (ARCH-025); each item carries an evidence identifier (MKD-005), its lineage (MKD-010),
and its event and receipt times, kept exact to the venue's resolution (HLT-014). The conventions
the contracts follow are in docs/architecture/contracts.md.

Validation, deduplication, ordering, quality scoring, and quarantine are this system's work,
done once (MKD-011): `MarketDataValidator` checks each item under the limits of
`ValidationLimits` and returns it as `Validated`, the only form in which consumers accept market
data, or holds it back with a `QuarantineRecord` (MKD-008, MKD-009, MKD-013; the Stage 2 plan's
U5 and D3).

Storage and retention are this system's too (MKD-007, TEC-012; the Stage 2 plan's U6 and D6):
its tables and migrations (`MARKET_DATA_TABLES`, `market_data_migrations`), applied by
`atp.storage`; `MarketDataWriter`, which writes each record off the hot path and records what it
does not write as a `DataGap`; the readers, which give stored records back only through their
contracts; and `retain`, which after V-18 archives the OHLCV, trade, and order-book snapshot
tables to verified Parquet files, read back with `read_archive`, and drops each day it has
archived, and the other tables' days.
"""

from atp.contracts import VENUE_PATTERN, InstrumentType
from atp.marketdata._archive import (
    ARCHIVE_FORM,
    DAY_NS,
    RETENTION_DAYS,
    ArchiveRefused,
    RetentionResult,
    read_archive,
    retain,
)
from atp.marketdata._contracts import (
    ASSET_PATTERN,
    EVIDENCE_ID_PATTERN,
    VERSION_PATTERN,
    BookLevel,
    BookSnapshot,
    BookUpdate,
    DataGap,
    Freshness,
    FundingRate,
    GapCause,
    Lineage,
    MarketMetadata,
    MarketRef,
    MarketStatus,
    OhlcvBar,
    QualityAssessment,
    QuarantineCause,
    QuarantineRecord,
    RecordKind,
    Stream,
    TakerSide,
    Ticker,
    TimeResolution,
    Trade,
    UnavailableCause,
    UntranslatableCause,
    UntranslatableInput,
    VenueState,
    VenueStatus,
)
from atp.marketdata._evidence import EVIDENCE_FORM, evidence_id
from atp.marketdata._items import MarketItem, bar_end_ns, item_time_ns
from atp.marketdata._limits import StreamLimits, ValidationLimits
from atp.marketdata._quality import (
    QUALITY_RULE_VERSION,
    assess,
    freshness,
    quality_score,
)
from atp.marketdata._store import (
    MarketDataWriter,
    Stored,
    StoredQuarantine,
    read_gaps,
    read_items,
    read_quarantined,
    read_untranslatable,
)
from atp.marketdata._tables import TABLES as MARKET_DATA_TABLES
from atp.marketdata._tables import (
    Column,
    ColumnKind,
    StoredRowRefused,
    Table,
    market_data_migrations,
)
from atp.marketdata._validation import (
    VALIDATION_RULE_VERSION,
    MarketDataValidator,
    StreamFreshness,
    Validated,
    deduplicate,
    in_order,
)

__all__ = [
    "ARCHIVE_FORM",
    "ASSET_PATTERN",
    "DAY_NS",
    "EVIDENCE_FORM",
    "EVIDENCE_ID_PATTERN",
    "MARKET_DATA_TABLES",
    "QUALITY_RULE_VERSION",
    "RETENTION_DAYS",
    "VALIDATION_RULE_VERSION",
    "VENUE_PATTERN",
    "VERSION_PATTERN",
    "ArchiveRefused",
    "BookLevel",
    "BookSnapshot",
    "BookUpdate",
    "Column",
    "ColumnKind",
    "DataGap",
    "Freshness",
    "FundingRate",
    "GapCause",
    "InstrumentType",
    "Lineage",
    "MarketDataValidator",
    "MarketDataWriter",
    "MarketItem",
    "MarketMetadata",
    "MarketRef",
    "MarketStatus",
    "OhlcvBar",
    "QualityAssessment",
    "QuarantineCause",
    "QuarantineRecord",
    "RecordKind",
    "RetentionResult",
    "Stored",
    "StoredQuarantine",
    "StoredRowRefused",
    "Stream",
    "StreamFreshness",
    "StreamLimits",
    "Table",
    "TakerSide",
    "Ticker",
    "TimeResolution",
    "Trade",
    "UnavailableCause",
    "UntranslatableCause",
    "UntranslatableInput",
    "Validated",
    "ValidationLimits",
    "VenueState",
    "VenueStatus",
    "assess",
    "bar_end_ns",
    "deduplicate",
    "evidence_id",
    "freshness",
    "in_order",
    "item_time_ns",
    "market_data_migrations",
    "quality_score",
    "read_archive",
    "read_gaps",
    "read_items",
    "read_quarantined",
    "read_untranslatable",
    "retain",
]
