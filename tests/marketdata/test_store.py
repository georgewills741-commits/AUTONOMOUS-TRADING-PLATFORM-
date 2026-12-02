"""SYS-02's tables, its writer, and its readers (MKD-005, MKD-007, MKD-010, ARCH-042; the Stage 2
plan's U6 and D6), on a real PostgreSQL 16 with TimescaleDB (TEC-009)."""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import Awaitable, Callable
from decimal import Decimal

import psycopg
import pytest
from psycopg import sql

from atp.config import Configuration
from atp.contracts import Outcome
from atp.marketdata import (
    DAY_NS,
    MARKET_DATA_TABLES,
    BookSnapshot,
    ColumnKind,
    DataGap,
    GapCause,
    MarketDataValidator,
    MarketDataWriter,
    MarketItem,
    MarketRef,
    OhlcvBar,
    QuarantineCause,
    QuarantineRecord,
    RecordKind,
    Stored,
    StoredQuarantine,
    StoredRowRefused,
    Stream,
    Ticker,
    Trade,
    UntranslatableInput,
    market_data_migrations,
    read_gaps,
    read_items,
    read_quarantined,
    read_untranslatable,
)
from atp.storage import (
    Connection,
    Database,
    StorageFailure,
    TableContractMismatch,
    migrate,
)
from tests.conftest import DatabaseServer
from tests.marketdata.conftest import (
    LIMITS,
    LINEAGE,
    NOW,
    SECOND,
    common,
    items,
    market,
    trade,
    validated,
)


def _value[T](outcome: Outcome[T, StorageFailure]) -> T:
    def refused(kind: str) -> T:
        msg = f"the transaction's outcome is {kind}"
        raise AssertionError(msg)

    return outcome.fold(
        on_success=lambda value: value,
        on_failure=lambda failure: refused(f"FAILURE {failure}"),
        on_timeout=lambda: refused("TIMEOUT"),
        on_unknown=lambda: refused("UNKNOWN"),
    )


def _kind[T](outcome: Outcome[T, StorageFailure] | None) -> str | None:
    if outcome is None:
        return None
    return outcome.fold(
        on_success=lambda _value: "SUCCESS",
        on_failure=lambda failure: f"FAILURE {failure.cause.value}",
        on_timeout=lambda: "TIMEOUT",
        on_unknown=lambda: "UNKNOWN",
    )


async def _never(_delay_ns: int) -> None:
    msg = "the test drives the writer itself"
    raise AssertionError(msg)


def _writer(
    database: Database, *, capacity: int = 100, batch_size: int = 50
) -> MarketDataWriter:
    return MarketDataWriter(
        database,
        capacity=capacity,
        batch_size=batch_size,
        write_timeout_seconds=10,
        retry_delay_ns=1,
        clock_ns=lambda: NOW + 7,
        sleep_ns=_never,
    )


def _session[T](
    configuration: Configuration, run: Callable[[Database], Awaitable[T]]
) -> T:
    """Migrate the test's database, then `run` with it."""

    async def main() -> T:
        database = Database(configuration, connect_timeout_seconds=5)
        try:
            _value(
                await migrate(database, (market_data_migrations(),), timeout_seconds=60)
            )
            return await run(database)
        finally:
            await database.close()

    return asyncio.run(main())


async def _read[T](database: Database, read: Callable[[Connection], Awaitable[T]]) -> T:
    return _value(await database.transaction(read, timeout_seconds=10))


async def _sql(database: Database, statement: str) -> None:
    async def run(connection: Connection) -> None:
        await connection.execute(statement.encode())

    _value(await database.transaction(run, timeout_seconds=10))


async def _all_items(
    database: Database, kind: type[MarketItem]
) -> tuple[Stored[MarketItem], ...]:
    return await _read(
        database,
        lambda connection: read_items(
            connection, kind, start_ns=0, end_ns=2**63 - 1, limit=1_000
        ),
    )


async def _all_gaps(database: Database) -> tuple[DataGap, ...]:
    return await _read(
        database,
        lambda connection: read_gaps(
            connection, start_ns=0, end_ns=2**63 - 1, limit=1_000
        ),
    )


_SQL_TYPES = {
    ColumnKind.TEXT: ("text", "text"),
    ColumnKind.BIGINT: ("bigint", "int8"),
    ColumnKind.SMALLINT: ("smallint", "int2"),
    ColumnKind.BOOLEAN: ("boolean", "bool"),
    ColumnKind.AMOUNT: ("numeric", "numeric"),
    ColumnKind.PRICES: ("ARRAY", "_numeric"),
    ColumnKind.QUANTITIES: ("ARRAY", "_numeric"),
    ColumnKind.JSON: ("json", "json"),
}


