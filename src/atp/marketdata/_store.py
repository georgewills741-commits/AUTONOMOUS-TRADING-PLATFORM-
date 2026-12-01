"""SYS-02's records written to the database off the hot path, and read back (MKD-007, MKD-004;
the Stage 2 plan's U6 and D6).

`MarketDataWriter` takes each record the system stores, a validated item, a quarantined item
with its record, or an adapter's record of input it could not translate, without waiting: the
hot path hands it over and goes on. Records wait in a bounded queue and are written in batches,
one transaction each, by the writer's own task (`run`). A row already stored under its key is
left as it is, so a batch is written again safely: one that did not commit because the
connection failed or timed out, or whose commit timed out or has an unknown result, goes back
to the front of the queue and is written again after a delay, so a short outage loses nothing.

Nothing is lost silently. A record not taken because the queue is full, one holding an amount a
NUMERIC column cannot hold as the same amount (`atp.storage.numeric_holds`), the records of a
batch the server refused, and those still queued when the writer stops are each counted in a
`DataGap` by kind, venue, market, stream, and cause (a record once written in a transaction
whose result is unknown counts with that cause, since it may be stored). Gaps are written with
the next batch that commits. A gap is open while records join it; it is written under its
identity, and one written in a transaction whose result is unknown is written again, as it is,
until a transaction commits, so that it is recorded once. When the writer has stopped,
`unwritten_gaps` gives every gap not yet written, the queued records' included, for the process
to report.

A stored row is read back only through its contracts (`read_items`, `read_quarantined`,
`read_untranslatable`, `read_gaps`), from a table whose recorded contracts are the code's. A
stored item is given as `Stored`, with the assessment made when it was validated; it is not
`Validated`, which only the validator creates: how stored history reaches the calculations is
decided with the unit that first needs it (the Stage 2 record, "Carried to later units").
"""

from __future__ import annotations

import asyncio
import re
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, cast, final

from psycopg import sql

from atp.contracts import Contract, IdempotencyKey, Outcome
from atp.marketdata._contracts import (
    _INT64_MAX,
    VERSION_PATTERN,
    BookLevel,
    DataGap,
    GapCause,
    MarketRef,
    QualityAssessment,
    QuarantineRecord,
    RecordKind,
    Stream,
    UntranslatableInput,
)
from atp.marketdata._items import MarketItem, market_of, stream_of, venue_of
from atp.marketdata._tables import (
    GAP_TABLE,
    ITEM_TABLES,
    QUARANTINE_TABLE,
    TABLES,
    UNTRANSLATABLE_TABLE,
    StoredRowRefused,
    Table,
    document_of,
    item_contract,
    load_json,
    read_contract,
    row_of,
)
from atp.marketdata._validation import Validated
from atp.storage import (
    Connection,
    Database,
    FailureCause,
    StorageFailure,
    numeric_holds,
    require_table_contracts,
)

type _Json = dict[str, object]
type _Payload = (
    Validated[MarketItem] | tuple[MarketItem, QuarantineRecord] | UntranslatableInput
)
type _GapKey = tuple[RecordKind, str, MarketRef | None, Stream, GapCause]

_VERSION: Final = re.compile(VERSION_PATTERN)
# The largest queue and batch a writer is made with: far above any use, so that a mistaken
# setting cannot ask for unbounded memory.
_LARGEST_CAPACITY: Final = 10_000_000


@dataclass(frozen=True, slots=True)
class Stored[ItemT: MarketItem]:
    """An item as stored: the item, the quality assessment made when it was validated, and the
    version of the validation it passed. Its contracts have checked it again as it was read;
    whether it is fit for use now is the consumer's to assess (MKD-012)."""

    item: ItemT
    assessment: QualityAssessment
    validation_version: str


@dataclass(frozen=True, slots=True)
class StoredQuarantine:
    """A quarantined item as stored, with its quarantine record."""

    record: QuarantineRecord
    item: MarketItem


