"""The migration runner, the schema version, each table's record of its contracts, and amounts in
NUMERIC columns (MIG-012, TEC-006, V-22; the Stage 2 plan's U6 and D6), on a real PostgreSQL 16
with TimescaleDB (TEC-009)."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Awaitable, Callable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path

import pytest
from psycopg import sql

from atp.config import Configuration
from atp.contracts import Outcome
from atp.marketdata import (
    MARKET_DATA_TABLES,
    QualityAssessment,
    Trade,
    market_data_migrations,
)
from atp.numeric import amount
from atp.storage import (
    NUMERIC_LARGEST_SCALE,
    POSTGRESQL_MAJOR_VERSION,
    STORAGE_COMPONENT,
    TIMESCALEDB_LICENSE,
    Connection,
    Database,
    Migration,
    MigrationRefused,
    StorageFailure,
    TableContractMismatch,
    load_migrations,
    migrate,
    numeric_holds,
    require_server,
    require_table_contracts,
    schema_version,
)
from tests.conftest import DatabaseServer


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


def _with_database[T](
    configuration: Configuration, run: Callable[[Database], Awaitable[T]]
) -> T:
    async def main() -> T:
        database = Database(configuration, connect_timeout_seconds=5)
        try:
            return await run(database)
        finally:
            await database.close()

    return asyncio.run(main())


def _migrate(
    configuration: Configuration,
    components: Sequence[tuple[Migration, ...]],
    **options: object,
) -> Mapping[str, int]:
    async def run(database: Database) -> Mapping[str, int]:
        return _value(
            await migrate(database, components, timeout_seconds=60, **options)  # type: ignore[arg-type]
        )

    return _with_database(configuration, run)


def _query(
    configuration: Configuration, query: str, parameters: tuple[object, ...] = ()
) -> list[tuple[object, ...]]:
    async def read(connection: Connection) -> list[tuple[object, ...]]:
        cursor = await connection.execute(query.encode(), parameters)
        return [tuple(row) for row in await cursor.fetchall()]

    async def run(database: Database) -> list[tuple[object, ...]]:
        return _value(await database.transaction(read, timeout_seconds=10))

    return _with_database(configuration, run)


def _package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]
) -> str:
    """A package of its own, holding `files` in its `migrations` directory: its name."""
    name = f"sample_{secrets.token_hex(6)}"
    directory = tmp_path / name / "migrations"
    directory.mkdir(parents=True)
    (tmp_path / name / "__init__.py").write_text("", encoding="utf-8")
    for file_name, text in files.items():
        (directory / file_name).write_text(text, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    return name


_KEEPS = "-- atp-migration: keeps-rows\n"
_REWRITES = "-- atp-migration: rewrites-rows\n"
_SAMPLE = {
    "0001_create.sql": _KEEPS + "CREATE TABLE sample (n integer NOT NULL);\n",
    "0002_add_column.sql": _KEEPS + "ALTER TABLE sample ADD COLUMN label text;\n",
    "0003_second_table.sql": _KEEPS + "CREATE TABLE sample_two (m integer);\n",
}


def _sample(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Migration, ...]:
    return load_migrations("sample", _package(tmp_path, monkeypatch, _SAMPLE))


@pytest.mark.req("MIG-012")
def test_the_platform_s_migrations_load() -> None:
    (storage,) = load_migrations(STORAGE_COMPONENT, "atp.storage")
    assert (storage.component, storage.version, storage.name) == (
        "storage",
        1,
        "schema_record",
    )
    (market_data,) = market_data_migrations()
    assert (market_data.component, market_data.version, market_data.name) == (
        "marketdata",
        1,
        "market_data_tables",
    )
    assert not storage.rewrites_rows
    assert not market_data.rewrites_rows


@pytest.mark.req("MIG-012")
@pytest.mark.parametrize(
    "files",
    [
        {},
        {"0002_second.sql": _KEEPS},
        {"0001_first.sql": _KEEPS, "0003_third.sql": _KEEPS},
        {"0001_First.sql": _KEEPS},
        {"1_first.sql": _KEEPS},
        {"0001_first.sql": "CREATE TABLE sample (n integer);\n"},
        {"0001_first.sql": "-- atp-migration: keeps rows\n"},
        {"0001_first.sql": "\n" + _KEEPS},
    ],
)
def test_a_component_s_migrations_are_numbered_from_one_and_declared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]
) -> None:
    package = _package(tmp_path, monkeypatch, files)
    with pytest.raises(MigrationRefused):
        load_migrations("sample", package)


@pytest.mark.req("MIG-012")
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE sample SET n = 0;",
        "delete from sample;",
        "MERGE INTO sample USING sample_two ON true WHEN MATCHED THEN DELETE;",
        "MERGE INTO sample USING sample_two ON true WHEN MATCHED THEN DO NOTHING;",
        "TRUNCATE sample;",
        "DROP TABLE sample;",
        "ALTER TABLE sample DROP COLUMN n;",
        "ALTER TABLE sample ALTER COLUMN n TYPE bigint;",
        "ALTER TABLE sample ALTER COLUMN n SET DATA TYPE bigint;",
        "INSERT INTO sample VALUES (1) ON CONFLICT DO UPDATE SET n = 2;",
        "SELECT drop_chunks('sample', older_than => 10);",
        "SELECT add_retention_policy('sample', drop_after => 10);",
        # Read as PostgreSQL reads them, quotes do not hide what follows them.
        (
            "COMMENT ON TABLE sample IS $$the table's rows$$; DELETE FROM sample;"
            " COMMENT ON TABLE sample IS 'kept';"
        ),
        (
            "COMMENT ON TABLE sample IS $a$ $$ it's $a$; DELETE FROM sample;"
            " COMMENT ON TABLE sample IS 'kept';"
        ),
        (
            'CREATE TABLE "it\'s" (n integer); TRUNCATE sample;'
            " COMMENT ON TABLE sample IS 'kept';"
        ),
        (
            "COMMENT ON TABLE sample IS E'it\\'s'; DROP TABLE sample;"
            " COMMENT ON TABLE sample IS 'kept';"
        ),
        "SELECT CASE WHEN true THEN 'x' ELSE'a\\' END; DELETE FROM sample; SELECT 'y';",
        (
            "CREATE FUNCTION f() RETURNS void LANGUAGE sql"
            " AS $body$ DELETE FROM sample $body$;"
        ),
        # Block comments nest; a name runs on through `$`, a number does not.
        "/* a /* b */ ' */ DELETE FROM sample; -- '",
        "SELECT 1 AS x$$; SELECT '$$'; DELETE FROM sample; SELECT 'a';",
        "SELECT 1$$'$$; DELETE FROM sample; SELECT 'x';",
        # A line comment ends at a carriage return too.
        "-- a note\rDELETE FROM sample;",
        # Whatever is left open is read as statements.
        "/* never closed DELETE FROM sample;",
        "SELECT 'never closed; DELETE FROM sample;",
        'SELECT "never closed; DELETE FROM sample;',
        "SELECT E'never closed; DELETE FROM sample;",
        "SELECT $q$ never closed; DELETE FROM sample;",
    ],
)
def test_a_migration_that_keeps_rows_holds_no_statement_that_rewrites_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, statement: str
) -> None:
    files = {"0001_change.sql": _KEEPS + statement + "\n"}
    with pytest.raises(MigrationRefused, match="declares that it keeps stored rows"):
        load_migrations("sample", _package(tmp_path, monkeypatch, files))
    # Declared as rewriting stored rows, the same file loads.
    files = {"0001_change.sql": _REWRITES + statement + "\n"}
    (migration,) = load_migrations("sample", _package(tmp_path, monkeypatch, files))
    assert migration.rewrites_rows


@pytest.mark.req("MIG-012")
def test_words_in_a_migration_s_comments_and_strings_are_not_statements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {
        "0001_create.sql": _KEEPS
        + "-- no UPDATE or DROP here\n/* nor DELETE,\n TRUNCATE */\n"
        + "CREATE TABLE sample (n integer, updated_at bigint, drops integer);\n"
        + "COMMENT ON TABLE sample IS 'a book-update, a DROP, and it''s DELETE';\n"
        + 'CREATE TABLE "drop" (n integer);\n'
        + "/* outer /* inner DELETE */ still a comment, DROP */\n"
        + "CREATE TABLE a$b (n integer);\n"
        + "COMMENT ON TABLE sample IS E'no \\'DELETE\\' here';\n"
    }
    (migration,) = load_migrations("sample", _package(tmp_path, monkeypatch, files))
    assert not migration.rewrites_rows


@pytest.mark.parametrize("component", ["", "Sample", "1sample", "sam-ple", None])
def test_a_component_s_name_is_lowercase(component: object) -> None:
    with pytest.raises(MigrationRefused):
        load_migrations(component, "atp.storage")  # type: ignore[arg-type]


def test_files_other_than_sql_are_not_migrations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _package(
        tmp_path, monkeypatch, {"0001_first.sql": _KEEPS, "README.txt": "notes\n"}
    )
    assert [m.name for m in load_migrations("sample", package)] == ["first"]


@pytest.mark.req("MIG-012", "TEC-006")
def test_migrations_run_from_empty_and_a_rerun_applies_nothing(
    configuration: Configuration,
) -> None:
    components = (market_data_migrations(),)
    assert _migrate(configuration, components) == {"storage": 1, "marketdata": 1}
    applied = _query(
        configuration,
        "SELECT component, version, name, sha256, rewrites_rows, applied_at"
        " FROM atp_schema_migration ORDER BY component",
    )
    assert [row[:5] for row in applied] == [
        (m.component, m.version, m.name, m.sha256, m.rewrites_rows)
        for m in (*market_data_migrations(), *load_migrations("storage", "atp.storage"))
    ]
    assert _migrate(configuration, components) == {"storage": 1, "marketdata": 1}
    assert (
        _query(
            configuration,
            "SELECT component, version, name, sha256, rewrites_rows, applied_at"
            " FROM atp_schema_migration ORDER BY component",
        )
        == applied
    )

    async def version(connection: Connection) -> Mapping[str, int]:
        return await schema_version(connection)

    async def run(database: Database) -> Mapping[str, int]:
        return _value(await database.transaction(version, timeout_seconds=10))

    assert _with_database(configuration, run) == {"storage": 1, "marketdata": 1}


@pytest.mark.req("MIG-012")
def test_the_schema_version_of_an_empty_database_is_empty(
    configuration: Configuration,
) -> None:
    async def version(connection: Connection) -> Mapping[str, int]:
        return await schema_version(connection)

    async def run(database: Database) -> Mapping[str, int]:
        return _value(await database.transaction(version, timeout_seconds=10))

    assert _with_database(configuration, run) == {}


@pytest.mark.req("MIG-012", "TEC-006")
def test_migrations_run_from_each_earlier_version(
    database_server: DatabaseServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    database_name: str,
) -> None:
    sample = _sample(tmp_path, monkeypatch)
    for applied in range(len(sample)):
        name = f"{database_name}_{applied}"
        with database_server.admin() as admin:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            configuration = database_server.configuration(name)
            earlier = (sample[:applied],) if applied else ()
            assert _migrate(configuration, earlier) == (
                {"storage": 1, "sample": applied} if applied else {"storage": 1}
            )
            assert _migrate(configuration, (sample,)) == {"storage": 1, "sample": 3}
            assert _query(
                configuration,
                "SELECT version FROM atp_schema_migration"
                " WHERE component = 'sample' ORDER BY version",
            ) == [(1,), (2,), (3,)]
            assert _query(
                configuration,
                "SELECT to_regclass('public.sample_two') IS NOT NULL,"
                " count(*) FROM information_schema.columns"
                " WHERE table_name = 'sample'",
            ) == [(True, 2)]
        finally:
            with database_server.admin() as admin:
                admin.execute(
                    sql.SQL("DROP DATABASE {} WITH (FORCE)").format(
                        sql.Identifier(name)
                    )
                )
    # And the market data's own, from each earlier version: from none, as it has one.
    configuration = database_server.configuration(database_name)
    assert _migrate(configuration, ()) == {"storage": 1}
    assert _migrate(configuration, (market_data_migrations(),)) == {
        "storage": 1,
        "marketdata": 1,
    }


def _applied(configuration: Configuration) -> list[tuple[object, ...]]:
    return _query(
        configuration,
        "SELECT component, version FROM atp_schema_migration ORDER BY component, version",
    )


@pytest.mark.req("MIG-012")
def test_a_changed_migration_is_refused(
    configuration: Configuration, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = _sample(tmp_path, monkeypatch)
    _migrate(configuration, (sample[:1],))
    changed = _package(
        tmp_path,
        monkeypatch,
        {**_SAMPLE, "0001_create.sql": _SAMPLE["0001_create.sql"] + "-- changed\n"},
    )
    with pytest.raises(MigrationRefused, match="sample: the applied migration 1"):
        _migrate(configuration, (load_migrations("sample", changed),))
    assert _applied(configuration) == [("sample", 1), ("storage", 1)]


@pytest.mark.req("MIG-012")
def test_a_database_newer_than_the_code_is_refused(
    configuration: Configuration, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = _sample(tmp_path, monkeypatch)
    _migrate(configuration, (sample,))
    with pytest.raises(MigrationRefused, match="more than this code's 2"):
        _migrate(configuration, (sample[:2],))


@pytest.mark.req("MIG-012")
def test_migrations_given_twice_or_out_of_order_are_refused(
    configuration: Configuration, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = _sample(tmp_path, monkeypatch)
    for components in (
        (sample, sample),
        (sample[1:],),
        ((sample[0], sample[2]),),
        (load_migrations(STORAGE_COMPONENT, "atp.storage"),),
        ((),),
    ):
        with pytest.raises(MigrationRefused):
            _migrate(configuration, components)
    assert _query(
        configuration, "SELECT to_regclass('public.atp_schema_migration') IS NULL"
    ) == [(True,)]


@pytest.mark.req("MIG-012")
def test_a_migration_that_rewrites_rows_needs_a_restorable_backup_first(
    configuration: Configuration, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _package(
        tmp_path,
        monkeypatch,
        {
            "0001_create.sql": _SAMPLE["0001_create.sql"],
            "0002_double.sql": _REWRITES + "UPDATE sample SET n = 2 * n;\n",  # noqa: S608 - a fixed statement
        },
    )
    sample = load_migrations("sample", package)
    assert [m.rewrites_rows for m in sample] == [False, True]
    with pytest.raises(MigrationRefused, match="no restorable backup"):
        _migrate(configuration, (sample,))
    # Nothing was applied, not even the first, which keeps rows.
    assert _query(
        configuration, "SELECT to_regclass('public.atp_schema_migration') IS NULL"
    ) == [(True,)]

    seen: list[tuple[Migration, ...]] = []

    async def failing_backup(migrations: tuple[Migration, ...]) -> None:
        seen.append(migrations)
        msg = "the backup could not be made"
        raise OSError(msg)

    with pytest.raises(OSError, match="the backup could not be made"):
        _migrate(configuration, (sample,), backup=failing_backup)
    assert seen == [(sample[1],)]
    assert _query(
        configuration, "SELECT to_regclass('public.atp_schema_migration') IS NULL"
    ) == [(True,)]

    async def backup(migrations: tuple[Migration, ...]) -> None:
        seen.append(migrations)

    assert _migrate(configuration, (sample,), backup=backup) == {
        "storage": 1,
        "sample": 2,
    }
    assert seen == [(sample[1],), (sample[1],)]
    # Applied, no backup is asked for again.
    assert _migrate(configuration, (sample,)) == {"storage": 1, "sample": 2}


@pytest.mark.req("MIG-012")
def test_concurrent_migrations_apply_each_migration_once(
    configuration: Configuration,
) -> None:
    async def both() -> list[Mapping[str, int]]:
        first = Database(configuration, connect_timeout_seconds=5)
        second = Database(configuration, connect_timeout_seconds=5)
        try:
            outcomes = await asyncio.gather(
                migrate(first, (market_data_migrations(),), timeout_seconds=60),
                migrate(second, (market_data_migrations(),), timeout_seconds=60),
            )
            return [_value(outcome) for outcome in outcomes]
        finally:
            await first.close()
            await second.close()

    assert asyncio.run(both()) == [{"storage": 1, "marketdata": 1}] * 2
    assert _applied(configuration) == [("marketdata", 1), ("storage", 1)]


class _Server:
    """A connection's stand-in that answers the server check with given values."""

    def __init__(self, version: int, license_: str | None) -> None:
        self._row = (version, license_)

    async def execute(self, query: object) -> _Server:
        return self

    async def fetchone(self) -> tuple[int, str | None]:
        return self._row


