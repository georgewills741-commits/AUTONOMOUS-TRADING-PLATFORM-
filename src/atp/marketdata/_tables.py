"""SYS-02's tables: the contracts each holds, its columns, and how a record becomes a row and a
row becomes the record again (MKD-005, MKD-007, MKD-010; the Stage 2 plan's D5 and D6).

A row is built from the contracts' JSON forms, so an amount is written as its text into a
`NUMERIC` column (or a `NUMERIC[]` one, for a book's levels), and read back as text; and a row
is read back by validating that JSON form again with each contract's `from_json`, so a value no
contract accepts, such as a NaN in a `NUMERIC` column, is refused when it is read
(`StoredRowRefused`), never given out. Each item keeps its evidence identifier, its source, and
its times (MKD-005), its lineage (MKD-010), and, for a validated item, the quality assessment
made when it was validated and the version of the validation it passed. A quarantined item is
kept whole, as its contract's JSON, beside its quarantine record. Each table records the
contracts it holds, by identity and version, in the migration that creates it
(`atp.storage.require_table_contracts`).

Times are partitioned by receipt (a quarantined item's by its quarantine), in hypertables of
one day; the gap table is an ordinary table, kept permanently as the record of what is missing
(TEC-012's event history).
"""

from __future__ import annotations

import enum
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, cast

from psycopg import sql

from atp.contracts import Contract, ContractError
from atp.marketdata._contracts import (
    BookSnapshot,
    BookUpdate,
    DataGap,
    FundingRate,
    MarketMetadata,
    OhlcvBar,
    QualityAssessment,
    QuarantineRecord,
    Ticker,
    Trade,
    UntranslatableInput,
    VenueState,
)
from atp.marketdata._items import MarketItem
from atp.storage import Migration, load_migrations

type _Json = dict[str, object]


class ColumnKind(enum.Enum):
    """How a column holds its value: its SQL type, and how it is written and read."""

    TEXT = "text"
    BIGINT = "bigint"
    SMALLINT = "smallint"
    BOOLEAN = "boolean"
    AMOUNT = "amount"
    PRICES = "prices"
    QUANTITIES = "quantities"
    JSON = "json"

    @property
    def sql_type(self) -> str:
        """The column's SQL type."""
        return _SQL_TYPES[self]


_SQL_TYPES: Final = {
    ColumnKind.TEXT: "text",
    ColumnKind.BIGINT: "bigint",
    ColumnKind.SMALLINT: "smallint",
    ColumnKind.BOOLEAN: "boolean",
    ColumnKind.AMOUNT: "numeric",
    ColumnKind.PRICES: "numeric[]",
    ColumnKind.QUANTITIES: "numeric[]",
    ColumnKind.JSON: "json",
}


@dataclass(frozen=True, slots=True)
class Column:
    """A column: its name, its kind, where its value is in the row's document (a path of keys
    into the records' JSON forms), and whether it may be NULL."""

    name: str
    kind: ColumnKind
    path: tuple[str, ...]
    nullable: bool = False

    @property
    def select(self) -> sql.Composable:
        """The column as a select list reads it: an amount, a book's prices or quantities, and
        JSON as text."""
        name = sql.Identifier(self.name)
        if self.kind is ColumnKind.AMOUNT or self.kind is ColumnKind.JSON:
            return sql.SQL("{}::text").format(name)
        if self.kind is ColumnKind.PRICES or self.kind is ColumnKind.QUANTITIES:
            return sql.SQL("{}::text[]").format(name)
        return name

    @property
    def placeholder(self) -> sql.Composable:
        """The column's parameter in an insert, cast where the value is sent as text."""
        if self.kind is ColumnKind.AMOUNT:
            return sql.SQL("%s::numeric")
        if self.kind is ColumnKind.PRICES or self.kind is ColumnKind.QUANTITIES:
            return sql.SQL("%s::numeric[]")
        if self.kind is ColumnKind.JSON:
            return sql.SQL("%s::json")
        return sql.SQL("%s")