@dataclass(slots=True)
class _Entry:
    kind: RecordKind
    payload: _Payload
    # Set once the record was written in a transaction whose result is unknown: it may be
    # stored, so a gap it is counted in says so.
    uncertain: GapCause | None = None


@dataclass(slots=True)
class _OpenGap:
    gap_id: IdempotencyKey
    first_ns: int
    last_ns: int
    records: int
    recorded_ns: int


def _origin(entry: _Entry) -> tuple[str, MarketRef | None, Stream, int]:
    """The venue, market, stream, and receipt time of the record an entry holds."""
    payload = entry.payload
    if isinstance(payload, UntranslatableInput):
        return payload.venue, None, payload.stream, payload.receive_time_ns
    item = payload.item if isinstance(payload, Validated) else payload[0]
    return venue_of(item), market_of(item), stream_of(item), item.receive_time_ns


def _storable(item: Contract) -> bool:
    """Whether every amount of `item` is one a NUMERIC column holds as the same amount."""
    for _name, value in item:
        if isinstance(value, Decimal) and not numeric_holds(value):
            return False
        if isinstance(value, tuple):
            for level in value:
                if isinstance(level, BookLevel) and not (
                    numeric_holds(level.price) and numeric_holds(level.quantity)
                ):
                    return False
    return True


def _form(record: Contract) -> _Json:
    return cast("_Json", load_json(record.to_json()))


def _row(entry: _Entry) -> tuple[Table, tuple[object, ...]] | None:
    """The table and row of an entry's record, or None when an amount of it is not storable."""
    payload = entry.payload
    if isinstance(payload, Validated):
        item = payload.item
        if not _storable(item):
            return None
        table = ITEM_TABLES[type(item)]
        document: _Json = {
            "item": _form(item),
            "assessment": _form(payload.assessment),
            "validation_version": payload.validation_version,
        }
        return table, row_of(table, document)
    if isinstance(payload, UntranslatableInput):
        return UNTRANSLATABLE_TABLE, row_of(
            UNTRANSLATABLE_TABLE, {"record": _form(payload)}
        )
    item, record = payload
    contract = type(item)
    document = {
        "record": _form(record),
        "item_contract_id": contract.contract_id,
        "item_contract_version": str(contract.contract_version),
        "item": _form(item),
    }
    return QUARANTINE_TABLE, row_of(QUARANTINE_TABLE, document)


async def _check_tables(connection: Connection) -> None:
    for table in TABLES:
        await require_table_contracts(connection, table.name, table.contracts)


def _whole(value: object, name: str, smallest: int, largest: int = _INT64_MAX) -> int:
    if type(value) is not int or not smallest <= value <= largest:
        msg = f"{name} is a whole number from {smallest:,} to {largest:,}"
        raise ValueError(msg)
    return value


