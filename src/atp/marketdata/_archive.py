"""SYS-02's retention and archive (MKD-007, TEC-006, TEC-012; values register V-18; the Stage 2
plan's D6).

Market data is kept in the database for V-18, 30 days from its receipt (a quarantined item's
from its quarantine). `retain` then takes each day older than that, one hypertable chunk at a
time. A day of the OHLCV, trade, or order-book snapshot tables is first archived: written to a
compressed Parquet file through DuckDB, amounts as their text, as N6 has them in JSON, with the
file naming its table, its contracts and their versions, its day, and its row count; read back
and compared, row by row, with the database's rows, each of which its contracts check again;
made durable (the file, its name in the table's directory, and that directory's name in the
archive directory, which must exist: it is never created); and only then is the day dropped
from the database. The comparison is of the
SHA-256 of each side's rows in order, read in batches, so a day of any size is verified in
bounded memory. A day of any other table but the gaps', which are kept, is dropped. Before a
day is read or dropped, its table's recorded contracts are checked against the code's (D5): a
table whose record differs keeps its rows. A day whose archive fails in any step keeps its rows,
and its result says why; it is tried again at the next `retain`. A drop whose commit has no
known result (TIMEOUT or UNKNOWN) is reported as such, `dropped` None, with the file the day
was archived to if it was made durable. While a day is archived, writes into it wait, so no row
is dropped unarchived.

An archive file is read back with `read_archive`, through the same contracts.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import functools
import hashlib
import json
import os
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, cast

import duckdb
from psycopg import sql

from atp.contracts import Outcome
from atp.marketdata._items import MarketItem
from atp.marketdata._store import Stored, stored_item
from atp.marketdata._tables import (
    ITEM_TABLES,
    TABLES,
    ColumnKind,
    StoredRowRefused,
    Table,
)
from atp.storage import (
    Connection,
    Database,
    StorageFailure,
    TableContractMismatch,
    contract_key,
    require_table_contracts,
)

RETENTION_DAYS: Final = 30
"""How long market data is kept in the database before it is archived or dropped (values
register V-18)."""

ARCHIVE_FORM: Final = "atp.marketdata.archive/1"
"""The name and version of the archive file's form; a change to it is a new version."""

DAY_NS: Final = 86_400_000_000_000
"""A day in nanoseconds: the length of each hypertable chunk."""

# Rows compared at a time when an archive is verified.
_BATCH: Final = 10_000
# A row count in an archive's metadata: ASCII digits, no more than a count of rows can need.
_ROW_COUNT: Final = r"[0-9]{1,19}"

_PARQUET_TYPES: Final = {
    ColumnKind.TEXT: "VARCHAR",
    ColumnKind.BIGINT: "BIGINT",
    ColumnKind.SMALLINT: "SMALLINT",
    ColumnKind.BOOLEAN: "BOOLEAN",
    ColumnKind.AMOUNT: "VARCHAR",
    ColumnKind.PRICES: "VARCHAR[]",
    ColumnKind.QUANTITIES: "VARCHAR[]",
    ColumnKind.JSON: "VARCHAR",
}


class ArchiveRefused(RuntimeError):
    """An archive could not be written or verified, or a file is not an archive this code
    reads. The message names the table and day, never stored data."""


@dataclass(frozen=True, slots=True)
class RetentionResult:
    """What `retain` did with one day of one table: the file it archived the day to, once that
    file was made durable; whether the day was dropped from the database, None when the drop's
    commit has no known result (TIMEOUT or UNKNOWN), its rows perhaps dropped; and, where it did
    not drop them, or does not know, why."""

    table: str
    day: datetime.date
    archived_to: Path | None
    dropped: bool | None
    kept_because: str | None