@dataclass(frozen=True, slots=True)
class Table:
    """A table of SYS-02: its name, the contracts it records, its columns, the column it is
    partitioned and retained by, its key, and whether it is archived after V-18 (TEC-012's
    OHLCV, trades, and order-book snapshots)."""

    name: str
    contracts: tuple[type[Contract], ...]
    columns: tuple[Column, ...]
    time_column: str
    key: tuple[str, ...]
    archived: bool
    hypertable: bool = True
    optional_objects: tuple[tuple[str, ...], ...] = ()
    """Paths of objects a record may give as null (a quarantine record's market, say): their
    columns are all NULL exactly then."""

    @property
    def identifier(self) -> sql.Identifier:
        """The table's name, quoted as SQL."""
        return sql.Identifier(self.name)

    def select_list(self) -> sql.Composed:
        """The columns, in order, as a select list reads them."""
        return sql.SQL(", ").join(column.select for column in self.columns)

    def insert(self) -> sql.Composed:
        """The insert of one row, which leaves a row already stored under the same key as it
        is, so that writing a row again stores it once."""
        return sql.SQL("INSERT INTO {} ({}) VALUES ({}) ON CONFLICT DO NOTHING").format(
            self.identifier,
            sql.SQL(", ").join(sql.Identifier(column.name) for column in self.columns),
            sql.SQL(", ").join(column.placeholder for column in self.columns),
        )

    def order(self) -> sql.Composed:
        """The order rows are read in: by time, then by key, text compared byte by byte."""
        return sql.SQL(", ").join(
            sql.SQL('{} COLLATE "C"').format(sql.Identifier(name))
            if self._column_kind(name) is ColumnKind.TEXT
            else sql.Identifier(name)
            for name in (self.time_column, *self.key)
        )

    def _column_kind(self, name: str) -> ColumnKind:
        (kind,) = [column.kind for column in self.columns if column.name == name]
        return kind


def _refuse_float(text: str) -> object:
    msg = "a record's JSON form holds no number with a fraction or an exponent"
    raise ValueError(msg)


def _refuse_constant(name: str) -> object:
    # NaN, Infinity, and -Infinity are not JSON, though Python's decoder accepts them.
    msg = "a record's JSON form holds no NaN or infinity"
    raise ValueError(msg)


def load_json(text: str) -> object:
    """A record's JSON form: its amounts are text and its other numbers whole, so a number with
    a fraction or an exponent, and NaN or an infinity, are refused (`ValueError`)."""
    return json.loads(text, parse_float=_refuse_float, parse_constant=_refuse_constant)


class StoredRowRefused(ValueError):
    """A stored row its contract refuses when it is read. The message names the table, and the
    contract's refusal as the contracts render one, never the stored value."""


def _get(document: _Json, path: tuple[str, ...]) -> object:
    value: object = document
    for key in path:
        if value is None:
            # Inside an object the record gives as null: each of its columns is NULL.
            return None
        value = cast("_Json", value)[key]
    return value


def _put(document: _Json, path: tuple[str, ...], value: object) -> None:
    *parents, last = path
    target = document
    for key in parents:
        target = cast("_Json", target.setdefault(key, {}))
    target[last] = value


def row_of(table: Table, document: _Json) -> tuple[object, ...]:
    """The row of `table` that holds `document`, the records' JSON forms."""
    row: list[object] = []
    for column in table.columns:
        value = _get(document, column.path)
        if column.kind is ColumnKind.PRICES:
            value = [
                cast("_Json", level)["price"] for level in cast("list[object]", value)
            ]
        elif column.kind is ColumnKind.QUANTITIES:
            value = [
                cast("_Json", level)["quantity"]
                for level in cast("list[object]", value)
            ]
        elif column.kind is ColumnKind.JSON:
            value = json.dumps(
                value, ensure_ascii=True, allow_nan=False, separators=(",", ":")
            )
        row.append(value)
    return tuple(row)


def document_of(table: Table, row: Sequence[object]) -> _Json:
    """The records' JSON forms held by `row`, read with `table`'s select list."""
    document: _Json = {}
    levels: dict[tuple[str, ...], dict[ColumnKind, object]] = {}
    for column, value in zip(table.columns, row, strict=True):
        if column.kind is ColumnKind.PRICES or column.kind is ColumnKind.QUANTITIES:
            levels.setdefault(column.path, {})[column.kind] = value
        elif column.kind is ColumnKind.JSON and isinstance(value, str):
            try:
                _put(document, column.path, load_json(value))
            except (ValueError, RecursionError):
                msg = f"{table.name}: a stored row holds JSON that cannot be read"
                raise StoredRowRefused(msg) from None
        else:
            _put(document, column.path, value)
    for path, pair in levels.items():
        prices, quantities = pair[ColumnKind.PRICES], pair[ColumnKind.QUANTITIES]
        if (
            not isinstance(prices, list)
            or not isinstance(quantities, list)
            or len(prices) != len(quantities)
        ):
            # Refused as the contract would refuse a malformed level: as a missing value.
            _put(document, path, None)
        else:
            _put(
                document,
                path,
                [
                    {"price": price, "quantity": quantity}
                    for price, quantity in zip(prices, quantities, strict=True)
                ],
            )
    for path in table.optional_objects:
        if all(
            _get(document, column.path) is None
            for column in table.columns
            if column.path[: len(path)] == path
        ):
            _put(document, path, None)
    return document