@final
class MarketDataWriter:
    """Writes SYS-02's records to the database in batches from a bounded queue, off the hot
    path, recording what it does not write as gaps."""

    def __init__(
        self,
        database: Database,
        *,
        capacity: int,
        batch_size: int,
        write_timeout_seconds: int,
        retry_delay_ns: int,
        clock_ns: Callable[[], int],
        sleep_ns: Callable[[int], Awaitable[None]],
    ) -> None:
        self._database = database
        self._capacity = _whole(capacity, "a writer's capacity", 1, _LARGEST_CAPACITY)
        self._batch_size = _whole(batch_size, "a batch's size", 1, self._capacity)
        self._timeout = _whole(write_timeout_seconds, "a write's timeout", 1, 86_400)
        self._retry_delay_ns = _whole(
            retry_delay_ns, "the delay after a failed write", 1
        )
        self._clock_ns = clock_ns
        self._sleep_ns = sleep_ns
        self._queue: deque[_Entry] = deque()
        self._open: dict[_GapKey, _OpenGap] = {}
        # Written in a transaction whose result is unknown: written again, as they are, until a
        # transaction commits.
        self._sealed: list[DataGap] = []
        self._wake = asyncio.Event()
        self._stopping = False
        self._checked = False
        self.written = 0
        """How many records this writer has written in transactions that committed."""
        self.unsuccessful_writes = 0
        """How many of its transactions did not succeed."""

    @property
    def queued(self) -> int:
        """How many records wait to be written."""
        return len(self._queue)

    def submit_validated(self, validated: Validated[MarketItem]) -> bool:
        """Queue a validated item to be written, without waiting; False when it is not
        queued, and counted in a gap instead."""
        return self._submit(_Entry(RecordKind.VALIDATED_ITEM, validated))

    def submit_quarantined(self, item: MarketItem, record: QuarantineRecord) -> bool:
        """Queue a quarantined item with its record, as `submit_validated` does."""
        if record.evidence_id != item.evidence_id:
            msg = "a quarantine record is the record of the item given with it"
            raise ValueError(msg)
        return self._submit(_Entry(RecordKind.QUARANTINED_ITEM, (item, record)))

    def submit_untranslatable(self, record: UntranslatableInput) -> bool:
        """Queue an adapter's record of input it could not translate, as `submit_validated`
        does."""
        return self._submit(_Entry(RecordKind.UNTRANSLATABLE_INPUT, record))

    def _submit(self, entry: _Entry) -> bool:
        if self._stopping:
            self._lose((entry,), GapCause.STOPPED)
            return False
        if len(self._queue) >= self._capacity:
            self._lose((entry,), GapCause.SHED)
            return False
        self._queue.append(entry)
        self._wake.set()
        return True

    def _lose(
        self, entries: tuple[_Entry, ...] | list[_Entry], cause: GapCause
    ) -> None:
        for entry in entries:
            venue, market, stream, received_ns = _origin(entry)
            key = (entry.kind, venue, market, stream, entry.uncertain or cause)
            gap = self._open.get(key)
            if gap is None:
                self._open[key] = _OpenGap(
                    IdempotencyKey.new(), received_ns, received_ns, 1, self._clock_ns()
                )
            else:
                gap.first_ns = min(gap.first_ns, received_ns)
                gap.last_ns = max(gap.last_ns, received_ns)
                gap.records += 1

    def _close_gaps(self) -> list[DataGap]:
        """The open gaps as records, to be written; records lost from now on open new ones."""
        gaps = [
            DataGap(
                gap_id=gap.gap_id,
                record_kind=kind,
                venue=venue,
                market=market,
                stream=stream,
                cause=cause,
                records=gap.records,
                first_receive_time_ns=gap.first_ns,
                last_receive_time_ns=gap.last_ns,
                recorded_time_ns=gap.recorded_ns,
            )
            for (kind, venue, market, stream, cause), gap in self._open.items()
        ]
        self._open = {}
        return gaps

    def _reopen(self, gaps: list[DataGap]) -> None:
        """Gaps not written, since their transaction did not commit, open again; one a record
        has joined since is merged with it."""
        for gap in gaps:
            key = (gap.record_kind, gap.venue, gap.market, gap.stream, gap.cause)
            current = self._open.get(key)
            if current is None:
                self._open[key] = _OpenGap(
                    gap.gap_id,
                    gap.first_receive_time_ns,
                    gap.last_receive_time_ns,
                    gap.records,
                    gap.recorded_time_ns,
                )
            else:
                current.first_ns = min(current.first_ns, gap.first_receive_time_ns)
                current.last_ns = max(current.last_ns, gap.last_receive_time_ns)
                current.records += gap.records
                current.recorded_ns = min(current.recorded_ns, gap.recorded_time_ns)

    async def write_batch(self) -> Outcome[int, StorageFailure] | None:
        """Write the next batch, with every gap not yet written, in one transaction; its
        outcome's value is how many records it wrote. None when there is nothing to write."""
        if not self._queue and not self._open and not self._sealed:
            return None
        entries = [
            self._queue.popleft()
            for _ in range(min(self._batch_size, len(self._queue)))
        ]
        rows: dict[Table, list[tuple[object, ...]]] = {}
        written: list[_Entry] = []
        for entry in entries:
            built = _row(entry)
            if built is None:
                self._lose((entry,), GapCause.NOT_STORABLE)
                continue
            table, row = built
            rows.setdefault(table, []).append(row)
            written.append(entry)
        closing = self._close_gaps()
        gaps = [*self._sealed, *closing]

        async def work(connection: Connection) -> int:
            if not self._checked:
                await _check_tables(connection)
                self._checked = True
            async with connection.cursor() as cursor:
                for table, table_rows in rows.items():
                    await cursor.executemany(table.insert(), table_rows)
                if gaps:
                    await cursor.executemany(
                        GAP_TABLE.insert(),
                        [row_of(GAP_TABLE, {"record": _form(gap)}) for gap in gaps],
                    )
            return len(written)

        try:
            outcome = await self._database.transaction(
                work, timeout_seconds=self._timeout
            )
        except asyncio.CancelledError:
            # The commit may have been sent: the batch may be stored.
            self._retry(written, GapCause.WRITE_UNKNOWN)
            self._sealed.extend(closing)
            raise
        except BaseException:
            # A table whose contracts are not the code's: nothing was committed.
            self._lose(written, GapCause.WRITE_FAILED)
            self._reopen(closing)
            raise

        def committed(count: int) -> None:
            self.written += count
            self._sealed = []

        def failed(failure: StorageFailure) -> None:
            self.unsuccessful_writes += 1
            self._reopen(closing)
            if failure.cause is FailureCause.SERVER_ERROR:
                # Refused by the server: written again, it would be refused again.
                self._lose(written, GapCause.WRITE_FAILED)
            else:
                self._retry(written, None)

        def uncertain(cause: GapCause) -> None:
            self.unsuccessful_writes += 1
            self._sealed.extend(closing)
            self._retry(written, cause)

        outcome.fold(
            on_success=committed,
            on_failure=failed,
            on_timeout=lambda: uncertain(GapCause.WRITE_TIMED_OUT),
            on_unknown=lambda: uncertain(GapCause.WRITE_UNKNOWN),
        )
        return outcome

    def _retry(self, entries: list[_Entry], uncertain: GapCause | None) -> None:
        """Put a batch back at the front of the queue, in order, to be written again."""
        for entry in entries:
            if entry.uncertain is None:
                entry.uncertain = uncertain
        self._queue.extendleft(reversed(entries))

    async def run(self) -> None:
        """Write batches as records arrive, waiting `retry_delay_ns` after a write that
        did not succeed, until `stop`; then write what is queued until a write does not
        succeed."""
        while True:
            if not self._queue and not self._open and not self._sealed:
                if self._stopping:
                    break
                self._wake.clear()
                await self._wake.wait()
                continue
            outcome = await self.write_batch()
            if outcome is None:
                continue
            succeeded = outcome.fold(
                on_success=lambda _count: True,
                on_failure=lambda _failure: False,
                on_timeout=lambda: False,
                on_unknown=lambda: False,
            )
            if not succeeded:
                if self._stopping:
                    break
                await self._sleep_ns(self._retry_delay_ns)

    def stop(self) -> None:
        """Ask `run` to finish: records submitted from now on are counted as STOPPED."""
        self._stopping = True
        self._wake.set()

    def unwritten_gaps(self) -> tuple[DataGap, ...]:
        """Once `run` has returned or been cancelled: the records still queued, counted as
        gaps, and every gap not yet written, for the process to report."""
        self._lose(list(self._queue), GapCause.STOPPED)
        self._queue.clear()
        open_gaps = self._close_gaps()
        self._reopen(open_gaps)
        return (*self._sealed, *open_gaps)