@pytest.mark.req("TEC-006")
@pytest.mark.parametrize(
    ("version", "license_"),
    [
        (15, TIMESCALEDB_LICENSE),
        (17, TIMESCALEDB_LICENSE),
        (POSTGRESQL_MAJOR_VERSION, "timescale"),
        (POSTGRESQL_MAJOR_VERSION, None),
    ],
)
def test_a_server_other_than_postgresql_16_under_the_apache_license_is_refused(
    version: int, license_: str | None
) -> None:
    with pytest.raises(MigrationRefused):
        asyncio.run(require_server(_Server(version, license_)))  # type: ignore[arg-type]


@pytest.mark.req("TEC-006")
def test_the_test_server_is_postgresql_16_under_the_apache_license(
    configuration: Configuration,
) -> None:
    asyncio.run(require_server(_Server(POSTGRESQL_MAJOR_VERSION, "apache")))  # type: ignore[arg-type]
    assert _query(
        configuration,
        "SELECT current_setting('server_version_num')::integer / 10000,"
        " current_setting('timescaledb.license')",
    ) == [(POSTGRESQL_MAJOR_VERSION, TIMESCALEDB_LICENSE)]


def test_each_table_records_the_contracts_it_holds(
    configuration: Configuration,
) -> None:
    _migrate(configuration, (market_data_migrations(),))

    async def check(connection: Connection) -> None:
        for table in MARKET_DATA_TABLES:
            await require_table_contracts(connection, table.name, table.contracts)

    async def run(database: Database) -> None:
        _value(await database.transaction(check, timeout_seconds=10))

    _with_database(configuration, run)
    recorded = _query(
        configuration,
        "SELECT table_name, contract_id, contract_version FROM atp_table_contract",
    )
    assert sorted(recorded) == sorted(
        (table.name, contract.contract_id, str(contract.contract_version))
        for table in MARKET_DATA_TABLES
        for contract in table.contracts
    )