def _day(range_start_ns: int) -> datetime.date:
    # Times are divided only by the length of a day, here and below: the structure test's
    # INTEGER_DIVISION_ALLOWED admits this module for that alone.
    return datetime.date(1970, 1, 1) + datetime.timedelta(days=range_start_ns // DAY_NS)


def _metadata(table: Table, range_start_ns: int, rows: int) -> dict[str, str]:
    return {
        "atp_form": ARCHIVE_FORM,
        "atp_table": table.name,
        "atp_contracts": json.dumps(sorted(contract_key(c) for c in table.contracts)),
        "atp_day": _day(range_start_ns).isoformat(),
        "atp_rows": str(rows),
    }


def _export_list(table: Table) -> sql.Composed:
    """The select list a day is exported with as CSV: amounts as text, a book's levels as JSON
    arrays of text."""
    parts: list[sql.Composable] = []
    for column in table.columns:
        name = sql.Identifier(column.name)
        if column.kind is ColumnKind.PRICES or column.kind is ColumnKind.QUANTITIES:
            parts.append(sql.SQL("array_to_json({}::text[])::text").format(name))
        else:
            parts.append(column.select)
    return sql.SQL(", ").join(parts)


def _conversions(table: Table) -> str:
    """DuckDB's expressions from the exported CSV, read as text, to the archive's types."""
    parts: list[str] = []
    for column in table.columns:
        name = f'"{column.name}"'
        kind = column.kind
        if kind is ColumnKind.BIGINT or kind is ColumnKind.SMALLINT:
            parts.append(f"CAST({name} AS {_PARQUET_TYPES[kind]}) AS {name}")
        elif kind is ColumnKind.BOOLEAN:
            # PostgreSQL writes a boolean as t or f in CSV.
            parts.append(
                f"CASE {name} WHEN 't' THEN true WHEN 'f' THEN false END AS {name}"
            )
        elif kind is ColumnKind.PRICES or kind is ColumnKind.QUANTITIES:
            parts.append(f"from_json({name}, '[\"VARCHAR\"]') AS {name}")
        else:
            parts.append(name)
    return ", ".join(parts)


def _duckdb() -> duckdb.DuckDBPyConnection:
    connection = duckdb.connect(":memory:")
    # Only the extensions built into the package: none is fetched from the network.
    connection.execute("SET autoinstall_known_extensions = false")
    connection.execute("SET autoload_known_extensions = false")
    return connection


# The archive's metadata, in the order `_metadata` gives it; paths and values are parameters.
_COPY: Final = (
    "COPY atp_export TO ? (FORMAT parquet, COMPRESSION zstd, KV_METADATA"
    " {atp_form: ?, atp_table: ?, atp_contracts: ?, atp_day: ?, atp_rows: ?})"
)


def _write_parquet(
    table: Table, csv_path: Path, parquet_path: Path, metadata: dict[str, str]
) -> None:
    with contextlib.closing(_duckdb()) as connection:
        exported = connection.read_csv(
            str(csv_path),
            header=False,
            columns={column.name: "VARCHAR" for column in table.columns},
            quotechar='"',
            escapechar='"',
            # NULL is written unquoted and empty; an empty text, quoted.
            na_values=[""],
            allow_quoted_nulls=False,
            auto_detect=False,
        )
        connection.register("atp_export", exported.select(_conversions(table)))
        connection.execute(_COPY, [str(parquet_path), *metadata.values()])


def _read_metadata(connection: duckdb.DuckDBPyConnection, path: Path) -> dict[str, str]:
    rows = connection.execute(
        "SELECT key, value FROM parquet_kv_metadata(?)", [str(path)]
    ).fetchall()
    try:
        return {bytes(key).decode(): bytes(value).decode() for key, value in rows}
    except UnicodeDecodeError:
        msg = "an archive file's metadata is not UTF-8 text"
        raise ArchiveRefused(msg) from None


def _parquet_rows(
    connection: duckdb.DuckDBPyConnection, table: Table, path: Path
) -> Iterator[tuple[object, ...]]:
    names = ", ".join(f'"{column.name}"' for column in table.columns)
    order = ", ".join(f'"{name}"' for name in (table.time_column, *table.key))
    connection.register(
        "atp_archive", connection.read_parquet(str(path)).select(names).order(order)
    )
    result = connection.execute("SELECT * FROM atp_archive")
    while rows := result.fetchmany(_BATCH):
        yield from rows


def _check_metadata(
    table: Table, metadata: dict[str, str], day: datetime.date | None
) -> int:
    """The archive's row count, once its metadata is found to be this table's form."""
    expected = {
        "atp_form": ARCHIVE_FORM,
        "atp_table": table.name,
        "atp_contracts": json.dumps(sorted(contract_key(c) for c in table.contracts)),
    }
    if day is not None:
        expected["atp_day"] = day.isoformat()
    if any(metadata.get(key) != value for key, value in expected.items()):
        msg = f"{table.name}: an archive file is not this table's, in this code's form"
        raise ArchiveRefused(msg)
    rows = metadata.get("atp_rows", "")
    if re.fullmatch(_ROW_COUNT, rows) is None:
        msg = f"{table.name}: an archive file does not give its row count"
        raise ArchiveRefused(msg)
    return int(rows)


def read_archive[ItemT: MarketItem](
    path: Path, kind: type[ItemT]
) -> tuple[Stored[ItemT], ...]:
    """The items of an archive file of contract `kind`'s table, read back through their
    contracts; a file not in this code's form for that table raises `ArchiveRefused`, and a
    row the contracts refuse `atp.marketdata.StoredRowRefused`."""
    if kind not in ITEM_TABLES:
        msg = "items are read by their contract"
        raise ValueError(msg)
    table = ITEM_TABLES[kind]
    with contextlib.closing(_duckdb()) as connection:
        count = _check_metadata(table, _read_metadata(connection, path), None)
        items = tuple(
            stored_item(table, kind, row)
            for row in _parquet_rows(connection, table, path)
        )
    if len(items) != count:
        msg = f"{table.name}: an archive file does not hold the rows it counts"
        raise ArchiveRefused(msg)
    return items


def _item_kind(table: Table) -> type[MarketItem]:
    (kind,) = [contract for contract, held in ITEM_TABLES.items() if held is table]
    return cast("type[MarketItem]", kind)


def _absorb(
    table: Table,
    rows: Sequence[tuple[object, ...]],
    digest: hashlib._Hash,
    validate: bool,
) -> None:
    """Add `rows` to `digest`, each as its exact JSON form, after checking each through its
    contracts when `validate`."""
    kind = _item_kind(table)
    for row in rows:
        if validate:
            stored_item(table, kind, tuple(row))
        digest.update(
            json.dumps(list(row), ensure_ascii=True, separators=(",", ":")).encode()
        )
        digest.update(b"\n")


def _parquet_digest(
    table: Table, path: Path, day: datetime.date
) -> tuple[int, int, str]:
    """An archive file's row count as it states it, the rows it holds, and their digest."""
    digest = hashlib.sha256()
    rows = 0
    with contextlib.closing(_duckdb()) as connection:
        stated = _check_metadata(table, _read_metadata(connection, path), day)
        batch: list[tuple[object, ...]] = []
        for row in _parquet_rows(connection, table, path):
            batch.append(row)
            if len(batch) == _BATCH:
                _absorb(table, batch, digest, validate=False)
                rows += len(batch)
                batch = []
        _absorb(table, batch, digest, validate=False)
        rows += len(batch)
    return stated, rows, digest.hexdigest()


async def _database_digest(
    connection: Connection, table: Table, range_start_ns: int, range_end_ns: int
) -> tuple[int, str]:
    """The day's rows in the database, each checked through its contracts: how many, and their
    digest."""
    query = sql.SQL("SELECT {} FROM {} WHERE {} >= %s AND {} < %s ORDER BY {}").format(
        table.select_list(),
        table.identifier,
        sql.Identifier(table.time_column),
        sql.Identifier(table.time_column),
        table.order(),
    )
    digest = hashlib.sha256()
    rows = 0
    async with connection.cursor(name="atp_archive_rows") as cursor:
        await cursor.execute(query, (range_start_ns, range_end_ns))
        while batch := await cursor.fetchmany(_BATCH):
            await asyncio.to_thread(_absorb, table, batch, digest, True)
            rows += len(batch)
    return rows, digest.hexdigest()


async def _verify(
    connection: Connection,
    table: Table,
    path: Path,
    range_start_ns: int,
    count: int,
) -> None:
    """Refuse the archive file unless it holds exactly the day's rows in the database, which
    its contracts accept, and states their count."""
    day = _day(range_start_ns)
    stated, archived, archived_digest = await asyncio.to_thread(
        _parquet_digest, table, path, day
    )
    stored, stored_digest = await _database_digest(
        connection, table, range_start_ns, range_start_ns + DAY_NS
    )
    if not stated == archived == stored == count or archived_digest != stored_digest:
        msg = f"{table.name}: the archive of {day.isoformat()} differs from the database's rows"
        raise ArchiveRefused(msg)


def _fsync(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


async def _archive_day(
    connection: Connection,
    table: Table,
    chunk: str,
    range_start_ns: int,
    directory: Path,
    made_durable: list[Path],
) -> Path:
    """Archive one day of `table`, verify it, make it durable, adding its path to
    `made_durable`, and drop the day: the archive's path."""
    # The rows are read and dropped only as the contracts the table records (D5).
    await require_table_contracts(connection, table.name, table.contracts)
    range_end_ns = range_start_ns + DAY_NS
    day = _day(range_start_ns)
    # Writes into the day wait until the transaction ends, so none is dropped unarchived.
    await connection.execute(
        sql.SQL("LOCK TABLE {} IN SHARE MODE").format(sql.SQL(chunk))
    )
    cursor = await connection.execute(
        sql.SQL("SELECT count(*) FROM {} WHERE {} >= %s AND {} < %s").format(
            table.identifier,
            sql.Identifier(table.time_column),
            sql.Identifier(table.time_column),
        ),
        (range_start_ns, range_end_ns),
    )
    counted = await cursor.fetchone()
    count = 0 if counted is None else int(counted[0])
    if not await asyncio.to_thread(directory.is_dir):
        # Never created here: an archive directory that is missing may be a disk not mounted.
        msg = (
            f"{table.name}: the archive directory does not exist, or is not a directory"
        )
        raise ArchiveRefused(msg)
    table_directory = directory / table.name
    await asyncio.to_thread(table_directory.mkdir, exist_ok=True)
    final = table_directory / f"{day.isoformat()}.parquet"
    if await asyncio.to_thread(final.exists):
        # A file written before its day was dropped: kept if it is exactly the day's rows.
        await _verify(connection, table, final, range_start_ns, count)
    else:
        csv_path = table_directory / f".{day.isoformat()}.csv.partial"
        partial = table_directory / f".{day.isoformat()}.parquet.partial"
        try:
            export = sql.SQL(
                "COPY (SELECT {} FROM {} WHERE {} >= {} AND {} < {} ORDER BY {})"
                " TO STDOUT (FORMAT csv)"
            ).format(
                _export_list(table),
                table.identifier,
                sql.Identifier(table.time_column),
                sql.Literal(range_start_ns),
                sql.Identifier(table.time_column),
                sql.Literal(range_end_ns),
                table.order(),
            )
            output = await asyncio.to_thread(csv_path.open, "wb")
            try:
                async with connection.cursor() as copier, copier.copy(export) as copy:
                    async for data in copy:
                        await asyncio.to_thread(output.write, data)
            finally:
                await asyncio.to_thread(output.close)
            await asyncio.to_thread(
                _write_parquet,
                table,
                csv_path,
                partial,
                _metadata(table, range_start_ns, count),
            )
            await _verify(connection, table, partial, range_start_ns, count)
            await asyncio.to_thread(_fsync, partial)
            await asyncio.to_thread(os.replace, partial, final)
        finally:
            for leftover in (csv_path, partial):
                await asyncio.to_thread(leftover.unlink, missing_ok=True)
    # Made durable before the day is dropped, whether written now or by an earlier run: the
    # file, its name in the table's directory, and that directory's name in the archive's.
    await asyncio.to_thread(_fsync, final)
    await asyncio.to_thread(_fsync, table_directory)
    await asyncio.to_thread(_fsync, directory)
    made_durable.append(final)
    await _drop_day(connection, table, range_start_ns)
    return final


async def _drop_day(connection: Connection, table: Table, range_start_ns: int) -> None:
    await require_table_contracts(connection, table.name, table.contracts)
    await connection.execute(
        "SELECT drop_chunks(%s, older_than => %s::bigint, newer_than => %s::bigint)",
        (table.name, range_start_ns + DAY_NS, range_start_ns),
    )


async def _old_days(
    connection: Connection, cutoff_ns: int
) -> list[tuple[Table, str, int, int]]:
    days: list[tuple[Table, str, int, int]] = []
    for table in TABLES:
        if not table.hypertable:
            continue
        cursor = await connection.execute(
            "SELECT format('%%I.%%I', chunk_schema, chunk_name),"
            " range_start_integer, range_end_integer"
            " FROM timescaledb_information.chunks"
            " WHERE hypertable_schema = 'public' AND hypertable_name = %s"
            " AND range_end_integer <= %s ORDER BY range_start_integer",
            (table.name, cutoff_ns),
        )
        for chunk, start, end in await cursor.fetchall():
            days.append((table, str(chunk), int(start), int(end)))
    return days


_NOT_THE_CODES: Final = "the table's recorded contracts are not the code's"


def _dropped(outcome: Outcome[object, StorageFailure]) -> bool | None:
    return outcome.fold(
        on_success=lambda _value: True,
        on_failure=lambda _failure: False,
        on_timeout=lambda: None,
        on_unknown=lambda: None,
    )


def _describe(outcome: Outcome[object, StorageFailure]) -> str | None:
    return outcome.fold(
        on_success=lambda _value: None,
        on_failure=lambda failure: f"the transaction failed ({failure.cause.value})",
        on_timeout=lambda: "the transaction's commit timed out",
        on_unknown=lambda: "the transaction's result is unknown",
    )


async def retain(
    database: Database,
    *,
    archive_directory: str | None,
    now_ns: int,
    timeout_seconds: int,
) -> tuple[RetentionResult, ...]:
    """Archive, verify, and drop, or only drop, each day older than V-18 at `now_ns`, one
    transaction of at most `timeout_seconds` a day, and report each day. Without an archive
    directory, the days of the archived tables are kept."""
    if type(now_ns) is not int or now_ns < 0:
        msg = "the time is whole nanoseconds since the Unix epoch"
        raise ValueError(msg)
    cutoff_ns = now_ns - RETENTION_DAYS * DAY_NS
    listed = await database.transaction(
        functools.partial(_old_days, cutoff_ns=cutoff_ns),
        timeout_seconds=timeout_seconds,
    )
    days = listed.fold(
        on_success=lambda found: found,
        on_failure=lambda _failure: None,
        on_timeout=lambda: None,
        on_unknown=lambda: None,
    )
    if days is None:
        return (
            RetentionResult(
                table="",
                day=_day(max(cutoff_ns, 0)),
                archived_to=None,
                dropped=False,
                kept_because=f"the days could not be listed: {_describe(listed)}",
            ),
        )
    results: list[RetentionResult] = []
    for table, chunk, start, end in days:
        day = _day(start)
        if start % DAY_NS != 0 or end - start != DAY_NS:
            results.append(
                RetentionResult(
                    table.name, day, None, False, "a chunk is not one UTC day"
                )
            )
            continue
        if not table.archived:
            try:
                dropped = await database.transaction(
                    functools.partial(_drop_day, table=table, range_start_ns=start),
                    timeout_seconds=timeout_seconds,
                )
            except TableContractMismatch:
                results.append(
                    RetentionResult(table.name, day, None, False, _NOT_THE_CODES)
                )
                continue
            results.append(
                RetentionResult(
                    table.name, day, None, _dropped(dropped), _describe(dropped)
                )
            )
            continue
        if archive_directory is None:
            results.append(
                RetentionResult(
                    table.name, day, None, False, "no archive directory is configured"
                )
            )
            continue
        directory = Path(archive_directory)
        made_durable: list[Path] = []
        try:
            archived = await database.transaction(
                functools.partial(
                    _archive_day,
                    table=table,
                    chunk=chunk,
                    range_start_ns=start,
                    directory=directory,
                    made_durable=made_durable,
                ),
                timeout_seconds=timeout_seconds,
            )
        except TableContractMismatch:
            durable = made_durable[0] if made_durable else None
            results.append(
                RetentionResult(table.name, day, durable, False, _NOT_THE_CODES)
            )
            continue
        except (ArchiveRefused, StoredRowRefused, OSError, duckdb.Error) as error:
            # Reported, and the day's rows are kept. The platform's own refusals name the
            # table and day only; another error's text can quote stored data, so only its
            # class is given.
            detail = (
                str(error)
                if isinstance(error, (ArchiveRefused, StoredRowRefused))
                else type(error).__name__
            )
            durable = made_durable[0] if made_durable else None
            results.append(
                RetentionResult(
                    table.name, day, durable, False, f"the archive failed: {detail}"
                )
            )
            continue
        durable = made_durable[0] if made_durable else None
        results.append(
            RetentionResult(
                table.name, day, durable, _dropped(archived), _describe(archived)
            )
        )
    return tuple(results)