@pytest.mark.req("MKD-005", "MKD-007", "MKD-010")
def test_each_table_is_as_the_code_declares_it(configuration: Configuration) -> None:
    async def columns(connection: Connection) -> dict[str, list[tuple[object, ...]]]:
        found: dict[str, list[tuple[object, ...]]] = {}
        for table in MARKET_DATA_TABLES:
            cursor = await connection.execute(
                "SELECT column_name, data_type, udt_name, is_nullable"
                " FROM information_schema.columns WHERE table_schema = 'public'"
                " AND table_name = %s ORDER BY ordinal_position",
                (table.name,),
            )
            found[table.name] = [tuple(row) for row in await cursor.fetchall()]
            cursor = await connection.execute(
                "SELECT a.attname FROM pg_index i JOIN pg_attribute a"
                " ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)"
                " WHERE i.indrelid = %s::regclass AND i.indisprimary"
                " ORDER BY array_position(i.indkey, a.attnum)",
                (table.name,),
            )
            found[table.name + ".key"] = [tuple(row) for row in await cursor.fetchall()]
            cursor = await connection.execute(
                "SELECT column_name, integer_interval FROM timescaledb_information.dimensions"
                " WHERE hypertable_name = %s",
                (table.name,),
            )
            found[table.name + ".hypertable"] = [
                tuple(row) for row in await cursor.fetchall()
            ]
        return found

    async def run(database: Database) -> dict[str, list[tuple[object, ...]]]:
        return await _read(database, columns)

    found = _session(configuration, run)
    for table in MARKET_DATA_TABLES:
        assert found[table.name] == [
            (column.name, *_SQL_TYPES[column.kind], "YES" if column.nullable else "NO")
            for column in table.columns
        ], table.name
        assert found[table.name + ".key"] == [(name,) for name in table.key]
        assert found[table.name + ".hypertable"] == (
            [(table.time_column, DAY_NS)] if table.hypertable else []
        )
        assert all(
            column.nullable is False
            for column in table.columns
            if column.name in table.key
        )


@pytest.mark.req("MKD-005", "MKD-007", "MKD-010", "TEC-003")
def test_every_kind_of_item_comes_back_as_it_was_stored(
    configuration: Configuration,
) -> None:
    written = [validated(item) for item in items()]

    async def run(
        database: Database,
    ) -> dict[type[MarketItem], tuple[Stored[MarketItem], ...]]:
        writer = _writer(database)
        assert all(writer.submit_validated(v) for v in written)
        assert _kind(await writer.write_batch()) == "SUCCESS"
        assert writer.written == len(written)
        assert await writer.write_batch() is None
        return {
            kind: await _all_items(database, kind)
            for kind in {type(v.item) for v in written}
        }

    read = _session(configuration, run)
    for kind, stored in read.items():
        expected = [v for v in written if type(v.item) is kind]
        assert sorted(s.item.evidence_id for s in stored) == sorted(
            v.item.evidence_id for v in expected
        )
        by_id = {s.item.evidence_id: s for s in stored}
        for v in expected:
            back = by_id[v.item.evidence_id]
            assert back.item == v.item
            assert back.item.to_json() == v.item.to_json() or "E+" in v.item.to_json()
            assert back.assessment == v.assessment
            assert back.validation_version == v.validation_version


@pytest.mark.req("MKD-007")
def test_an_amount_written_with_a_positive_exponent_comes_back_written_out(
    configuration: Configuration,
) -> None:
    item = validated(trade("1.5E+3"))

    async def run(database: Database) -> tuple[Stored[MarketItem], ...]:
        writer = _writer(database)
        writer.submit_validated(item)
        await writer.write_batch()
        return await _all_items(database, Trade)

    (back,) = _session(configuration, run)
    assert isinstance(back.item, Trade)
    assert back.item.price == Decimal(1500)
    assert str(back.item.price) == "1500"
    assert back.item == item.item


@pytest.mark.req("MKD-007")
def test_quarantined_items_and_untranslatable_input_come_back(
    configuration: Configuration,
) -> None:
    impossible = trade("0")
    record = MarketDataValidator(LIMITS).validate(
        impossible, now_ns=NOW, drifting_venues=frozenset()
    )
    assert isinstance(record, QuarantineRecord)
    assert record.cause is QuarantineCause.IMPOSSIBLE_PRICE
    state = items()[-1]
    venue_record = QuarantineRecord(
        evidence_id=state.evidence_id,
        venue="example",
        stream=Stream.VENUE_STATUS,
        cause=QuarantineCause.CLOCK_PROBLEM,
        quarantined_time_ns=NOW + 1,
        rule_version="1.0",
    )
    untranslatable = UntranslatableInput.from_json(
        json.dumps(
            {
                "venue": "example",
                "stream": "trades",
                "lineage": LINEAGE,
                "receive_time_ns": NOW,
                "cause": "amount-not-text",
                "content_sha256": "0" * 64,
                "content_length": 12,
            }
        )
    )

    async def run(
        database: Database,
    ) -> tuple[tuple[StoredQuarantine, ...], tuple[UntranslatableInput, ...]]:
        writer = _writer(database)
        assert writer.submit_quarantined(impossible, record)
        assert writer.submit_quarantined(state, venue_record)
        assert writer.submit_untranslatable(untranslatable)
        assert _kind(await writer.write_batch()) == "SUCCESS"
        quarantined = await _read(
            database,
            lambda c: read_quarantined(c, start_ns=0, end_ns=2**63 - 1, limit=10),
        )
        inputs = await _read(
            database,
            lambda c: read_untranslatable(c, start_ns=0, end_ns=2**63 - 1, limit=10),
        )
        return quarantined, inputs

    quarantined, inputs = _session(configuration, run)
    assert [(q.record, q.item) for q in quarantined] == [
        (record, impossible),
        (venue_record, state),
    ]
    assert inputs == (untranslatable,)


