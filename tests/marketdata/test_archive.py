"""SYS-02's retention and archive (MKD-007, TEC-006, TEC-012, V-18; the Stage 2 plan's U6 and
D6), on a real PostgreSQL 16 with TimescaleDB (TEC-009)."""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import socket
from collections.abc import Awaitable, Callable
from pathlib import Path

import duckdb
import psycopg
import pytest

from atp.config import Configuration
from atp.contracts import Outcome
from atp.marketdata import (
    ARCHIVE_FORM,
    DAY_NS,
    RETENTION_DAYS,
    ArchiveRefused,
    BookSnapshot,
    DataGap,
    MarketDataValidator,
    MarketDataWriter,
    MarketItem,
    OhlcvBar,
    QuarantineRecord,
    RetentionResult,
    Stored,
    StoredQuarantine,
    StoredRowRefused,
    Trade,
    UntranslatableInput,
    Validated,
    market_data_migrations,
    read_archive,
    read_gaps,
    read_items,
    read_quarantined,
    read_untranslatable,
    retain,
)
from atp.storage import Connection, Database, StorageFailure, migrate
from tests.conftest import DatabaseServer
from tests.marketdata.conftest import LIMITS, LINEAGE, NOW, items, trade, validated

OLD = NOW - (RETENTION_DAYS + 1) * DAY_NS
"""A receipt time whose whole day is older than V-18 at NOW."""
KEPT = NOW - RETENTION_DAYS * DAY_NS
"""A receipt time whose day ends after V-18 at NOW."""
ARCHIVED = ("marketdata_ohlcv_bar", "marketdata_trade", "marketdata_book_snapshot")


