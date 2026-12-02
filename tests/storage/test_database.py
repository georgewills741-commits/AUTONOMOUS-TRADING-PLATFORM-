"""`atp.storage.Database`: connections from the configuration alone, and each transaction's
outcome (TEC-006, SEC-005, ARCH-042, GOV-014; the Stage 2 plan's U6), on a real PostgreSQL 16
with TimescaleDB (TEC-009)."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Awaitable, Callable

import psycopg
import pytest

from atp.config import (
    Configuration,
    DatabaseSettings,
    Environment,
    EnvironmentConfiguration,
    PortableConfiguration,
    Secret,
    SecretDeclaration,
    SecretKind,
)
from atp.contracts import Outcome
from atp.storage import (
    APPLICATION_NAME,
    Connection,
    Database,
    FailureCause,
    StorageFailure,
    StorageNotConfigured,
    libpq_environment_variables,
)
from tests.conftest import DatabaseServer


def _read[T](outcome: Outcome[T, StorageFailure]) -> tuple[str, object]:
    return outcome.fold(
        on_success=lambda value: ("SUCCESS", value),
        on_failure=lambda failure: ("FAILURE", failure),
        on_timeout=lambda: ("TIMEOUT", None),
        on_unknown=lambda: ("UNKNOWN", None),
    )


def _run[T](
    configuration: Configuration,
    work: Callable[[Connection], Awaitable[T]],
    *,
    timeout_seconds: int = 10,
) -> tuple[str, object]:
    async def run() -> tuple[str, object]:
        database = Database(configuration, connect_timeout_seconds=5)
        try:
            return _read(
                await database.transaction(work, timeout_seconds=timeout_seconds)
            )
        finally:
            await database.close()

    return asyncio.run(run())


async def _scalar(connection: Connection, query: str) -> object:
    cursor = await connection.execute(query.encode())
    row = await cursor.fetchone()
    assert row is not None
    return row[0]


def _closed_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port: int = listener.getsockname()[1]
    return port


def test_a_configuration_without_a_database_is_refused() -> None:
    configuration = Configuration(
        portable=PortableConfiguration(platform_id="tests"),
        environment=EnvironmentConfiguration(
            environment=Environment.TESTING, environment_id="tests"
        ),
        secrets=(),
    )
    with pytest.raises(StorageNotConfigured, match="gives no database"):
        Database(configuration, connect_timeout_seconds=5)


@pytest.mark.parametrize("seconds", [1, 0, -2, 86_401, 2.5, True, "5"])
def test_the_connection_timeout_is_whole_seconds_from_two(
    configuration: Configuration, seconds: object
) -> None:
    with pytest.raises(ValueError, match="connection timeout"):
        Database(configuration, connect_timeout_seconds=seconds)  # type: ignore[arg-type]


@pytest.mark.parametrize("seconds", [0, 86_401, 1.5, False])
def test_a_transaction_s_timeout_is_whole_seconds(
    configuration: Configuration, seconds: object
) -> None:
    async def run() -> None:
        database = Database(configuration, connect_timeout_seconds=5)
        with pytest.raises(ValueError, match="timeout"):
            await database.transaction(_noop, timeout_seconds=seconds)  # type: ignore[arg-type]

    asyncio.run(run())


async def _noop(connection: Connection) -> None:
    return None


@pytest.mark.req("SEC-005")
def test_the_password_comes_from_the_declared_server_secret_only(
    database_server: DatabaseServer, database_name: str
) -> None:
    configuration = database_server.configuration(database_name)
    declaration = configuration.secrets[0][0]
    other = Configuration(
        portable=configuration.portable,
        environment=configuration.environment,
        secrets=(),
    )
    with pytest.raises(StorageNotConfigured, match="password secret"):
        Database(other, connect_timeout_seconds=5)
    # A secret of the same name but another kind is not the database's password.
    another_kind = Configuration(
        portable=configuration.portable,
        environment=configuration.environment,
        secrets=(
            (
                SecretDeclaration(name=declaration.name, kind=SecretKind.AI),
                Secret(database_server.password),
            ),
        ),
    )
    with pytest.raises(StorageNotConfigured, match="password secret"):
        Database(another_kind, connect_timeout_seconds=5)
    wrong = Configuration(
        portable=configuration.portable,
        environment=configuration.environment,
        secrets=((declaration, Secret("not-the-password")),),
    )
    kind, failure = _run(wrong, _noop)
    assert kind == "FAILURE"
    assert isinstance(failure, StorageFailure)
    assert failure.cause is FailureCause.CONNECTION_FAILED
    assert "not-the-password" not in repr(failure)
    assert database_server.password not in repr(failure)


@pytest.mark.req("TEC-006", "ARCH-042")
def test_a_transaction_commits_and_gives_its_value(
    configuration: Configuration,
) -> None:
    async def write(connection: Connection) -> int:
        await connection.execute("CREATE TABLE sample (n integer)")
        await connection.execute("INSERT INTO sample VALUES (7)")
        return 7

    async def read(connection: Connection) -> object:
        return await _scalar(connection, "SELECT n FROM sample")

    assert _run(configuration, write) == ("SUCCESS", 7)
    assert _run(configuration, read) == ("SUCCESS", 7)


@pytest.mark.req("GOV-014")
def test_the_connection_takes_its_settings_from_the_configuration_alone(
    configuration: Configuration,
) -> None:
    async def settings(connection: Connection) -> tuple[object, ...]:
        cursor = await connection.execute(
            "SELECT current_database(), current_user, current_setting('search_path'),"
            " current_setting('application_name'), current_setting('client_encoding')"
        )
        row = await cursor.fetchone()
        assert row is not None
        given = {
            option.keyword.decode(): option.val
            for option in connection.pgconn.info
            if option.keyword.decode() in _GIVEN
        }
        return (*row, given)

    database = configuration.environment.database
    assert isinstance(database, DatabaseSettings)
    assert _run(configuration, settings) == (
        "SUCCESS",
        (
            database.name,
            database.user,
            "public",
            APPLICATION_NAME,
            "UTF8",
            {
                "sslmode": b"prefer",
                "sslcertmode": b"disable",
                "gssencmode": b"disable",
                "client_encoding": b"UTF8",
                "options": b"-c search_path=public",
                "application_name": APPLICATION_NAME.encode(),
                "connect_timeout": b"5",
            },
        ),
    )


@pytest.mark.req("GOV-014")
def test_the_connection_s_settings_are_given_explicitly(
    configuration: Configuration, monkeypatch: pytest.MonkeyPatch
) -> None:
    # libpq's own default can equal a setting (the bundled libpq is built without GSSAPI, so
    # its GSS mode is already `disable`): each setting is checked as given, too.
    given: dict[str, object] = {}
    connect = psycopg.AsyncConnection.connect

    async def recording(**settings: object) -> psycopg.AsyncConnection:
        given.update(settings)
        return await connect(**settings)  # type: ignore[arg-type]

    monkeypatch.setattr(psycopg.AsyncConnection, "connect", recording)

    async def nothing(_connection: Connection) -> None:
        return None

    assert _run(configuration, nothing) == ("SUCCESS", None)
    assert {key: given[key] for key in _GIVEN} == {
        "sslmode": "prefer",
        "sslcertmode": "disable",
        "gssencmode": "disable",
        "client_encoding": "UTF8",
        "options": "-c search_path=public",
        "application_name": APPLICATION_NAME,
        "connect_timeout": 5,
    }


_GIVEN = frozenset(
    {
        "sslmode",
        "sslcertmode",
        "gssencmode",
        "client_encoding",
        "options",
        "application_name",
        "connect_timeout",
    }
)


def test_libpq_s_environment_variables_include_those_that_steer_a_connection() -> None:
    assert {
        "PGHOST",
        "PGHOSTADDR",
        "PGPORT",
        "PGDATABASE",
        "PGUSER",
        "PGPASSWORD",
        "PGPASSFILE",
        "PGSERVICE",
        "PGSERVICEFILE",
        "PGSSLMODE",
        "PGSSLCERT",
        "PGSSLKEY",
        "PGSSLROOTCERT",
        "PGSSLCERTMODE",
        "PGCHANNELBINDING",
        "PGREQUIREAUTH",
        "PGGSSENCMODE",
        "PGOPTIONS",
        "PGAPPNAME",
        "PGCLIENTENCODING",
        "PGCONNECT_TIMEOUT",
        "PGTARGETSESSIONATTRS",
        "PGLOADBALANCEHOSTS",
        "PGDATESTYLE",
        "PGTZ",
        "PGGEQO",
        "PGSYSCONFDIR",
        "PGLOCALEDIR",
    } <= libpq_environment_variables()


@pytest.mark.req("GOV-014")
@pytest.mark.parametrize("variable", sorted(libpq_environment_variables()))
def test_a_libpq_environment_variable_refuses_the_database(
    configuration: Configuration, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv(variable, "1")
    with pytest.raises(StorageNotConfigured, match=variable):
        Database(configuration, connect_timeout_seconds=5)


@pytest.mark.req("GOV-014")
def test_a_libpq_environment_variable_set_later_refuses_the_connection(
    configuration: Configuration, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> None:
        database = Database(configuration, connect_timeout_seconds=5)
        monkeypatch.setenv("PGAPPNAME", "another")
        try:
            with pytest.raises(StorageNotConfigured, match="PGAPPNAME"):
                await database.transaction(_noop, timeout_seconds=10)
        finally:
            await database.close()

    asyncio.run(run())


@pytest.mark.req("ARCH-042")
def test_nothing_listening_is_a_connection_failure(
    database_server: DatabaseServer, database_name: str
) -> None:
    configuration = database_server.configuration(database_name, port=_closed_port())
    kind, failure = _run(configuration, _noop)
    assert kind == "FAILURE"
    assert isinstance(failure, StorageFailure)
    assert failure.cause is FailureCause.CONNECTION_FAILED


@pytest.mark.req("ARCH-042")
def test_a_statement_the_server_refuses_is_a_server_error_and_nothing_commits(
    configuration: Configuration,
) -> None:
    async def setup(connection: Connection) -> None:
        await connection.execute("CREATE TABLE sample (n integer)")

    async def refused(connection: Connection) -> None:
        await connection.execute("INSERT INTO sample VALUES (1)")
        await connection.execute("SELECT 1 / 0")

    async def count(connection: Connection) -> object:
        return await _scalar(connection, "SELECT count(*) FROM sample")

    assert _run(configuration, setup) == ("SUCCESS", None)
    kind, failure = _run(configuration, refused)
    assert kind == "FAILURE"
    assert failure == StorageFailure(FailureCause.SERVER_ERROR, "22012")
    assert _run(configuration, count) == ("SUCCESS", 0)


@pytest.mark.req("ARCH-042")
def test_after_a_failure_the_next_transaction_opens_another_connection(
    configuration: Configuration,
) -> None:
    async def pid(connection: Connection) -> object:
        return await _scalar(connection, "SELECT pg_backend_pid()")

    async def refused(connection: Connection) -> None:
        await connection.execute("SELECT 1 / 0")

    async def run() -> list[tuple[str, object]]:
        database = Database(configuration, connect_timeout_seconds=5)
        try:
            return [
                _read(await database.transaction(pid, timeout_seconds=5)),
                _read(await database.transaction(pid, timeout_seconds=5)),
                _read(await database.transaction(refused, timeout_seconds=5)),
                _read(await database.transaction(pid, timeout_seconds=5)),
            ]
        finally:
            await database.close()

    first, second, failed, after = asyncio.run(run())
    assert first == second  # one connection while transactions succeed
    assert failed[0] == "FAILURE"
    assert after[0] == "SUCCESS"
    assert after != first


@pytest.mark.req("ARCH-042")
def test_work_that_runs_out_of_time_before_the_commit_is_a_failure(
    configuration: Configuration,
) -> None:
    async def setup(connection: Connection) -> None:
        await connection.execute("CREATE TABLE sample (n integer)")

    async def slow(connection: Connection) -> None:
        await connection.execute("INSERT INTO sample VALUES (1)")
        await connection.execute("SELECT pg_sleep(5)")

    async def count(connection: Connection) -> object:
        return await _scalar(connection, "SELECT count(*) FROM sample")

    assert _run(configuration, setup) == ("SUCCESS", None)
    assert _run(configuration, slow, timeout_seconds=1) == (
        "FAILURE",
        StorageFailure(FailureCause.TIMED_OUT),
    )
    assert _run(configuration, count) == ("SUCCESS", 0)


def _commit_then(
    monkeypatch: pytest.MonkeyPatch, error: BaseException | None, *, commits: bool
) -> None:
    """Make the next commits commit first when `commits`, then raise `error`, or, when it is
    None, wait without answering."""
    original = psycopg.AsyncConnection.commit

    async def commit(self: Connection) -> None:
        if commits:
            await original(self)
        if error is None:
            await asyncio.sleep(30)
        else:
            raise error

    monkeypatch.setattr(psycopg.AsyncConnection, "commit", commit)


async def _insert(connection: Connection) -> None:
    await connection.execute("CREATE TABLE IF NOT EXISTS sample (n integer)")
    await connection.execute("INSERT INTO sample VALUES (1)")


def _count(configuration: Configuration) -> object:
    async def count(connection: Connection) -> object:
        return await _scalar(connection, "SELECT count(*) FROM sample")

    return _run(configuration, count)


@pytest.mark.req("ARCH-042")
def test_a_commit_without_an_answer_in_time_is_a_timeout(
    configuration: Configuration, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit_then(monkeypatch, None, commits=True)
    assert _run(configuration, _insert, timeout_seconds=1) == ("TIMEOUT", None)
    monkeypatch.undo()
    # It had committed: a TIMEOUT is never read as either result.
    assert _count(configuration) == ("SUCCESS", 1)


@pytest.mark.req("ARCH-042")
@pytest.mark.parametrize(
    "error",
    [
        psycopg.OperationalError("the connection was lost"),
        psycopg.errors.AdminShutdown("terminating connection"),
        psycopg.errors.ConnectionFailure("connection failure"),
    ],
)
def test_a_commit_whose_connection_breaks_is_unknown(
    configuration: Configuration,
    monkeypatch: pytest.MonkeyPatch,
    error: psycopg.Error,
) -> None:
    _commit_then(monkeypatch, error, commits=True)
    assert _run(configuration, _insert) == ("UNKNOWN", None)
    monkeypatch.undo()
    assert _count(configuration) == ("SUCCESS", 1)


@pytest.mark.req("ARCH-042")
def test_a_commit_the_server_refuses_is_a_server_error(
    configuration: Configuration, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit_then(
        monkeypatch, psycopg.errors.SerializationFailure("refused"), commits=False
    )
    assert _run(configuration, _insert) == (
        "FAILURE",
        StorageFailure(FailureCause.SERVER_ERROR, "40001"),
    )


@pytest.mark.req("ARCH-042")
def test_the_work_s_own_error_reaches_the_caller_and_nothing_commits(
    configuration: Configuration,
) -> None:
    async def refusing(connection: Connection) -> None:
        await _insert(connection)
        msg = "refused by the work"
        raise LookupError(msg)

    with pytest.raises(LookupError, match="refused by the work"):
        _run(configuration, refusing)
    assert _run(configuration, _noop) == ("SUCCESS", None)

    async def table(connection: Connection) -> object:
        return await _scalar(connection, "SELECT to_regclass('public.sample') IS NULL")

    assert _run(configuration, table) == ("SUCCESS", True)


@pytest.mark.req("ARCH-042")
def test_a_program_error_reaches_the_caller(configuration: Configuration) -> None:
    async def wrong(connection: Connection) -> None:
        await connection.execute("SELECT %s, %s", (1,))

    with pytest.raises(psycopg.ProgrammingError):
        _run(configuration, wrong)


def test_one_transaction_runs_at_a_time(configuration: Configuration) -> None:
    events: list[str] = []

    async def slow(connection: Connection) -> None:
        events.append("slow starts")
        await connection.execute("SELECT pg_sleep(0.5)")
        events.append("slow ends")

    async def quick(connection: Connection) -> None:
        events.append("quick starts")

    async def run() -> None:
        database = Database(configuration, connect_timeout_seconds=5)
        try:
            first = asyncio.create_task(database.transaction(slow, timeout_seconds=5))
            await asyncio.sleep(0.05)
            await database.transaction(quick, timeout_seconds=5)
            await first
        finally:
            await database.close()

    asyncio.run(run())
    assert events == ["slow starts", "slow ends", "quick starts"]


@pytest.mark.req("ARCH-042")
def test_a_server_that_never_answers_is_a_connection_failure(
    database_server: DatabaseServer, database_name: str
) -> None:
    # A listener that accepts connections and never answers: the transaction's own time runs
    # out while connecting, before anything was sent.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        configuration = database_server.configuration(
            database_name, port=listener.getsockname()[1]
        )

        async def run() -> tuple[str, object]:
            database = Database(configuration, connect_timeout_seconds=30)
            try:
                return _read(await database.transaction(_noop, timeout_seconds=1))
            finally:
                await database.close()

        assert asyncio.run(run()) == (
            "FAILURE",
            StorageFailure(FailureCause.CONNECTION_FAILED),
        )


@pytest.mark.req("ARCH-042")
def test_a_refusal_while_connecting_is_a_connection_failure_whatever_its_sqlstate(
    configuration: Configuration, monkeypatch: pytest.MonkeyPatch
) -> None:
    # psycopg gives no SQLSTATE for a refused connection now; one that did would still mean
    # that nothing was attempted.
    async def refuse(*_arguments: object, **_options: object) -> Connection:
        raise psycopg.errors.InvalidPassword("password authentication failed")

    monkeypatch.setattr(psycopg.AsyncConnection, "connect", refuse)
    assert _run(configuration, _noop) == (
        "FAILURE",
        StorageFailure(FailureCause.CONNECTION_FAILED, "28P01"),
    )