@pytest.mark.req("MKD-007")
def test_a_record_is_given_with_its_own_quarantine_record() -> None:
    async def run() -> None:
        writer = _writer(Database.__new__(Database))
        with pytest.raises(ValueError, match="record of the item"):
            writer.submit_quarantined(
                trade(),
                QuarantineRecord(
                    evidence_id="f" * 64,
                    venue="example",
                    market=MarketRef.from_json(json.dumps(market())),
                    stream=Stream.TRADES,
                    cause=QuarantineCause.OUTLIER,
                    quarantined_time_ns=NOW,
                    rule_version="1.0",
                ),
            )

    asyncio.run(run())


@pytest.mark.req("MKD-004", "MKD-007")
@pytest.mark.parametrize(
    ("table", "change"),
    [
        ("marketdata_trade", "price = 'NaN'"),
        ("marketdata_trade", "price = 'Infinity'"),
        ("marketdata_trade", "quantity = '-Infinity'"),
        ("marketdata_trade", "venue = 'Not A Venue'"),
        ("marketdata_trade", "quality_score = 101"),
        ("marketdata_trade", "freshness = 'spoiled'"),
        ("marketdata_trade", "validation_version = '01.0'"),
        ("marketdata_trade", "evidence_id = upper(evidence_id)"),
        ("marketdata_trade", "event_time_resolution = NULL"),
        ("marketdata_book_snapshot", "bid_prices = '{NaN}', bid_quantities = '{1}'"),
        ("marketdata_book_snapshot", "ask_prices = '{101, 102}'"),
        ("marketdata_ohlcv_bar", "close = 'NaN'"),
        ("marketdata_ticker", "bid = 'NaN'"),
    ],
)
def test_a_value_its_contract_refuses_is_refused_when_read(
    configuration: Configuration, table: str, change: str
) -> None:
    kinds: dict[str, type[MarketItem]] = {
        "marketdata_trade": Trade,
        "marketdata_book_snapshot": BookSnapshot,
        "marketdata_ohlcv_bar": OhlcvBar,
        "marketdata_ticker": Ticker,
    }

    async def run(database: Database) -> None:
        writer = _writer(database)
        for item in items():
            if type(item) is kinds[table]:
                writer.submit_validated(validated(item))
        await writer.write_batch()
        await _sql(database, f"UPDATE {table} SET {change}")  # noqa: S608 - fixed text
        await _all_items(database, kinds[table])

    with pytest.raises(StoredRowRefused, match=table) as refused:
        _session(configuration, run)
    for value in ("NaN", "Infinity", "Not A Venue", "spoiled", "101"):
        assert value not in str(refused.value)


@pytest.mark.req("MKD-004", "MKD-007")
@pytest.mark.parametrize(
    "change",
    [
        "item_contract_version = '9.0'",
        "item_contract_id = 'atp.marketdata.nothing'",
        """item = '{"price": 1.5}'""",
        """item = replace(item::text, '"price":"0"', '"price":0.5')::json""",
        "evidence_id = repeat('a', 64)",
    ],
)
def test_a_quarantined_item_that_is_not_its_record_s_is_refused(
    configuration: Configuration, change: str
) -> None:
    item = trade("0")
    record = MarketDataValidator(LIMITS).validate(
        item, now_ns=NOW, drifting_venues=frozenset()
    )
    assert isinstance(record, QuarantineRecord)

    async def run(database: Database) -> None:
        writer = _writer(database)
        writer.submit_quarantined(item, record)
        await writer.write_batch()
        await _sql(database, f"UPDATE marketdata_quarantine SET {change}")  # noqa: S608 - fixed text
        await _read(
            database,
            lambda c: read_quarantined(c, start_ns=0, end_ns=2**63 - 1, limit=10),
        )

    with pytest.raises(StoredRowRefused, match="marketdata_quarantine"):
        _session(configuration, run)