def read_contract[C: Contract](table: Table, contract: type[C], form: object) -> C:
    """Validate one record's JSON form, read from `table`, with its contract; refused, raise
    `StoredRowRefused`."""
    try:
        text = json.dumps(form, ensure_ascii=True, allow_nan=False)
    except ValueError:
        msg = f"{table.name}: a stored row is not a JSON form"
        raise StoredRowRefused(msg) from None
    try:
        return contract.from_json(text)
    except ContractError as error:
        msg = f"{table.name}: a stored row is refused when read; {error}"
        raise StoredRowRefused(msg) from None


def _item(name: str) -> tuple[str, ...]:
    return ("item", name)


_MARKET: Final = (
    Column("venue", ColumnKind.TEXT, ("item", "market", "venue")),
    Column("base", ColumnKind.TEXT, ("item", "market", "base")),
    Column("quote", ColumnKind.TEXT, ("item", "market", "quote")),
    Column("instrument_type", ColumnKind.TEXT, ("item", "market", "instrument_type")),
    Column("settle", ColumnKind.TEXT, ("item", "market", "settle"), nullable=True),
)
_ITEM_TAIL: Final = (
    Column("event_time_ns", ColumnKind.BIGINT, _item("event_time_ns"), nullable=True),
    Column(
        "event_time_resolution",
        ColumnKind.TEXT,
        _item("event_time_resolution"),
        nullable=True,
    ),
    Column("receive_time_ns", ColumnKind.BIGINT, _item("receive_time_ns")),
    Column("evidence_id", ColumnKind.TEXT, _item("evidence_id")),
    Column("lineage_source", ColumnKind.TEXT, ("item", "lineage", "source")),
    Column("lineage_adapter", ColumnKind.TEXT, ("item", "lineage", "adapter")),
    Column(
        "lineage_adapter_version",
        ColumnKind.TEXT,
        ("item", "lineage", "adapter_version"),
    ),
)
_ASSESSMENT: Final = (
    Column("assessed_time_ns", ColumnKind.BIGINT, ("assessment", "assessed_time_ns")),
    Column("freshness", ColumnKind.TEXT, ("assessment", "freshness")),
    Column("age_ns", ColumnKind.BIGINT, ("assessment", "age_ns")),
    Column("quality_score", ColumnKind.SMALLINT, ("assessment", "score")),
    Column("quality_rule_version", ColumnKind.TEXT, ("assessment", "rule_version")),
    Column("validation_version", ColumnKind.TEXT, ("validation_version",)),
)
_ITEM_KEY: Final = ("evidence_id", "receive_time_ns")


def _amount(name: str, *, nullable: bool = False) -> Column:
    return Column(name, ColumnKind.AMOUNT, _item(name), nullable=nullable)


def _levels(side: str) -> tuple[Column, Column]:
    return (
        Column(f"{side[:-1]}_prices", ColumnKind.PRICES, _item(side)),
        Column(f"{side[:-1]}_quantities", ColumnKind.QUANTITIES, _item(side)),
    )


def _item_table(
    name: str,
    contract: type[Contract],
    own: tuple[Column, ...],
    *,
    archived: bool = False,
    market: bool = True,
) -> Table:
    return Table(
        name=name,
        contracts=(contract, QualityAssessment),
        columns=(*(_MARKET if market else ()), *own, *_ITEM_TAIL, *_ASSESSMENT),
        time_column="receive_time_ns",
        key=_ITEM_KEY,
        archived=archived,
    )