@pytest.mark.parametrize(
    "change",
    [
        (
            "UPDATE atp_table_contract SET contract_version = '1.1'"
            " WHERE table_name = 'marketdata_trade' AND contract_id = 'atp.marketdata.trade'"
        ),
        (
            "DELETE FROM atp_table_contract WHERE table_name = 'marketdata_trade'"
            " AND contract_id = 'atp.marketdata.quality'"
        ),
        (
            "INSERT INTO atp_table_contract VALUES"
            " ('marketdata_trade', 'atp.marketdata.ticker', '1.0')"
        ),
    ],
)
def test_a_table_whose_recorded_contracts_differ_is_refused(
    configuration: Configuration, change: str
) -> None:
    _migrate(configuration, (market_data_migrations(),))

    async def alter_and_check(connection: Connection) -> None:
        await connection.execute(change.encode())
        await require_table_contracts(
            connection, "marketdata_trade", (Trade, QualityAssessment)
        )

    async def run(database: Database) -> None:
        await database.transaction(alter_and_check, timeout_seconds=10)

    with pytest.raises(TableContractMismatch, match="marketdata_trade"):
        _with_database(configuration, run)


@pytest.mark.parametrize(
    ("text", "holds"),
    [
        ("0", True),
        ("-0", True),
        ("1.50", True),
        ("1.5E+3", True),
        ("1E+33", True),
        ("9.999999999999999999999999999999999E+33", True),
        ("1E+34", False),
        ("1.5E+33", True),
        ("1.5E+34", False),
        (f"1E-{NUMERIC_LARGEST_SCALE}", True),
        (f"1E-{NUMERIC_LARGEST_SCALE + 1}", False),
        ("0E-16384", False),
    ],
)
def test_a_numeric_column_holds_an_amount_only_where_it_gives_it_back(
    text: str, holds: bool
) -> None:
    assert numeric_holds(amount(text)) is holds


def test_values_that_are_not_amounts_are_not_held() -> None:
    assert not numeric_holds(Decimal("NaN"))
    assert not numeric_holds(Decimal("Infinity"))


@pytest.mark.req("TEC-006")
@pytest.mark.parametrize(
    "text",
    [
        "0",
        "-0",
        "1.50",
        "1.5E+3",
        "1E+33",
        "9.999999999999999999999999999999999E+33",
        f"1E-{NUMERIC_LARGEST_SCALE}",
        "1234567890.123456789012345678901234",
    ],
)
def test_an_amount_a_numeric_column_holds_comes_back_equal(
    configuration: Configuration, text: str
) -> None:
    value = amount(text)
    assert numeric_holds(value)
    ((written,),) = _query(configuration, "SELECT %s::numeric::text", (text,))
    assert isinstance(written, str)
    back = amount(written)
    assert back == value
    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and exponent <= 0 and not value.is_signed():
        # Digits after the point are kept as they are; only a positive exponent and the sign
        # of zero are written otherwise.
        assert back.as_tuple() == value.as_tuple()