@pytest.mark.req("MKD-007")
def test_items_are_read_by_receipt_within_the_range_and_limit(
    configuration: Configuration,
) -> None:
    trades = [validated(trade(receive=NOW - n * SECOND), NOW) for n in (3, 2, 1, 0)]

    async def run(database: Database) -> list[list[int]]:
        writer = _writer(database)
        for v in trades:
            writer.submit_validated(v)
        await writer.write_batch()
        result = []
        for start, end, limit in (
            (NOW - 3 * SECOND, NOW, 10),
            (NOW - 3 * SECOND, NOW + 1, 2),
            (NOW - 2 * SECOND, NOW - SECOND, 10),
            (NOW + 1, NOW + 1, 10),
        ):

            async def read(
                connection: Connection, s: int = start, e: int = end, n: int = limit
            ) -> tuple[Stored[Trade], ...]:
                return await read_items(
                    connection, Trade, start_ns=s, end_ns=e, limit=n
                )

            stored = await _read(database, read)
            result.append([s.item.receive_time_ns for s in stored])
        return result

    assert _session(configuration, run) == [
        [NOW - 3 * SECOND, NOW - 2 * SECOND, NOW - SECOND],
        [NOW - 3 * SECOND, NOW - 2 * SECOND],
        [NOW - 2 * SECOND],
        [],
    ]


@pytest.mark.parametrize(
    ("kind", "start", "end", "limit"),
    [
        (Trade, -1, 1, 1),
        (Trade, 2, 1, 1),
        (Trade, 0, 1, 0),
        (Trade, 0, 2**63, 1),
        (Trade, 0, 1, True),
        (QuarantineRecord, 0, 1, 1),
    ],
)
def test_a_read_s_range_and_limit_are_checked(
    configuration: Configuration, kind: type, start: object, end: object, limit: object
) -> None:
    async def run(database: Database) -> None:
        await _read(
            database,
            lambda c: read_items(c, kind, start_ns=start, end_ns=end, limit=limit),  # type: ignore[arg-type]
        )

    with pytest.raises(ValueError):
        _session(configuration, run)


@pytest.mark.req("MKD-004", "MKD-007")
def test_an_amount_numeric_cannot_hold_is_counted_in_a_gap_and_written(
    configuration: Configuration,
) -> None:
    huge_trade = trade("1E+40")
    huge = validated(huge_trade)
    fine = validated(trade())
    huge_level = validated(
        BookSnapshot.from_json(
            json.dumps(
                {
                    **common(Stream.BOOK, market()),
                    "bids": [{"price": "100", "quantity": "1E+40"}],
                    "asks": [],
                }
            )
        )
    )

    async def run(
        database: Database,
    ) -> tuple[tuple[Stored[MarketItem], ...], tuple[DataGap, ...]]:
        writer = _writer(database)
        writer.submit_validated(huge)
        writer.submit_validated(fine)
        writer.submit_validated(huge_level)
        assert _kind(await writer.write_batch()) == "SUCCESS"
        assert writer.unwritten_gaps() == ()
        return await _all_items(database, Trade), await _all_gaps(database)

    stored, gaps = _session(configuration, run)
    assert [s.item for s in stored] == [fine.item]
    (book,) = [gap for gap in gaps if gap.stream is Stream.BOOK]
    assert (book.cause, book.records) == (GapCause.NOT_STORABLE, 1)
    (gap,) = [gap for gap in gaps if gap.stream is Stream.TRADES]
    assert (gap.record_kind, gap.venue, gap.market, gap.stream, gap.cause) == (
        RecordKind.VALIDATED_ITEM,
        "example",
        huge_trade.market,
        Stream.TRADES,
        GapCause.NOT_STORABLE,
    )
    assert (gap.records, gap.first_receive_time_ns, gap.last_receive_time_ns) == (
        1,
        NOW,
        NOW,
    )
    assert gap.recorded_time_ns == NOW + 7


@pytest.mark.req("MKD-004", "MKD-007")
def test_a_full_queue_sheds_the_record_into_a_gap_without_waiting(
    configuration: Configuration,
) -> None:
    items = [validated(trade(receive=NOW - n)) for n in range(5)]

    async def run(database: Database) -> tuple[list[bool], tuple[DataGap, ...]]:
        writer = _writer(database, capacity=2, batch_size=2)
        accepted = [writer.submit_validated(v) for v in items]
        assert writer.queued == 2
        await writer.write_batch()
        return accepted, await _all_gaps(database)

    accepted, gaps = _session(configuration, run)
    assert accepted == [True, True, False, False, False]
    (gap,) = gaps
    assert (gap.cause, gap.records) == (GapCause.SHED, 3)
    assert (gap.first_receive_time_ns, gap.last_receive_time_ns) == (NOW - 4, NOW - 2)


def _closed_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port: int = listener.getsockname()[1]
    return port