def _range(start_ns: int, end_ns: int, limit: int) -> None:
    _whole(start_ns, "a range's start", 0)
    _whole(end_ns, "a range's end", start_ns)
    _whole(limit, "a read's limit", 1)


async def _select(
    connection: Connection, table: Table, start_ns: int, end_ns: int, limit: int
) -> list[tuple[object, ...]]:
    await require_table_contracts(connection, table.name, table.contracts)
    query = sql.SQL(
        "SELECT {} FROM {} WHERE {} >= %s AND {} < %s ORDER BY {} LIMIT %s"
    ).format(
        table.select_list(),
        table.identifier,
        sql.Identifier(table.time_column),
        sql.Identifier(table.time_column),
        table.order(),
    )
    cursor = await connection.execute(query, (start_ns, end_ns, limit))
    return await cursor.fetchall()


def stored_item[ItemT: MarketItem](
    table: Table, kind: type[ItemT], row: tuple[object, ...]
) -> Stored[ItemT]:
    """A row of an item's table, read back through its contracts."""
    document = document_of(table, row)
    item = read_contract(table, kind, document["item"])
    assessment_form = document["assessment"]
    if not isinstance(assessment_form, dict):
        msg = f"{table.name}: a stored row has no assessment"
        raise StoredRowRefused(msg)
    assessment = read_contract(
        table,
        QualityAssessment,
        {**assessment_form, "evidence_id": item.evidence_id},
    )
    version = document["validation_version"]
    if not isinstance(version, str) or _VERSION.fullmatch(version) is None:
        msg = f"{table.name}: a stored row's validation version is not MAJOR.MINOR"
        raise StoredRowRefused(msg)
    return Stored(item, assessment, version)


