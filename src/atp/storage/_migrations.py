"""The one migration runner, the schema version, and each table's record of its contracts
(MIG-012, TEC-006; values register V-22; the Stage 2 plan's D5 and D6).

A component's migrations are SQL files in its package's `migrations` directory, named
`NNNN_name.sql` and numbered from 0001 without a gap. Each file's first line declares whether
it keeps the rows already stored (`-- atp-migration: keeps-rows`) or rewrites them
(`-- atp-migration: rewrites-rows`: it changes, moves, or deletes stored rows, or changes a
column's type). A file that declares it keeps stored rows is refused if, outside its comments,
its string constants, and its quoted identifiers, read as PostgreSQL's lexer reads them (block
comments nest, a name runs on through `$`, a line comment ends at a carriage return too, and an
`E` that is a whole name opens a string with backslash escapes), it holds `UPDATE`, `DELETE`,
`MERGE`, `TRUNCATE`, `DROP`, `ALTER ... TYPE`, or TimescaleDB's `drop_chunks` or
`add_retention_policy`. The check reads words and does not parse SQL: a dollar-quoted body, a
function's or a string's, is read the same way on its own, so such a word in it is refused too,
and a migration that needs one declares that it rewrites stored rows, as one that rewrites them
must; anything left open is read as statements from where it opens. A statement built at run
time, or another function that changes stored rows, is caught in review. Migrations only move forward:
none is changed once applied, and none is undone; a correction is a new migration.

`migrate` applies, in one transaction, every migration not yet applied: `atp.storage`'s own
first, then each given component's, in order, recording each with its checksum; the versions
applied are the schema version. It runs only on PostgreSQL 16 (V-22) with TimescaleDB loaded
under its Apache license (the Stage 2 record, "Checkpoint A: versions, dependency review, and
licenses"). It refuses a database whose applied migrations are not this code's first ones,
unchanged, or that holds more of them than this code has. Before a migration that rewrites
stored rows it calls `backup`, which returns only once a restorable backup of the database
exists (MIG-012's restore; master execution constitution §59); without one it refuses, and
applies nothing. A second process that migrates at the same time waits for the first, then
finds nothing left to apply; run again, it applies nothing.

Each table records which contracts its rows hold, by identity and version (D5), in the
migration that creates or changes it; `require_table_contracts` refuses a table whose record is
not exactly the contracts the code reads and writes there.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from importlib import resources
from types import MappingProxyType
from typing import Final

from atp.contracts import Contract, Outcome
from atp.storage._database import Connection, Database, StorageFailure

POSTGRESQL_MAJOR_VERSION: Final = 16
"""The PostgreSQL major version the platform runs on (values register V-22)."""

TIMESCALEDB_LICENSE: Final = "apache"
"""The setting `timescaledb.license` the server is started with: TimescaleDB's features under
the Apache License 2.0 only (the Stage 2 record, "Checkpoint A: versions, dependency review, and
licenses")."""

STORAGE_COMPONENT: Final = "storage"
"""The component name of `atp.storage`'s own migrations, applied first."""

_COMPONENT: Final = re.compile(r"[a-z][a-z0-9_]*", flags=re.ASCII)
_FILE: Final = re.compile(r"([0-9]{4})_([a-z0-9]+(?:_[a-z0-9]+)*)\.sql", flags=re.ASCII)
_KEEPS_ROWS: Final = b"-- atp-migration: keeps-rows\n"
# What a migration that keeps stored rows may not hold outside its comments and its standard
# string constants: statements that change, move, or delete stored rows, or a column's type,
# and TimescaleDB's functions that drop days of rows, at once or by a policy.
_REWRITING: Final = re.compile(
    rb"\b(?:UPDATE|DELETE|MERGE|TRUNCATE|DROP|DROP_CHUNKS|ADD_RETENTION_POLICY)\b"
    rb"|\bALTER\b[^;]*\bTYPE\b",
    flags=re.ASCII | re.IGNORECASE,
)
# PostgreSQL's lexical rules, as far as the keeps-rows check needs them: a name (a keyword
# included) runs on through digits and `$`, so a dollar quote opens only where no name runs into
# it; a line comment ends at a line feed or a carriage return; a block comment nests; a string
# doubles its quote, and one opened by an `E` that is a whole name also takes backslash escapes.
_NAME: Final = re.compile(rb"[A-Za-z_\x80-\xff][A-Za-z0-9_$\x80-\xff]*")
_LINE_COMMENT: Final = re.compile(rb"--[^\n\r]*")
_STRING: Final = re.compile(rb"'(?:[^']|'')*'")
_ESCAPE_STRING: Final = re.compile(rb"'(?:[^'\\]|\\.|'')*'", flags=re.DOTALL)
_QUOTED_NAME: Final = re.compile(rb'"(?:[^"]|"")*"')
_DOLLAR_TAG: Final = re.compile(rb"\$(?:[A-Za-z_\x80-\xff][A-Za-z0-9_\x80-\xff]*)?\$")
_REWRITES_ROWS: Final = b"-- atp-migration: rewrites-rows\n"
# The key of the transaction-level advisory lock that runs one migration at a time.
_LOCK_KEY: Final = 0x6174_706D_6967  # "atpmig"


class MigrationRefused(RuntimeError):
    """The database cannot be migrated as it is, or the migrations given are not valid. Its
    message names the component and version, never stored data."""


class TableContractMismatch(RuntimeError):
    """A table's recorded contracts are not the ones the code reads and writes there."""


@dataclass(frozen=True, slots=True)
class Migration:
    """One migration of one component: its version, its name, its SQL, the SHA-256 of its file,
    and whether it rewrites stored rows."""

    component: str
    version: int
    name: str
    sql: bytes
    sha256: str
    rewrites_rows: bool


type Backup = Callable[[tuple[Migration, ...]], Awaitable[None]]
"""Makes a restorable backup of the database before the given migrations, which rewrite stored
rows, are applied; it returns only once the backup exists, and raises otherwise."""


def _statements(data: bytes) -> bytes:
    """A migration's text as PostgreSQL reads its statements: its comments, string constants,
    and quoted identifiers left out, and a dollar-quoted body read the same way, on its own,
    and kept, so its words are read as statements too. Anything left open (a comment, a string,
    a quoted identifier, or a dollar quote, which PostgreSQL refuses) is kept as it is, from
    where it opens: its words are read as statements."""
    kept = bytearray()
    at = 0
    while at < len(data):
        found: re.Match[bytes] | None
        if data.startswith(b"/*", at):
            end = _comment_end(data, at)
            if end is None:
                return bytes(kept + data[at:])
            kept += b" "
            at = end
        elif (found := _LINE_COMMENT.match(data, at)) is not None:
            kept += b" "
            at = found.end()
        elif (found := _NAME.match(data, at)) is not None:
            if found.group() in {b"E", b"e"} and data.startswith(b"'", found.end()):
                string = _ESCAPE_STRING.match(data, found.end())
                if string is None:
                    return bytes(kept + data[at:])
                kept += b" "
                at = string.end()
            else:
                kept += found.group()
                at = found.end()
        elif data.startswith(b"'", at):
            if (found := _STRING.match(data, at)) is None:
                return bytes(kept + data[at:])
            kept += b" "
            at = found.end()
        elif data.startswith(b'"', at):
            if (found := _QUOTED_NAME.match(data, at)) is None:
                return bytes(kept + data[at:])
            kept += b" "
            at = found.end()
        elif (found := _DOLLAR_TAG.match(data, at)) is not None:
            close = data.find(found.group(), found.end())
            if close == -1:
                return bytes(kept + data[at:])
            kept += b" " + _statements(data[found.end() : close]) + b" "
            at = close + len(found.group())
        else:
            kept += data[at : at + 1]
            at += 1
    return bytes(kept)


def _comment_end(data: bytes, at: int) -> int | None:
    """Where the block comment that opens at `at` ends, the comments nested in it included;
    None when it is never closed."""
    depth = 0
    while at < len(data):
        if data.startswith(b"/*", at):
            depth += 1
            at += 2
        elif data.startswith(b"*/", at):
            depth -= 1
            at += 2
            if depth == 0:
                return at
        else:
            at += 1
    return None


def load_migrations(component: str, package: str) -> tuple[Migration, ...]:
    """The migrations of `component`, read from the `migrations` directory of `package`: every
    `.sql` file there, numbered from 0001 without a gap, each declaring on its first line
    whether it keeps or rewrites stored rows, and one that keeps them holding no statement that
    rewrites them. Anything else raises `MigrationRefused`."""
    if type(component) is not str or _COMPONENT.fullmatch(component) is None:
        msg = "a component's name is lowercase letters, digits, and underscores"
        raise MigrationRefused(msg)
    directory = resources.files(package).joinpath("migrations")
    names = sorted(
        entry.name for entry in directory.iterdir() if entry.name.endswith(".sql")
    )
    migrations: list[Migration] = []
    for version, file_name in enumerate(names, start=1):
        matched = _FILE.fullmatch(file_name)
        if matched is None or int(matched.group(1)) != version:
            msg = f"{component}: migration {version} is not named {version:04d}_<name>.sql"
            raise MigrationRefused(msg)
        data = directory.joinpath(file_name).read_bytes()
        if data.startswith(_KEEPS_ROWS):
            rewrites_rows = False
            if _REWRITING.search(_statements(data)) is not None:
                msg = (
                    f"{component}: migration {version} declares that it keeps stored rows, "
                    "and holds a statement that rewrites them"
                )
                raise MigrationRefused(msg)
        elif data.startswith(_REWRITES_ROWS):
            rewrites_rows = True
        else:
            msg = (
                f"{component}: migration {version} does not declare whether it keeps or "
                "rewrites stored rows"
            )
            raise MigrationRefused(msg)
        migrations.append(
            Migration(
                component=component,
                version=version,
                name=matched.group(2),
                sql=data,
                sha256=hashlib.sha256(data).hexdigest(),
                rewrites_rows=rewrites_rows,
            )
        )
    if not migrations:
        msg = f"{component}: no migration found"
        raise MigrationRefused(msg)
    return tuple(migrations)


def _migration_sets(
    components: Sequence[tuple[Migration, ...]],
) -> tuple[tuple[Migration, ...], ...]:
    sets = (load_migrations(STORAGE_COMPONENT, "atp.storage"), *components)
    seen: set[str] = set()
    for migrations in sets:
        if not migrations:
            msg = "a component has at least one migration"
            raise MigrationRefused(msg)
        component = migrations[0].component
        if component in seen:
            msg = f"{component}: its migrations are given twice"
            raise MigrationRefused(msg)
        seen.add(component)
        for version, migration in enumerate(migrations, start=1):
            if migration.component != component or migration.version != version:
                msg = f"{component}: migrations are one component's, numbered from 1"
                raise MigrationRefused(msg)
    return sets


async def require_server(connection: Connection) -> None:
    """Refuse (`MigrationRefused`) a server that is not PostgreSQL 16 (V-22) running
    TimescaleDB with `timescaledb.license` set to `apache`."""
    cursor = await connection.execute(
        "SELECT current_setting('server_version_num')::integer / 10000,"
        " current_setting('timescaledb.license', true)"
    )
    row = await cursor.fetchone()
    if row is None or row[0] != POSTGRESQL_MAJOR_VERSION:
        msg = f"the server is not PostgreSQL {POSTGRESQL_MAJOR_VERSION} (V-22)"
        raise MigrationRefused(msg)
    if row[1] != TIMESCALEDB_LICENSE:
        msg = (
            "the server does not run TimescaleDB with timescaledb.license = "
            f"{TIMESCALEDB_LICENSE}"
        )
        raise MigrationRefused(msg)


async def _applied(
    connection: Connection,
) -> dict[str, list[tuple[int, str, str, bool]]]:
    cursor = await connection.execute(
        "SELECT to_regclass('public.atp_schema_migration') IS NOT NULL"
    )
    row = await cursor.fetchone()
    applied: dict[str, list[tuple[int, str, str, bool]]] = {}
    if row is None or row[0] is not True:
        return applied
    cursor = await connection.execute(
        "SELECT component, version, name, sha256, rewrites_rows"
        " FROM atp_schema_migration ORDER BY component, version"
    )
    for component, version, name, sha256, rewrites_rows in await cursor.fetchall():
        applied.setdefault(component, []).append((version, name, sha256, rewrites_rows))
    return applied


def _pending(
    migrations: tuple[Migration, ...], applied: list[tuple[int, str, str, bool]]
) -> tuple[Migration, ...]:
    component = migrations[0].component
    if len(applied) > len(migrations):
        msg = (
            f"{component}: the database has {len(applied)} migrations applied, more than "
            f"this code's {len(migrations)}"
        )
        raise MigrationRefused(msg)
    for migration, (version, name, sha256, rewrites_rows) in zip(
        migrations, applied, strict=False
    ):
        if (version, name, sha256, rewrites_rows) != (
            migration.version,
            migration.name,
            migration.sha256,
            migration.rewrites_rows,
        ):
            msg = (
                f"{component}: the applied migration {migration.version} is not this "
                "code's, unchanged"
            )
            raise MigrationRefused(msg)
    return migrations[len(applied) :]


async def migrate(
    database: Database,
    components: Sequence[tuple[Migration, ...]],
    *,
    timeout_seconds: int,
    backup: Backup | None = None,
) -> Outcome[Mapping[str, int], StorageFailure]:
    """Apply the migrations not yet applied, `atp.storage`'s own and then each component's of
    `components`, in one transaction within `timeout_seconds`; the outcome's value is the
    schema version: each component's last version applied. A refusal raises
    `MigrationRefused` and applies nothing."""
    sets = _migration_sets(components)

    async def work(connection: Connection) -> Mapping[str, int]:
        # Held until the transaction ends: a second process waits here, then reads what the
        # first applied.
        await connection.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_KEY,))
        await require_server(connection)
        applied = await _applied(connection)
        pending = [
            migration
            for migrations in sets
            for migration in _pending(
                migrations, applied.get(migrations[0].component, [])
            )
        ]
        rewriting = tuple(migration for migration in pending if migration.rewrites_rows)
        if rewriting:
            if backup is None:
                msg = (
                    f"{rewriting[0].component}: migration {rewriting[0].version} rewrites "
                    "stored rows, and no restorable backup is made first (MIG-012)"
                )
                raise MigrationRefused(msg)
            await backup(rewriting)
        for migration in pending:
            await connection.execute(migration.sql)
            await connection.execute(
                "INSERT INTO atp_schema_migration"
                " (component, version, name, sha256, rewrites_rows)"
                " VALUES (%s, %s, %s, %s, %s)",
                (
                    migration.component,
                    migration.version,
                    migration.name,
                    migration.sha256,
                    migration.rewrites_rows,
                ),
            )
        return MappingProxyType(
            {migrations[0].component: migrations[-1].version for migrations in sets}
        )

    return await database.transaction(work, timeout_seconds=timeout_seconds)


async def schema_version(connection: Connection) -> Mapping[str, int]:
    """Each component's last migration applied in the database; empty before the first."""
    applied = await _applied(connection)
    return MappingProxyType(
        {component: rows[-1][0] for component, rows in applied.items() if rows}
    )


def contract_key(contract: type[Contract]) -> tuple[str, str]:
    """A contract's identity and version, as a table records them."""
    return contract.contract_id, str(contract.contract_version)


async def require_table_contracts(
    connection: Connection, table: str, contracts: Sequence[type[Contract]]
) -> None:
    """Refuse `table` (`TableContractMismatch`) unless its recorded contracts are exactly
    `contracts`, each at the code's version."""
    cursor = await connection.execute(
        "SELECT contract_id, contract_version FROM atp_table_contract WHERE table_name = %s",
        (table,),
    )
    recorded = frozenset((str(row[0]), str(row[1])) for row in await cursor.fetchall())
    expected = frozenset(contract_key(contract) for contract in contracts)
    if recorded != expected:
        msg = (
            f"{table}: records the contracts {sorted(recorded)}, and the code reads and "
            f"writes {sorted(expected)}"
        )
        raise TableContractMismatch(msg)