@pytest.mark.req("ARCH-042", "MKD-004", "MKD-007")
def test_a_database_outage_fails_writes_records_gaps_and_the_hot_path_runs_on(
    database_server: DatabaseServer, database_name: str
) -> None:
    configuration = database_server.configuration(database_name, port=_closed_port())
    sleeps: list[int] = []

    async def sleep_ns(delay_ns: int) -> None:
        sleeps.append(delay_ns)
        await asyncio.sleep(0)

    async def run() -> tuple[int, int, list[str | None], tuple[DataGap, ...]]:
        database = Database(configuration, connect_timeout_seconds=2)
        writer = MarketDataWriter(
            database,
            capacity=3,
            batch_size=2,
            write_timeout_seconds=5,
            retry_delay_ns=3,
            clock_ns=lambda: NOW,
            sleep_ns=sleep_ns,
        )
        outcomes = [_kind(await writer.write_batch())]
        writer.submit_validated(validated(trade()))
        outcomes.append(_kind(await writer.write_batch()))
        task = asyncio.create_task(writer.run())
        # The hot path: hands records over and goes on, whatever the writer meets, until the
        # writer has failed and waited several times.
        handed = 0
        while (writer.unsuccessful_writes < 5 or handed < 50) and handed < 20_000:
            writer.submit_validated(validated(trade(receive=NOW - handed)))
            handed += 1
            await asyncio.sleep(0.001)
        writer.stop()
        await task
        await database.close()
        return handed, writer.unsuccessful_writes, outcomes, writer.unwritten_gaps()

    handed, unsuccessful, outcomes, gaps = asyncio.run(run())
    assert handed < 20_000
    assert outcomes == [None, "FAILURE connection-failed"]
    assert unsuccessful >= 5
    assert len(sleeps) >= 3
    assert set(sleeps) == {3}
    by_cause = {gap.cause: gap.records for gap in gaps}
    # Nothing is lost silently: each record handed over is written or counted in a gap.
    assert sum(by_cause.values()) == handed + 1
    assert by_cause[GapCause.SHED] > 0
    assert set(by_cause) <= {GapCause.SHED, GapCause.STOPPED}


async def _terminate(database_server: DatabaseServer, name: str, allow: bool) -> None:
    def block() -> None:
        with database_server.admin() as admin:
            admin.execute(
                sql.SQL("ALTER DATABASE {} WITH ALLOW_CONNECTIONS {}").format(
                    sql.Identifier(name), sql.SQL("true" if allow else "false")
                )
            )
            if not allow:
                admin.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                    " WHERE datname = %s AND pid <> pg_backend_pid()",
                    (name,),
                )

    await asyncio.to_thread(block)


@pytest.mark.req("ARCH-042", "MKD-007")
def test_records_wait_through_a_short_outage_and_are_written_after_it(
    database_server: DatabaseServer, database_name: str, configuration: Configuration
) -> None:
    before = [validated(trade(receive=NOW - 10 - n)) for n in range(3)]
    during = [validated(trade(receive=NOW - n)) for n in range(4)]

    async def run(
        database: Database,
    ) -> tuple[list[str | None], tuple[Stored[MarketItem], ...], tuple[DataGap, ...]]:
        writer = _writer(database, batch_size=10)
        for v in before:
            writer.submit_validated(v)
        outcomes = [_kind(await writer.write_batch())]
        await _terminate(database_server, database_name, allow=False)
        for v in during:
            writer.submit_validated(v)
        outcomes.append(_kind(await writer.write_batch()))
        outcomes.append(_kind(await writer.write_batch()))
        assert writer.queued == len(during)
        await _terminate(database_server, database_name, allow=True)
        outcomes.append(_kind(await writer.write_batch()))
        assert writer.queued == 0
        return outcomes, await _all_items(database, Trade), await _all_gaps(database)

    outcomes, stored, gaps = _session(configuration, run)
    assert outcomes == [
        "SUCCESS",
        "FAILURE connection-failed",
        "FAILURE connection-failed",
        "SUCCESS",
    ]
    assert sorted(s.item.evidence_id for s in stored) == sorted(
        v.item.evidence_id for v in (*before, *during)
    )
    assert gaps == ()


def _lose_the_commit_answer_once(monkeypatch: pytest.MonkeyPatch) -> None:
    original = psycopg.AsyncConnection.commit
    lost = [False]

    async def commit(self: Connection) -> None:
        await original(self)
        if not lost[0]:
            lost[0] = True
            raise psycopg.OperationalError("the answer to the commit was lost")

    monkeypatch.setattr(psycopg.AsyncConnection, "commit", commit)


@pytest.mark.req("ARCH-042", "MKD-007")
def test_a_batch_whose_commit_is_unknown_is_written_again_and_stored_once(
    configuration: Configuration, monkeypatch: pytest.MonkeyPatch
) -> None:
    items = [validated(trade(receive=NOW - n)) for n in range(3)]
    shed = validated(trade(receive=NOW - 99))

    async def run(
        database: Database,
    ) -> tuple[list[str | None], tuple[Stored[MarketItem], ...], tuple[DataGap, ...]]:
        writer = _writer(database, capacity=3, batch_size=3)
        for v in (*items, shed):
            writer.submit_validated(v)
        _lose_the_commit_answer_once(monkeypatch)
        outcomes = [_kind(await writer.write_batch())]
        assert writer.queued == 3
        outcomes.append(_kind(await writer.write_batch()))
        outcomes.append(_kind(await writer.write_batch()))
        assert writer.unwritten_gaps() == ()
        return outcomes, await _all_items(database, Trade), await _all_gaps(database)

    outcomes, stored, gaps = _session(configuration, run)
    assert outcomes == ["UNKNOWN", "SUCCESS", None]
    assert sorted(s.item.evidence_id for s in stored) == sorted(
        v.item.evidence_id for v in items
    )
    (gap,) = gaps
    assert (gap.cause, gap.records) == (GapCause.SHED, 1)