async def read_items[ItemT: MarketItem](
    connection: Connection, kind: type[ItemT], *, start_ns: int, end_ns: int, limit: int
) -> tuple[Stored[ItemT], ...]:
    """The stored items of contract `kind` received from `start_ns` until before `end_ns`, at
    most `limit` of them, by receipt and evidence identifier, each read back through its
    contracts; a row they refuse raises `StoredRowRefused`."""
    if kind not in ITEM_TABLES:
        msg = "items are read by their contract"
        raise ValueError(msg)
    _range(start_ns, end_ns, limit)
    table = ITEM_TABLES[kind]
    rows = await _select(connection, table, start_ns, end_ns, limit)
    return tuple(stored_item(table, kind, row) for row in rows)


async def read_quarantined(
    connection: Connection, *, start_ns: int, end_ns: int, limit: int
) -> tuple[StoredQuarantine, ...]:
    """The quarantined items stored from `start_ns` until before `end_ns`, by the time of
    their quarantine, as `read_items` reads items."""
    _range(start_ns, end_ns, limit)
    table = QUARANTINE_TABLE
    result: list[StoredQuarantine] = []
    for row in await _select(connection, table, start_ns, end_ns, limit):
        document = document_of(table, row)
        record = read_contract(table, QuarantineRecord, document["record"])
        contract = item_contract(str(document["item_contract_id"]))
        if (
            contract is None
            or str(contract.contract_version) != document["item_contract_version"]
        ):
            msg = f"{table.name}: a stored item's contract is not one the code reads"
            raise StoredRowRefused(msg)
        item = read_contract(table, contract, document["item"])
        if item.evidence_id != record.evidence_id:
            msg = f"{table.name}: a stored item is not its record's"
            raise StoredRowRefused(msg)
        result.append(StoredQuarantine(record, item))
    return tuple(result)


async def read_untranslatable(
    connection: Connection, *, start_ns: int, end_ns: int, limit: int
) -> tuple[UntranslatableInput, ...]:
    """The adapters' records of untranslatable input, stored from `start_ns` until before
    `end_ns`, as `read_items` reads items."""
    _range(start_ns, end_ns, limit)
    table = UNTRANSLATABLE_TABLE
    return tuple(
        read_contract(table, UntranslatableInput, document_of(table, row)["record"])
        for row in await _select(connection, table, start_ns, end_ns, limit)
    )


async def read_gaps(
    connection: Connection, *, start_ns: int, end_ns: int, limit: int
) -> tuple[DataGap, ...]:
    """The gaps recorded from `start_ns` until before `end_ns`, as `read_items` reads items."""
    _range(start_ns, end_ns, limit)
    table = GAP_TABLE
    return tuple(
        read_contract(table, DataGap, document_of(table, row)["record"])
        for row in await _select(connection, table, start_ns, end_ns, limit)
    )