def _day(time_ns: int) -> datetime.date:
    return datetime.date(1970, 1, 1) + datetime.timedelta(days=time_ns // DAY_NS)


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


async def _never(_delay_ns: int) -> None:
    msg = "the test drives the writer itself"
    raise AssertionError(msg)


def _session[T](
    configuration: Configuration, run: Callable[[Database], Awaitable[T]]
) -> T:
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


async def _write(database: Database, records: list[Validated[MarketItem]]) -> None:
    writer = MarketDataWriter(
        database,
        capacity=1_000,
        batch_size=1_000,
        write_timeout_seconds=30,
        retry_delay_ns=1,
        clock_ns=lambda: NOW,
        sleep_ns=_never,
    )
    for record in records:
        assert writer.submit_validated(record)
    outcome = await writer.write_batch()
    assert outcome is not None
    _value(outcome)


def _old_and_recent() -> tuple[
    list[Validated[MarketItem]], list[Validated[MarketItem]]
]:
    old = [validated(item, OLD) for item in items(OLD)]
    recent = [validated(item, KEPT) for item in items(KEPT)]
    return old, recent


async def _count(database: Database, table: str) -> int:
    async def run(connection: Connection) -> int:
        cursor = await connection.execute(f"SELECT count(*) FROM {table}".encode())  # noqa: S608 - a fixed table name
        row = await cursor.fetchone()
        assert row is not None
        return int(row[0])

    return _value(await database.transaction(run, timeout_seconds=10))


async def _retain(
    database: Database, directory: Path | str | None
) -> tuple[RetentionResult, ...]:
    return await retain(
        database,
        archive_directory=None if directory is None else str(directory),
        now_ns=NOW,
        timeout_seconds=60,
    )


def _as_stored(
    records: list[Validated[MarketItem]], kind: type
) -> list[tuple[object, ...]]:
    return sorted(
        (
            (r.item.receive_time_ns, r.item.evidence_id),
            r.item,
            r.assessment,
            r.validation_version,
        )
        for r in records
        if type(r.item) is kind
    )


def _stored(stored: tuple[Stored[MarketItem], ...]) -> list[tuple[object, ...]]:
    return sorted(
        (
            (s.item.receive_time_ns, s.item.evidence_id),
            s.item,
            s.assessment,
            s.validation_version,
        )
        for s in stored
    )


type _Remaining = tuple[
    dict[type[MarketItem], tuple[Stored[MarketItem], ...]],
    tuple[StoredQuarantine, ...],
    tuple[UntranslatableInput, ...],
    tuple[DataGap, ...],
]


@pytest.mark.req("MKD-007", "TEC-006", "TEC-012")
def test_days_older_than_v18_are_archived_verified_and_dropped(
    configuration: Configuration, tmp_path: Path
) -> None:
    old, recent = _old_and_recent()
    impossible = trade("0", receive=OLD)
    record = MarketDataValidator(LIMITS).validate(
        impossible, now_ns=OLD, drifting_venues=frozenset()
    )
    assert isinstance(record, QuarantineRecord)
    untranslatable = UntranslatableInput.from_json(
        json.dumps(
            {
                "venue": "example",
                "stream": "trades",
                "lineage": LINEAGE,
                "receive_time_ns": OLD,
                "cause": "malformed",
                "content_sha256": "1" * 64,
                "content_length": 3,
            }
        )
    )
    huge = validated(trade("1E+40", receive=OLD), OLD)

    async def run(
        database: Database,
    ) -> tuple[
        tuple[RetentionResult, ...],
        tuple[RetentionResult, ...],
        _Remaining,
    ]:
        writer = MarketDataWriter(
            database,
            capacity=1_000,
            batch_size=1_000,
            write_timeout_seconds=30,
            retry_delay_ns=1,
            clock_ns=lambda: OLD,
            sleep_ns=_never,
        )
        for r in (*old, *recent, huge):
            writer.submit_validated(r)
        writer.submit_quarantined(impossible, record)
        writer.submit_untranslatable(untranslatable)
        written = await writer.write_batch()
        assert written is not None
        _value(written)
        results = await _retain(database, tmp_path)
        again = await _retain(database, tmp_path)
        end = 2**63 - 1

        async def remaining(connection: Connection) -> _Remaining:
            return (
                {
                    kind: await read_items(
                        connection, kind, start_ns=0, end_ns=end, limit=1_000
                    )
                    for kind in {type(r.item) for r in (*old, *recent)}
                },
                await read_quarantined(connection, start_ns=0, end_ns=end, limit=1_000),
                await read_untranslatable(
                    connection, start_ns=0, end_ns=end, limit=1_000
                ),
                await read_gaps(connection, start_ns=0, end_ns=end, limit=1_000),
            )

        return (
            results,
            again,
            _value(await database.transaction(remaining, timeout_seconds=10)),
        )

    results, again, (left, quarantined, untranslatables, gaps) = _session(
        configuration, run
    )
    day = _day(OLD)
    assert all(result.day == day for result in results)
    by_table = {result.table: result for result in results}
    assert set(by_table) == {
        "marketdata_market_metadata",
        "marketdata_ticker",
        "marketdata_trade",
        "marketdata_book_snapshot",
        "marketdata_book_update",
        "marketdata_ohlcv_bar",
        "marketdata_funding_rate",
        "marketdata_venue_state",
        "marketdata_quarantine",
        "marketdata_untranslatable_input",
    }
    for table, result in by_table.items():
        assert result.dropped, result
        assert result.kept_because is None
        if table in ARCHIVED:
            assert result.archived_to == tmp_path / table / f"{day.isoformat()}.parquet"
            assert result.archived_to.is_file()
        else:
            assert result.archived_to is None
    assert again == ()
    # Only the recent rows are left; the gaps are kept whatever their age.
    for kind, stored in left.items():
        assert _stored(stored) == _as_stored(recent, kind)
    assert quarantined == ()
    assert untranslatables == ()
    assert [(gap.cause.value, gap.first_receive_time_ns) for gap in gaps] == [
        ("not-storable", OLD)
    ]
    # Each archive gives back the day's items as they were stored.
    for kind, table in (
        (Trade, "marketdata_trade"),
        (OhlcvBar, "marketdata_ohlcv_bar"),
        (BookSnapshot, "marketdata_book_snapshot"),
    ):
        archived = read_archive(tmp_path / table / f"{day.isoformat()}.parquet", kind)
        assert _stored(archived) == _as_stored(old, kind)
    # No partial file is left behind.
    assert sorted(path.name for path in tmp_path.rglob("*")) == sorted(
        [*ARCHIVED, *(f"{day.isoformat()}.parquet",) * 3]
    )


@pytest.mark.req("MKD-007", "TEC-012")
def test_an_archive_names_its_form_table_contracts_day_and_rows(
    configuration: Configuration, tmp_path: Path
) -> None:
    old, _recent = _old_and_recent()

    async def run(database: Database) -> None:
        await _write(database, old)
        await _retain(database, tmp_path)

    _session(configuration, run)
    path = tmp_path / "marketdata_trade" / f"{_day(OLD).isoformat()}.parquet"
    connection = duckdb.connect()
    metadata = {
        bytes(key).decode(): bytes(value).decode()
        for key, value in connection.execute(
            "SELECT key, value FROM parquet_kv_metadata(?)", [str(path)]
        ).fetchall()
    }
    assert metadata == {
        "atp_form": ARCHIVE_FORM,
        "atp_table": "marketdata_trade",
        "atp_contracts": json.dumps(
            [["atp.marketdata.quality", "1.0"], ["atp.marketdata.trade", "1.0"]]
        ),
        "atp_day": _day(OLD).isoformat(),
        "atp_rows": "2",
    }
    types = {
        str(name): str(kind)
        for name, kind, *_rest in connection.execute(
            "DESCRIBE SELECT * FROM read_parquet(?)", [str(path)]
        ).fetchall()
    }
    # Amounts are their text (N6); times and counts whole numbers.
    assert types["price"] == "VARCHAR"
    assert types["quantity"] == "VARCHAR"
    assert types["receive_time_ns"] == "BIGINT"
    assert types["quality_score"] == "SMALLINT"
    prices = sorted(
        str(price)
        for (price,) in connection.execute(
            "SELECT price FROM read_parquet(?)", [str(path)]
        ).fetchall()
    )
    assert prices == ["0.000000000000000000000000000000001", "100.50"]
    snapshot = (
        tmp_path / "marketdata_book_snapshot" / f"{_day(OLD).isoformat()}.parquet"
    )
    assert {
        str(name): str(kind)
        for name, kind, *_rest in connection.execute(
            "DESCRIBE SELECT * FROM read_parquet(?)", [str(snapshot)]
        ).fetchall()
    }["bid_prices"] == "VARCHAR[]"
    connection.close()


@pytest.mark.req("TEC-012")
def test_a_day_that_ends_within_v18_is_kept(
    configuration: Configuration, tmp_path: Path
) -> None:
    _old, recent = _old_and_recent()

    async def run(database: Database) -> tuple[tuple[RetentionResult, ...], int]:
        await _write(database, recent)
        return await _retain(database, tmp_path), await _count(
            database, "marketdata_trade"
        )

    assert _session(configuration, run) == ((), 2)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.req("MKD-007", "TEC-012")
def test_without_an_archive_directory_the_archived_tables_keep_their_days(
    configuration: Configuration,
) -> None:
    old, _recent = _old_and_recent()

    async def run(database: Database) -> tuple[tuple[RetentionResult, ...], int, int]:
        await _write(database, old)
        results = await _retain(database, None)
        return (
            results,
            await _count(database, "marketdata_trade"),
            await _count(database, "marketdata_ticker"),
        )

    results, trades, tickers = _session(configuration, run)
    by_table = {result.table: result for result in results}
    for table in ARCHIVED:
        assert not by_table[table].dropped
        assert by_table[table].kept_because == "no archive directory is configured"
    assert by_table["marketdata_ticker"].dropped
    assert (trades, tickers) == (2, 0)


@pytest.mark.req("MKD-007", "TEC-012")
def test_a_table_whose_recorded_contracts_are_not_the_code_s_keeps_its_days(
    configuration: Configuration, tmp_path: Path
) -> None:
    old, _recent = _old_and_recent()

    async def change(connection: Connection) -> None:
        await connection.execute(
            "UPDATE atp_table_contract SET contract_version = '2.0'"
            " WHERE table_name IN ('marketdata_trade', 'marketdata_ticker')"
        )

    async def run(
        database: Database,
    ) -> tuple[tuple[RetentionResult, ...], tuple[int, int], tuple[int, int]]:
        await _write(database, old)
        before = (
            await _count(database, "marketdata_trade"),
            await _count(database, "marketdata_ticker"),
        )
        _value(await database.transaction(change, timeout_seconds=10))
        results = await _retain(database, tmp_path)
        after = (
            await _count(database, "marketdata_trade"),
            await _count(database, "marketdata_ticker"),
        )
        return results, before, after

    results, before, after = _session(configuration, run)
    by_table = {result.table: result for result in results}
    for table in ("marketdata_trade", "marketdata_ticker"):
        assert by_table[table] == RetentionResult(
            table,
            _day(OLD),
            None,
            False,
            "the table's recorded contracts are not the code's",
        )
    assert after == before
    assert before[0] > 0
    assert before[1] > 0
    assert not (tmp_path / "marketdata_trade").exists()
    assert by_table["marketdata_ohlcv_bar"].dropped


def _lose_a_commit(
    monkeypatch: pytest.MonkeyPatch, number: int, error: BaseException | None
) -> None:
    """The `number`th commit from now does not commit: it raises `error`, or, when that is
    None, waits without an answer."""
    original = psycopg.AsyncConnection.commit
    commits = [0]

    async def commit(self: Connection) -> None:
        commits[0] += 1
        if commits[0] != number:
            await original(self)
        elif error is not None:
            raise error
        else:
            await asyncio.sleep(60)

    monkeypatch.setattr(psycopg.AsyncConnection, "commit", commit)


@pytest.mark.req("ARCH-042", "MKD-007")
@pytest.mark.parametrize(
    ("error", "dropped", "reason"),
    [
        (
            psycopg.OperationalError("the connection broke as the commit was sent"),
            None,
            "the transaction's result is unknown",
        ),
        (None, None, "the transaction's commit timed out"),
        (
            psycopg.errors.SerializationFailure("refused"),
            False,
            "the transaction failed (server-error)",
        ),
    ],
)
def test_a_drop_not_known_to_be_done_is_reported_so_with_its_archive(
    configuration: Configuration,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException | None,
    dropped: bool | None,
    reason: str,
) -> None:
    async def run(database: Database) -> tuple[RetentionResult, ...]:
        await _write(database, [validated(trade(receive=OLD), OLD)])
        # The first commit is the listing's; the second, the day's archive and drop.
        _lose_a_commit(monkeypatch, 2, error)
        unknown = await retain(
            database, archive_directory=str(tmp_path), now_ns=NOW, timeout_seconds=10
        )
        again = await _retain(database, tmp_path)
        return unknown + again

    unknown, again = _session(configuration, run)
    final = tmp_path / "marketdata_trade" / f"{_day(OLD).isoformat()}.parquet"
    assert unknown == RetentionResult(
        "marketdata_trade", _day(OLD), final, dropped, reason
    )
    assert again == RetentionResult("marketdata_trade", _day(OLD), final, True, None)


@pytest.mark.req("MKD-007", "TEC-012")
def test_an_archive_that_cannot_be_written_keeps_the_day_s_rows(
    configuration: Configuration, tmp_path: Path
) -> None:
    old, _recent = _old_and_recent()
    not_a_directory = tmp_path / "file"
    not_a_directory.write_text("not a directory", encoding="utf-8")

    async def run(database: Database) -> tuple[tuple[RetentionResult, ...], int, int]:
        await _write(database, old)
        results = await _retain(database, not_a_directory)
        return (
            results,
            await _count(database, "marketdata_trade"),
            await _count(database, "marketdata_ohlcv_bar"),
        )

    results, trades, bars = _session(configuration, run)
    by_table = {result.table: result for result in results}
    for table in ARCHIVED:
        assert not by_table[table].dropped
        assert by_table[table].archived_to is None
        assert by_table[table].kept_because == (
            f"the archive failed: {table}: the archive directory does not exist, or is not"
            " a directory"
        )
    assert (trades, bars) == (2, 2)
    assert not_a_directory.read_text(encoding="utf-8") == "not a directory"


@pytest.mark.req("MKD-007", "TEC-012")
def test_a_missing_archive_directory_is_not_created_and_the_rows_are_kept(
    configuration: Configuration, tmp_path: Path
) -> None:
    old, _recent = _old_and_recent()
    missing = tmp_path / "unmounted" / "archive"

    async def run(database: Database) -> tuple[tuple[RetentionResult, ...], int]:
        await _write(database, old)
        return await _retain(database, missing), await _count(
            database, "marketdata_trade"
        )

    results, trades = _session(configuration, run)
    by_table = {result.table: result for result in results}
    for table in ARCHIVED:
        assert not by_table[table].dropped
        assert by_table[table].kept_because == (
            f"the archive failed: {table}: the archive directory does not exist, or is not"
            " a directory"
        )
    assert trades == 2
    assert not (tmp_path / "unmounted").exists()


@pytest.mark.req("MKD-007", "TEC-012")
def test_a_table_directory_that_cannot_be_made_keeps_the_day_s_rows(
    configuration: Configuration, tmp_path: Path
) -> None:
    old, _recent = _old_and_recent()
    (tmp_path / "marketdata_trade").write_text("not a directory", encoding="utf-8")

    async def run(database: Database) -> tuple[tuple[RetentionResult, ...], int]:
        await _write(database, old)
        return await _retain(database, tmp_path), await _count(
            database, "marketdata_trade"
        )

    results, trades = _session(configuration, run)
    by_table = {result.table: result for result in results}
    assert by_table["marketdata_trade"].kept_because == (
        "the archive failed: FileExistsError"
    )
    assert by_table["marketdata_ohlcv_bar"].dropped
    assert trades == 2


def _observe_syncs(
    database_server: DatabaseServer,
    configuration: Configuration,
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[str, int]]:
    """Each path the archive makes durable, with how many chunks were held exclusively at that
    moment, as a chunk's drop holds it until its transaction ends (Linux's /proc names an open
    file's path)."""
    database = configuration.environment.database
    assert database is not None
    synced: list[tuple[str, int]] = []
    fsync = os.fsync

    def observing(descriptor: int) -> None:
        path = os.readlink(f"/proc/self/fd/{descriptor}")
        with database_server.connect(database.name) as other:
            row = other.execute(
                "SELECT count(*) FROM pg_locks l JOIN pg_class c ON c.oid = l.relation"
                " WHERE l.mode = 'AccessExclusiveLock' AND l.granted"
                " AND c.relname LIKE '\\_hyper\\_%'"
            ).fetchone()
        assert row is not None
        held = row[0]
        assert isinstance(held, int)
        synced.append((path, held))
        fsync(descriptor)

    monkeypatch.setattr(os, "fsync", observing)
    return synced


@pytest.mark.req("MKD-007", "TEC-012")
def test_an_archive_is_made_durable_before_its_day_is_dropped(
    database_server: DatabaseServer,
    configuration: Configuration,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old, _recent = _old_and_recent()
    day = _day(OLD).isoformat()
    archive = tmp_path.resolve()
    synced = _observe_syncs(database_server, configuration, monkeypatch)

    async def run(database: Database) -> tuple[list[tuple[str, int]], int]:
        await _write(database, old)
        first = await _retain(database, tmp_path)
        assert all(r.dropped for r in first if r.table in ARCHIVED)
        written = list(synced)
        synced.clear()
        # The same rows again: the archive already written is kept, and made durable again
        # before the day is dropped.
        await _write(database, old)
        second = await _retain(database, tmp_path)
        assert all(r.dropped for r in second if r.table in ARCHIVED)
        return written, await _count(database, "marketdata_trade")

    written, trades = _session(configuration, run)
    kept = list(synced)
    assert trades == 0
    for table in ARCHIVED:
        directory = archive / table
        final = str(directory / f"{day}.parquet")
        partial = str(directory / f".{day}.parquet.partial")
        for path in (partial, final, str(directory), str(archive)):
            assert (path, 0) in written, path
        for path in (final, str(directory), str(archive)):
            assert (path, 0) in kept, path
    # No path is made durable while a day's drop holds its chunk.
    assert all(held == 0 for _path, held in [*written, *kept])


@pytest.mark.req("MKD-004", "MKD-007")
def test_a_row_its_contract_refuses_keeps_its_day(
    configuration: Configuration, tmp_path: Path
) -> None:
    old, _recent = _old_and_recent()

    async def run(database: Database) -> tuple[tuple[RetentionResult, ...], int]:
        await _write(database, old)

        async def corrupt(connection: Connection) -> None:
            await connection.execute(
                "UPDATE marketdata_trade SET price = 'NaN' WHERE price = 100.50"
            )

        _value(await database.transaction(corrupt, timeout_seconds=10))
        return await _retain(database, tmp_path), await _count(
            database, "marketdata_trade"
        )

    results, trades = _session(configuration, run)
    by_table = {result.table: result for result in results}
    trade_result = by_table["marketdata_trade"]
    assert not trade_result.dropped
    assert (trade_result.kept_because or "").startswith(
        "the archive failed: marketdata_trade: a stored row is refused when read"
    )
    assert "NaN" not in (trade_result.kept_because or "")
    assert trades == 2
    assert by_table["marketdata_ohlcv_bar"].dropped
    assert list((tmp_path / "marketdata_trade").iterdir()) == []


@pytest.mark.req("MKD-007")
def test_an_archive_already_written_is_kept_only_if_it_is_the_day_s_rows(
    configuration: Configuration, tmp_path: Path
) -> None:
    old, _recent = _old_and_recent()
    extra = validated(trade("7", receive=OLD + 1), OLD + 1)
    day = _day(OLD).isoformat()

    async def run(
        database: Database,
    ) -> tuple[
        tuple[RetentionResult, ...],
        tuple[RetentionResult, ...],
        tuple[RetentionResult, ...],
        bool,
        int,
    ]:
        await _write(database, old)
        first = await _retain(database, tmp_path)
        written = (tmp_path / "marketdata_trade" / f"{day}.parquet").read_bytes()
        # The same rows again: as if the day had not been dropped after its archive.
        await _write(database, old)
        second = await _retain(database, tmp_path)
        # Rows that differ from the archive: it is not overwritten, and the day is kept.
        await _write(database, [*old, extra])
        third = await _retain(database, tmp_path)
        unchanged = (
            tmp_path / "marketdata_trade" / f"{day}.parquet"
        ).read_bytes() == written
        return (
            first,
            second,
            third,
            unchanged,
            await _count(database, "marketdata_trade"),
        )

    first, second, third, unchanged, trades = _session(configuration, run)
    for results in (first, second):
        assert {
            r.table: r.dropped for r in results if r.table in ARCHIVED
        } == dict.fromkeys(ARCHIVED, True)
    by_table = {r.table: r for r in third}
    assert not by_table["marketdata_trade"].dropped
    assert by_table["marketdata_trade"].kept_because == (
        f"the archive failed: marketdata_trade: the archive of {day} differs from the"
        " database's rows"
    )
    assert unchanged is True
    assert trades == 3


class _KeptOpen:
    """A DuckDB connection whose `close` leaves it open, so that a test can read it after."""

    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self.connection = connection

    def __getattr__(self, name: str) -> object:
        return getattr(self.connection, name)

    def close(self) -> None:
        return None


@pytest.mark.req("MKD-007")
def test_the_archive_s_duckdb_fetches_no_extension(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[duckdb.DuckDBPyConnection] = []
    connect = duckdb.connect

    def keeping(*arguments: object, **settings: object) -> _KeptOpen:
        connection = connect(*arguments, **settings)  # type: ignore[arg-type]
        opened.append(connection)
        return _KeptOpen(connection)

    monkeypatch.setattr(duckdb, "connect", keeping)
    not_an_archive = tmp_path / "x.parquet"
    not_an_archive.write_bytes(b"not a parquet file")
    with pytest.raises((ArchiveRefused, duckdb.Error)):
        read_archive(not_an_archive, Trade)
    (connection,) = opened
    settings = connection.execute(
        "SELECT current_setting('autoinstall_known_extensions'),"
        " current_setting('autoload_known_extensions')"
    ).fetchone()
    connection.close()
    assert settings == (False, False)


@pytest.mark.req("MKD-007")
def test_an_archive_file_is_read_only_in_its_own_form(
    configuration: Configuration, tmp_path: Path
) -> None:
    old, _recent = _old_and_recent()

    async def run(database: Database) -> None:
        await _write(database, old)
        await _retain(database, tmp_path)

    _session(configuration, run)
    day = _day(OLD).isoformat()
    trades = tmp_path / "marketdata_trade" / f"{day}.parquet"
    with pytest.raises(ArchiveRefused, match="marketdata_ohlcv_bar"):
        read_archive(trades, OhlcvBar)
    with pytest.raises(ValueError, match="by their contract"):
        read_archive(trades, QuarantineRecord)  # type: ignore[type-var]
    connection = duckdb.connect()
    plain = tmp_path / "plain.parquet"
    connection.execute(
        "COPY (SELECT * FROM read_parquet(?)) TO ? (FORMAT parquet)",
        [str(trades), str(plain)],
    )
    with pytest.raises(ArchiveRefused, match="not this table's"):
        read_archive(plain, Trade)
    doubled = tmp_path / "doubled.parquet"
    metadata = {
        bytes(key).decode(): bytes(value).decode()
        for key, value in connection.execute(
            "SELECT key, value FROM parquet_kv_metadata(?)", [str(trades)]
        ).fetchall()
    }
    connection.execute(
        "COPY (SELECT * FROM read_parquet(?) UNION ALL SELECT * FROM read_parquet(?))"
        " TO ? (FORMAT parquet, KV_METADATA {atp_form: ?, atp_table: ?, atp_contracts: ?,"
        " atp_day: ?, atp_rows: ?})",
        [
            str(trades),
            str(trades),
            str(doubled),
            metadata["atp_form"],
            metadata["atp_table"],
            metadata["atp_contracts"],
            metadata["atp_day"],
            metadata["atp_rows"],
        ],
    )
    with pytest.raises(ArchiveRefused, match="does not hold the rows it counts"):
        read_archive(doubled, Trade)
    nan = tmp_path / "nan.parquet"
    connection.execute(
        "COPY (SELECT * REPLACE ('NaN' AS price) FROM read_parquet(?))"
        " TO ? (FORMAT parquet, KV_METADATA {atp_form: ?, atp_table: ?, atp_contracts: ?,"
        " atp_day: ?, atp_rows: ?})",
        [
            str(trades),
            str(nan),
            metadata["atp_form"],
            metadata["atp_table"],
            metadata["atp_contracts"],
            metadata["atp_day"],
            metadata["atp_rows"],
        ],
    )
    for name, value in {
        "superscript.parquet": "\u00b2",
        "long.parquet": "1" * 30,
        "signed.parquet": "+2",
    }.items():
        miscounted = tmp_path / name
        connection.execute(
            "COPY (SELECT * FROM read_parquet(?)) TO ? (FORMAT parquet, KV_METADATA"
            " {atp_form: ?, atp_table: ?, atp_contracts: ?, atp_day: ?, atp_rows: ?})",
            [
                str(trades),
                str(miscounted),
                metadata["atp_form"],
                metadata["atp_table"],
                metadata["atp_contracts"],
                metadata["atp_day"],
                value,
            ],
        )
        with pytest.raises(ArchiveRefused, match="does not give its row count"):
            read_archive(miscounted, Trade)
    undecodable = tmp_path / "undecodable.parquet"
    connection.execute(
        "COPY (SELECT * FROM read_parquet(?)) TO ? (FORMAT parquet, KV_METADATA"
        " {atp_form: ?, atp_table: ?, atp_contracts: ?, atp_day: ?, atp_rows: ?,"
        " atp_note: '\\xFF'::BLOB})",
        [
            str(trades),
            str(undecodable),
            metadata["atp_form"],
            metadata["atp_table"],
            metadata["atp_contracts"],
            metadata["atp_day"],
            metadata["atp_rows"],
        ],
    )
    connection.close()
    with pytest.raises(ArchiveRefused, match="not UTF-8 text"):
        read_archive(undecodable, Trade)
    with pytest.raises(StoredRowRefused, match="marketdata_trade"):
        read_archive(nan, Trade)


def test_retention_s_time_is_checked(configuration: Configuration) -> None:
    async def run(database: Database) -> None:
        for bad in (-1, 1.5, True):
            with pytest.raises(ValueError, match="whole nanoseconds"):
                await retain(
                    database,
                    archive_directory=None,
                    now_ns=bad,  # type: ignore[arg-type]
                    timeout_seconds=10,
                )

    _session(configuration, run)


@pytest.mark.req("MKD-007")
def test_days_that_cannot_be_listed_are_reported_and_nothing_is_dropped(
    database_server: DatabaseServer, database_name: str
) -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    configuration = database_server.configuration(database_name, port=port)

    async def run() -> tuple[RetentionResult, ...]:
        database = Database(configuration, connect_timeout_seconds=2)
        try:
            return await _retain(database, None)
        finally:
            await database.close()

    (result,) = asyncio.run(run())
    assert not result.dropped
    assert result.kept_because == (
        "the days could not be listed: the transaction failed (connection-failed)"
    )


@pytest.mark.req("MKD-007")
def test_writes_into_a_day_wait_while_it_is_archived(
    database_server: DatabaseServer,
    configuration: Configuration,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old, _recent = _old_and_recent()
    database = configuration.environment.database
    assert database is not None
    attempts: list[str] = []
    connect = duckdb.connect

    def observing(*arguments: object, **options: object) -> duckdb.DuckDBPyConnection:
        # Each time the archive opens DuckDB, a day is being archived: its chunk must be
        # held in SHARE mode by the archiving session, so that writes into it wait.
        with database_server.connect(database.name) as other:
            row = other.execute(
                "SELECT count(*) FROM pg_locks l JOIN pg_class c ON c.oid = l.relation"
                " WHERE l.mode = 'ShareLock' AND l.granted AND c.relname LIKE '\\_hyper\\_%'"
            ).fetchone()
        attempts.append("held" if row is not None and row[0] == 1 else "not held")
        return connect(*arguments, **options)  # type: ignore[arg-type]

    monkeypatch.setattr(duckdb, "connect", observing)

    async def run(database: Database) -> tuple[RetentionResult, ...]:
        await _write(database, old)
        return await _retain(database, tmp_path)

    results = _session(configuration, run)
    # Three archived tables, each written and then verified.
    assert attempts == ["held"] * 6
    assert all(result.dropped for result in results)


@pytest.mark.req("MKD-007", "TEC-012")
def test_a_chunk_that_is_not_one_day_keeps_its_rows(
    configuration: Configuration, tmp_path: Path
) -> None:
    old, _recent = _old_and_recent()

    async def run(database: Database) -> tuple[tuple[RetentionResult, ...], int]:
        async def two_days(connection: Connection) -> None:
            await connection.execute(
                "SELECT set_chunk_time_interval('marketdata_trade', %s::bigint)",
                (2 * DAY_NS,),
            )

        _value(await database.transaction(two_days, timeout_seconds=10))
        await _write(database, old)
        return await _retain(database, tmp_path), await _count(
            database, "marketdata_trade"
        )

    results, trades = _session(configuration, run)
    (trade_day,) = [result for result in results if result.table == "marketdata_trade"]
    assert trade_day.kept_because == "a chunk is not one UTC day"
    assert not trade_day.dropped
    assert trades == 2


@pytest.mark.req("MKD-007")
def test_an_archive_already_written_with_other_values_is_not_kept(
    configuration: Configuration, tmp_path: Path
) -> None:
    old, _recent = _old_and_recent()
    day = _day(OLD).isoformat()

    async def run(database: Database) -> tuple[RetentionResult, ...]:
        await _write(database, old)
        await _retain(database, tmp_path)
        # The same rows again, one value changed: as many rows as the archive holds.
        await _write(database, old)

        async def change(connection: Connection) -> None:
            await connection.execute(
                "UPDATE marketdata_trade SET quantity = 0.5 WHERE price = 100.50"
            )

        _value(await database.transaction(change, timeout_seconds=10))
        return await _retain(database, tmp_path)

    (trade_day,) = [
        result
        for result in _session(configuration, run)
        if result.table == "marketdata_trade"
    ]
    assert not trade_day.dropped
    assert trade_day.kept_because == (
        f"the archive failed: marketdata_trade: the archive of {day} differs from the"
        " database's rows"
    )