@pytest.mark.req("ARCH-042", "MKD-004", "MKD-007")
def test_a_batch_the_server_refuses_is_counted_in_a_gap(
    configuration: Configuration,
) -> None:
    items = [validated(trade(receive=NOW - n)) for n in range(2)]

    async def run(database: Database) -> tuple[list[str | None], tuple[DataGap, ...]]:
        writer = _writer(database)
        await _sql(
            database,
            "ALTER TABLE marketdata_trade ADD CONSTRAINT refuse CHECK (price < 0)",
        )
        for v in items:
            writer.submit_validated(v)
        outcomes = [_kind(await writer.write_batch())]
        assert writer.queued == 0
        await _sql(database, "ALTER TABLE marketdata_trade DROP CONSTRAINT refuse")
        outcomes.append(_kind(await writer.write_batch()))
        return outcomes, await _all_gaps(database)

    outcomes, gaps = _session(configuration, run)
    assert outcomes == ["FAILURE server-error", "SUCCESS"]
    (gap,) = gaps
    assert (gap.cause, gap.records, gap.record_kind) == (
        GapCause.WRITE_FAILED,
        2,
        RecordKind.VALIDATED_ITEM,
    )


@pytest.mark.req("MKD-004", "MKD-007")
def test_a_table_whose_contracts_are_not_the_code_s_stops_the_writer(
    configuration: Configuration,
) -> None:
    async def run(database: Database) -> tuple[DataGap, ...]:
        await _sql(
            database,
            "UPDATE atp_table_contract SET contract_version = '2.0'"
            " WHERE table_name = 'marketdata_ticker' AND contract_id = 'atp.marketdata.ticker'",
        )
        writer = _writer(database)
        writer.submit_validated(validated(trade()))
        with pytest.raises(TableContractMismatch, match="marketdata_ticker"):
            await writer.write_batch()
        return writer.unwritten_gaps()

    (gap,) = _session(configuration, run)
    assert (gap.cause, gap.records) == (GapCause.WRITE_FAILED, 1)