MARKET_METADATA_TABLE: Final = _item_table(
    "marketdata_market_metadata",
    MarketMetadata,
    (
        Column("venue_symbol", ColumnKind.TEXT, _item("venue_symbol")),
        Column("status", ColumnKind.TEXT, _item("status")),
        _amount("price_increment", nullable=True),
        _amount("quantity_increment", nullable=True),
        _amount("minimum_quantity", nullable=True),
        _amount("minimum_notional", nullable=True),
        _amount("contract_size", nullable=True),
    ),
)
TICKER_TABLE: Final = _item_table(
    "marketdata_ticker",
    Ticker,
    (
        _amount("bid", nullable=True),
        _amount("bid_size", nullable=True),
        _amount("ask", nullable=True),
        _amount("ask_size", nullable=True),
        _amount("last", nullable=True),
        _amount("base_volume_24h", nullable=True),
    ),
)
TRADE_TABLE: Final = _item_table(
    "marketdata_trade",
    Trade,
    (
        _amount("price"),
        _amount("quantity"),
        Column("taker_side", ColumnKind.TEXT, _item("taker_side"), nullable=True),
        Column(
            "venue_trade_id", ColumnKind.TEXT, _item("venue_trade_id"), nullable=True
        ),
    ),
    archived=True,
)
BOOK_SNAPSHOT_TABLE: Final = _item_table(
    "marketdata_book_snapshot",
    BookSnapshot,
    (
        *_levels("bids"),
        *_levels("asks"),
        Column("sequence", ColumnKind.BIGINT, _item("sequence"), nullable=True),
    ),
    archived=True,
)
BOOK_UPDATE_TABLE: Final = _item_table(
    "marketdata_book_update",
    BookUpdate,
    (
        *_levels("bids"),
        *_levels("asks"),
        Column(
            "first_sequence", ColumnKind.BIGINT, _item("first_sequence"), nullable=True
        ),
        Column(
            "last_sequence", ColumnKind.BIGINT, _item("last_sequence"), nullable=True
        ),
        Column(
            "previous_sequence",
            ColumnKind.BIGINT,
            _item("previous_sequence"),
            nullable=True,
        ),
    ),
)
OHLCV_BAR_TABLE: Final = _item_table(
    "marketdata_ohlcv_bar",
    OhlcvBar,
    (
        Column("interval_seconds", ColumnKind.BIGINT, _item("interval_seconds")),
        Column("open_time_ns", ColumnKind.BIGINT, _item("open_time_ns")),
        _amount("open"),
        _amount("high"),
        _amount("low"),
        _amount("close"),
        _amount("base_volume"),
        _amount("quote_volume", nullable=True),
        Column("closed", ColumnKind.BOOLEAN, _item("closed")),
    ),
    archived=True,
)
FUNDING_RATE_TABLE: Final = _item_table(
    "marketdata_funding_rate",
    FundingRate,
    (
        _amount("rate"),
        Column(
            "funding_time_ns",
            ColumnKind.BIGINT,
            _item("funding_time_ns"),
            nullable=True,
        ),
        Column(
            "interval_seconds",
            ColumnKind.BIGINT,
            _item("interval_seconds"),
            nullable=True,
        ),
    ),
)
VENUE_STATE_TABLE: Final = _item_table(
    "marketdata_venue_state",
    VenueState,
    (
        Column("venue", ColumnKind.TEXT, _item("venue")),
        Column("status", ColumnKind.TEXT, _item("status")),
        Column("cause", ColumnKind.TEXT, _item("cause"), nullable=True),
    ),
    market=False,
)
QUARANTINE_TABLE: Final = Table(
    name="marketdata_quarantine",
    contracts=(QuarantineRecord,),
    columns=(
        Column("evidence_id", ColumnKind.TEXT, ("record", "evidence_id")),
        Column("venue", ColumnKind.TEXT, ("record", "venue")),
        Column("base", ColumnKind.TEXT, ("record", "market", "base"), nullable=True),
        Column("quote", ColumnKind.TEXT, ("record", "market", "quote"), nullable=True),
        Column(
            "instrument_type",
            ColumnKind.TEXT,
            ("record", "market", "instrument_type"),
            nullable=True,
        ),
        Column(
            "settle", ColumnKind.TEXT, ("record", "market", "settle"), nullable=True
        ),
        Column(
            "market_venue",
            ColumnKind.TEXT,
            ("record", "market", "venue"),
            nullable=True,
        ),
        Column("stream", ColumnKind.TEXT, ("record", "stream")),
        Column("cause", ColumnKind.TEXT, ("record", "cause")),
        Column(
            "quarantined_time_ns", ColumnKind.BIGINT, ("record", "quarantined_time_ns")
        ),
        Column("rule_version", ColumnKind.TEXT, ("record", "rule_version")),
        Column("item_contract_id", ColumnKind.TEXT, ("item_contract_id",)),
        Column("item_contract_version", ColumnKind.TEXT, ("item_contract_version",)),
        Column("item", ColumnKind.JSON, ("item",)),
    ),
    time_column="quarantined_time_ns",
    key=("evidence_id", "quarantined_time_ns"),
    archived=False,
    optional_objects=(("record", "market"),),
)
UNTRANSLATABLE_TABLE: Final = Table(
    name="marketdata_untranslatable_input",
    contracts=(UntranslatableInput,),
    columns=(
        Column("venue", ColumnKind.TEXT, ("record", "venue")),
        Column("stream", ColumnKind.TEXT, ("record", "stream")),
        Column("lineage_source", ColumnKind.TEXT, ("record", "lineage", "source")),
        Column("lineage_adapter", ColumnKind.TEXT, ("record", "lineage", "adapter")),
        Column(
            "lineage_adapter_version",
            ColumnKind.TEXT,
            ("record", "lineage", "adapter_version"),
        ),
        Column("receive_time_ns", ColumnKind.BIGINT, ("record", "receive_time_ns")),
        Column("cause", ColumnKind.TEXT, ("record", "cause")),
        Column("content_sha256", ColumnKind.TEXT, ("record", "content_sha256")),
        Column("content_length", ColumnKind.BIGINT, ("record", "content_length")),
    ),
    time_column="receive_time_ns",
    key=("venue", "stream", "content_sha256", "receive_time_ns"),
    archived=False,
)
GAP_TABLE: Final = Table(
    name="marketdata_gap",
    contracts=(DataGap,),
    columns=(
        Column("gap_id", ColumnKind.TEXT, ("record", "gap_id")),
        Column("record_kind", ColumnKind.TEXT, ("record", "record_kind")),
        Column("venue", ColumnKind.TEXT, ("record", "venue")),
        Column("base", ColumnKind.TEXT, ("record", "market", "base"), nullable=True),
        Column("quote", ColumnKind.TEXT, ("record", "market", "quote"), nullable=True),
        Column(
            "instrument_type",
            ColumnKind.TEXT,
            ("record", "market", "instrument_type"),
            nullable=True,
        ),
        Column(
            "settle", ColumnKind.TEXT, ("record", "market", "settle"), nullable=True
        ),
        Column(
            "market_venue",
            ColumnKind.TEXT,
            ("record", "market", "venue"),
            nullable=True,
        ),
        Column("stream", ColumnKind.TEXT, ("record", "stream")),
        Column("cause", ColumnKind.TEXT, ("record", "cause")),
        Column("records", ColumnKind.BIGINT, ("record", "records")),
        Column(
            "first_receive_time_ns",
            ColumnKind.BIGINT,
            ("record", "first_receive_time_ns"),
        ),
        Column(
            "last_receive_time_ns",
            ColumnKind.BIGINT,
            ("record", "last_receive_time_ns"),
        ),
        Column("recorded_time_ns", ColumnKind.BIGINT, ("record", "recorded_time_ns")),
    ),
    time_column="recorded_time_ns",
    key=("gap_id",),
    archived=False,
    hypertable=False,
    optional_objects=(("record", "market"),),
)

ITEM_TABLES: Final[dict[type[Contract], Table]] = {
    MarketMetadata: MARKET_METADATA_TABLE,
    Ticker: TICKER_TABLE,
    Trade: TRADE_TABLE,
    BookSnapshot: BOOK_SNAPSHOT_TABLE,
    BookUpdate: BOOK_UPDATE_TABLE,
    OhlcvBar: OHLCV_BAR_TABLE,
    FundingRate: FUNDING_RATE_TABLE,
    VenueState: VENUE_STATE_TABLE,
}
"""The table of each kind of item."""

TABLES: Final = (
    *ITEM_TABLES.values(),
    QUARANTINE_TABLE,
    UNTRANSLATABLE_TABLE,
    GAP_TABLE,
)
"""Every table of SYS-02, in the order its migration creates them."""


def item_contract(contract_id: str) -> type[MarketItem] | None:
    """The item contract of this identity, or None."""
    for contract in ITEM_TABLES:
        if contract.contract_id == contract_id:
            return cast("type[MarketItem]", contract)
    return None


def market_data_migrations() -> tuple[Migration, ...]:
    """SYS-02's migrations, for `atp.storage.migrate`: the files of this package's `migrations`
    directory."""
    return load_migrations("marketdata", "atp.marketdata")