@pytest.mark.req("MKD-004", "MKD-007")
def test_records_left_when_the_writer_stops_are_counted(
    configuration: Configuration, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run(database: Database) -> tuple[bool, tuple[DataGap, ...]]:
        writer = _writer(database, batch_size=2)
        writer.submit_validated(validated(trade(receive=NOW - 1)))
        writer.submit_validated(validated(trade(receive=NOW - 2)))
        _lose_the_commit_answer_once(monkeypatch)
        assert _kind(await writer.write_batch()) == "UNKNOWN"
        writer.stop()
        after = writer.submit_validated(validated(trade(receive=NOW - 3)))
        return after, writer.unwritten_gaps()

    after, gaps = _session(configuration, run)
    assert after is False
    assert sorted((gap.cause.value, gap.records) for gap in gaps) == sorted(
        [(GapCause.WRITE_UNKNOWN.value, 2), (GapCause.STOPPED.value, 1)]
    )


@pytest.mark.req("MKD-007")
def test_a_stopped_writer_writes_what_is_queued_then_returns(
    configuration: Configuration,
) -> None:
    items = [validated(trade(receive=NOW - n)) for n in range(7)]

    async def run(database: Database) -> tuple[int, tuple[DataGap, ...]]:
        writer = _writer(database, batch_size=3)
        for v in items:
            writer.submit_validated(v)
        writer.stop()
        await writer.run()
        return len(await _all_items(database, Trade)), writer.unwritten_gaps()

    assert _session(configuration, run) == (7, ())


@pytest.mark.parametrize(
    "options",
    [
        {"capacity": 0},
        {"capacity": 10_000_001},
        {"batch_size": 0},
        {"batch_size": 101},
        {"write_timeout_seconds": 0},
        {"retry_delay_ns": 0},
        {"retry_delay_ns": 1.5},
        {"capacity": True},
    ],
)
def test_a_writer_s_settings_are_checked(options: dict[str, object]) -> None:
    settings: dict[str, object] = {
        "capacity": 100,
        "batch_size": 10,
        "write_timeout_seconds": 5,
        "retry_delay_ns": 1,
        **options,
    }
    with pytest.raises(ValueError):
        MarketDataWriter(
            Database.__new__(Database),
            clock_ns=lambda: NOW,
            sleep_ns=_never,
            **settings,  # type: ignore[arg-type]
        )


@pytest.mark.req("MKD-004")
def test_gaps_merge_by_record_kind_venue_market_stream_and_cause(
    configuration: Configuration,
) -> None:
    spot = validated(trade(receive=NOW - 5))
    other = Trade.from_json(
        json.dumps(
            {
                **common(Stream.TRADES, market(venue="other"), receive=NOW - 1),
                "price": "1",
                "quantity": "1",
            }
        )
    )

    async def run(database: Database) -> tuple[DataGap, ...]:
        writer = _writer(database, capacity=1, batch_size=1)
        writer.submit_validated(validated(trade()))
        for _ in range(2):
            writer.submit_validated(spot)
        writer.submit_validated(validated(other))
        return writer.unwritten_gaps()

    gaps = [gap for gap in _session(configuration, run) if gap.cause is GapCause.SHED]
    assert sorted((gap.venue, gap.records) for gap in gaps) == [
        ("example", 2),
        ("other", 1),
    ]
    assert len({gap.gap_id for gap in gaps}) == 2


def _lose_the_commit_before_it_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    original = psycopg.AsyncConnection.commit
    lost = [False]

    async def commit(self: Connection) -> None:
        if not lost[0]:
            lost[0] = True
            raise psycopg.OperationalError(
                "the connection broke as the commit was sent"
            )
        await original(self)

    monkeypatch.setattr(psycopg.AsyncConnection, "commit", commit)


@pytest.mark.req("ARCH-042", "MKD-004")
def test_gaps_written_in_a_transaction_whose_result_is_unknown_are_written_again(
    configuration: Configuration, monkeypatch: pytest.MonkeyPatch
) -> None:
    items = [validated(trade(receive=NOW - n)) for n in range(2)]
    shed = validated(trade(receive=NOW - 50))

    async def run(
        database: Database,
    ) -> tuple[list[str | None], int, tuple[DataGap, ...]]:
        writer = _writer(database, capacity=2, batch_size=2)
        for v in (*items, shed):
            writer.submit_validated(v)
        _lose_the_commit_before_it_is_sent(monkeypatch)
        outcomes = [_kind(await writer.write_batch())]
        outcomes.append(_kind(await writer.write_batch()))
        assert writer.unwritten_gaps() == ()
        return (
            outcomes,
            len(await _all_items(database, Trade)),
            await _all_gaps(database),
        )

    outcomes, stored, gaps = _session(configuration, run)
    assert outcomes == ["UNKNOWN", "SUCCESS"]
    assert stored == 2
    (gap,) = gaps
    assert (gap.cause, gap.records) == (GapCause.SHED, 1)


@pytest.mark.req("ARCH-042", "MKD-004")
def test_a_write_cancelled_in_its_transaction_counts_its_records_as_unknown(
    database_server: DatabaseServer, configuration: Configuration
) -> None:
    items = [validated(trade(receive=NOW - n)) for n in range(3)]

    async def run(database: Database) -> tuple[DataGap, ...]:
        writer = _writer(database)
        for v in items:
            writer.submit_validated(v)
        # Another session holds the table, so the batch's insert waits there.
        database_name = configuration.environment.database
        assert database_name is not None
        blocker = await asyncio.to_thread(database_server.connect, database_name.name)
        await asyncio.to_thread(
            blocker.execute, "LOCK TABLE marketdata_trade IN ACCESS EXCLUSIVE MODE"
        )
        task = asyncio.create_task(writer.write_batch())
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.to_thread(blocker.rollback)
        await asyncio.to_thread(blocker.close)
        return writer.unwritten_gaps()

    (gap,) = _session(configuration, run)
    assert (gap.cause, gap.records) == (GapCause.WRITE_UNKNOWN, 3)


def _causes(gaps: tuple[DataGap, ...]) -> set[tuple[GapCause, int]]:
    return {(gap.cause, gap.records) for gap in gaps}


@pytest.mark.req("ARCH-042", "MKD-004")
def test_a_cancelled_write_keeps_the_gaps_it_carried(
    database_server: DatabaseServer, configuration: Configuration
) -> None:
    async def run(database: Database) -> tuple[DataGap, ...]:
        writer = _writer(database, capacity=2, batch_size=2)
        for n in range(3):
            writer.submit_validated(validated(trade(receive=NOW - n)))
        database_name = configuration.environment.database
        assert database_name is not None
        blocker = await asyncio.to_thread(database_server.connect, database_name.name)
        await asyncio.to_thread(
            blocker.execute, "LOCK TABLE marketdata_trade IN ACCESS EXCLUSIVE MODE"
        )
        task = asyncio.create_task(writer.write_batch())
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.to_thread(blocker.rollback)
        await asyncio.to_thread(blocker.close)
        return writer.unwritten_gaps()

    gaps = _session(configuration, run)
    assert _causes(gaps) == {(GapCause.SHED, 1), (GapCause.WRITE_UNKNOWN, 2)}


@pytest.mark.req("MKD-004", "MKD-007")
def test_a_write_the_tables_check_refuses_keeps_the_gaps_it_carried(
    configuration: Configuration,
) -> None:
    async def run(database: Database) -> tuple[DataGap, ...]:
        await _sql(
            database,
            "UPDATE atp_table_contract SET contract_version = '2.0'"
            " WHERE table_name = 'marketdata_ticker' AND contract_id = 'atp.marketdata.ticker'",
        )
        writer = _writer(database, capacity=2, batch_size=2)
        for n in range(3):
            writer.submit_validated(validated(trade(receive=NOW - n)))
        with pytest.raises(TableContractMismatch):
            await writer.write_batch()
        return writer.unwritten_gaps()

    gaps = _session(configuration, run)
    assert _causes(gaps) == {(GapCause.SHED, 1), (GapCause.WRITE_FAILED, 2)}


@pytest.mark.req("MKD-004", "MKD-007")
def test_a_gap_opened_while_a_refused_write_waits_is_merged_with_the_gaps_it_carried(
    database_server: DatabaseServer, configuration: Configuration
) -> None:
    recorded = iter(range(NOW + 1, NOW + 100))

    async def run(database: Database) -> tuple[DataGap, ...]:
        writer = MarketDataWriter(
            database,
            capacity=1,
            batch_size=1,
            write_timeout_seconds=10,
            retry_delay_ns=1,
            clock_ns=lambda: next(recorded),
            sleep_ns=_never,
        )
        writer.submit_validated(validated(trade(receive=NOW - 10)))
        writer.submit_validated(validated(trade(receive=NOW - 20)))  # shed, NOW + 1
        database_name = configuration.environment.database
        assert database_name is not None
        blocker = await asyncio.to_thread(database_server.connect, database_name.name)
        await asyncio.to_thread(
            blocker.execute, "LOCK TABLE atp_table_contract IN ACCESS EXCLUSIVE MODE"
        )
        await asyncio.to_thread(
            blocker.execute,
            "UPDATE atp_table_contract SET contract_version = '2.0'"
            " WHERE table_name = 'marketdata_ticker' AND contract_id = 'atp.marketdata.ticker'",
        )
        task = asyncio.create_task(writer.write_batch())
        await asyncio.sleep(0.5)
        # While the write waits for the tables' contracts: one record queued, one shed.
        writer.submit_validated(validated(trade(receive=NOW - 5)))
        writer.submit_validated(validated(trade(receive=NOW - 30)))  # shed, NOW + 2
        await asyncio.to_thread(blocker.commit)
        await asyncio.to_thread(blocker.close)
        with pytest.raises(TableContractMismatch):
            await task
        return writer.unwritten_gaps()

    gaps = {gap.cause: gap for gap in _session(configuration, run)}
    assert set(gaps) == {GapCause.SHED, GapCause.WRITE_FAILED, GapCause.STOPPED}
    shed = gaps[GapCause.SHED]
    assert (shed.records, shed.first_receive_time_ns, shed.last_receive_time_ns) == (
        2,
        NOW - 30,
        NOW - 20,
    )
    assert shed.recorded_time_ns == NOW + 1
    assert gaps[GapCause.WRITE_FAILED].records == gaps[GapCause.STOPPED].records == 1


@pytest.mark.req("ARCH-042", "MKD-004")
def test_gaps_written_in_a_transaction_whose_result_is_unknown_are_reported_at_stop(
    configuration: Configuration, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run(
        database: Database,
    ) -> tuple[str | None, tuple[DataGap, ...], tuple[DataGap, ...]]:
        writer = _writer(database, capacity=2, batch_size=2)
        for n in range(3):
            writer.submit_validated(validated(trade(receive=NOW - n)))
        _lose_the_commit_before_it_is_sent(monkeypatch)
        outcome = _kind(await writer.write_batch())
        writer.stop()
        return outcome, writer.unwritten_gaps(), writer.unwritten_gaps()

    outcome, gaps, again = _session(configuration, run)
    assert outcome == "UNKNOWN"
    assert _causes(gaps) == {(GapCause.SHED, 1), (GapCause.WRITE_UNKNOWN, 2)}
    # Asked again, the writer gives the same gaps: none is lost by being reported.
    assert again == gaps


@pytest.mark.req("MKD-007")
def test_a_table_whose_contracts_are_not_the_code_s_is_not_read(
    configuration: Configuration,
) -> None:
    async def run(database: Database) -> None:
        await _sql(
            database,
            "UPDATE atp_table_contract SET contract_version = '1.1'"
            " WHERE table_name = 'marketdata_trade' AND contract_id = 'atp.marketdata.trade'",
        )
        await _all_items(database, Trade)

    with pytest.raises(TableContractMismatch, match="marketdata_trade"):
        _session(configuration, run)
