"""The platform's database through one connection, and each transaction's result as an outcome
(TEC-006, SEC-005, ARCH-042; the Stage 2 plan's D4 and D6).

The connection is made from the environment's `database` settings and the password of its
declared server secret, read through `atp.config` from the process environment, never from a
file or another variable. The parameters that decide where the connection goes, as whom, and
how (host, port, database, user, password, timeout, TLS and GSS encryption, client
certificate, options, encoding, and application name) are given explicitly, and the database
refuses to connect (`StorageNotConfigured`) while any of libpq's own environment variables is
set: those of its connection options, which libpq itself lists (`libpq_environment_variables`),
and the session settings and files it also reads. So no variable of libpq's own changes the
connection, and the configuration stays its one source of settings (GOV-014). No password file
or service file is read, since the password is given and no service is named, and no client
certificate is sent. libpq still reads, from the directory `HOME` names,
`~/.postgresql/root.crt` and `root.crl`: with `prefer`, a root certificate there makes it verify
the server's certificate and, if that fails, connect without TLS; OpenSSL reads its own
configuration.

`Database.transaction` runs the caller's work in one transaction and gives its outcome:

- SUCCESS: the transaction committed;
- FAILURE: it did not commit: no connection could be made (`CONNECTION_FAILED`, whatever the
  server answered), the connection broke or the work ran out of time before the commit was
  sent, so the server can only roll it back (`CONNECTION_FAILED`, `TIMED_OUT`), or the server
  refused a statement or the commit with an error of its own (`SERVER_ERROR`);
- TIMEOUT: the commit was sent and no answer came in time: it may or may not have committed;
- UNKNOWN: the connection broke while the commit was sent or answered: it may or may not have
  committed.

After any result but SUCCESS the connection is closed, and the next transaction opens another.
An exception the work raises that is not the database's (a refusal of what it read, say) rolls
the transaction back, closes the connection, and reaches the caller unchanged, as does a
refusal to connect while libpq's environment variables are set.
"""

from __future__ import annotations

import asyncio
import enum
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final, final

import psycopg
from psycopg import pq
from psycopg.rows import TupleRow

from atp.config import Configuration, DatabaseSettings, Secret, SecretKind
from atp.contracts import Outcome

Connection = psycopg.AsyncConnection[TupleRow]
"""A connection to the platform's database, as the work of a transaction receives it."""

APPLICATION_NAME: Final = "atp"
"""The name the platform's connections give the server, which shows it in `pg_stat_activity`."""

# libpq's own advice is a connection timeout of at least 2 seconds; a day is far beyond any use.
_SHORTEST_CONNECT_TIMEOUT: Final = 2
_LONGEST_TIMEOUT: Final = 86_400
# A server error whose class says the connection itself failed (08), or that an operator or the
# server stopped the session or its statement (57: a shutdown, a terminated session, a cancelled
# statement): received during a commit, it leaves the commit's result unknown, and before the
# commit it is read as a broken connection, which a writer may try again.
_CONNECTION_CLASSES: Final = frozenset({"08", "57"})
# The environment variables libpq reads besides its connection options' (each option's `envvar`,
# which libpq itself lists): the session settings it sends (date style, time zone, the genetic
# query optimizer) and the directories and service file it reads.
_LIBPQ_OTHER_VARIABLES: Final = frozenset(
    {"PGDATESTYLE", "PGTZ", "PGGEQO", "PGSYSCONFDIR", "PGSERVICEFILE", "PGLOCALEDIR"}
)


class _Phase(enum.Enum):
    CONNECTING = enum.auto()
    WORKING = enum.auto()
    COMMITTING = enum.auto()


class StorageNotConfigured(ValueError):
    """The configuration gives no database, or not its password, or the process environment
    sets a variable libpq would read."""


class FailureCause(enum.Enum):
    """Why a transaction did not commit."""

    CONNECTION_FAILED = "connection-failed"
    """No connection could be made, or it broke before the commit was sent."""
    SERVER_ERROR = "server-error"
    """The server refused a statement, or the commit, with an error of its own."""
    TIMED_OUT = "timed-out"
    """The work did not finish in time, before the commit was sent."""


@dataclass(frozen=True, slots=True)
class StorageFailure:
    """Why a transaction did not commit, and the server's SQLSTATE where it sent one. The
    server's message is not kept: it can quote the data."""

    cause: FailureCause
    sqlstate: str | None = None


def libpq_environment_variables() -> frozenset[str]:
    """libpq's own environment variables: those of its connection options, as the linked libpq
    lists them, and the session settings and files it also reads. `HOME`, through which libpq
    finds its certificate files, and OpenSSL's variables are not libpq's own."""
    options = frozenset(
        option.envvar.decode("ascii")
        for option in pq.Conninfo.get_defaults()
        if option.envvar
    )
    return options | _LIBPQ_OTHER_VARIABLES


def _refuse_libpq_environment() -> None:
    present = sorted(
        name for name in libpq_environment_variables() if name in os.environ
    )
    if present:
        msg = (
            f"libpq's environment variables are set ({', '.join(present)}): the "
            "configuration is the one source of the database's settings"
        )
        raise StorageNotConfigured(msg)


def _password(configuration: Configuration, database: DatabaseSettings) -> Secret:
    for declaration, secret in configuration.secrets:
        if (
            declaration.name == database.password_secret
            and declaration.kind is SecretKind.SERVER
        ):
            return secret
    msg = "the database's password secret is not among the loaded secrets"
    raise StorageNotConfigured(msg)


def _seconds(value: object, shortest: int, name: str) -> int:
    if type(value) is not int or not shortest <= value <= _LONGEST_TIMEOUT:
        msg = f"{name} is whole seconds, from {shortest} to {_LONGEST_TIMEOUT:,}"
        raise ValueError(msg)
    return value


@final
class Database:
    """The platform's database, through one connection opened when a transaction first needs
    it and again after a transaction that did not succeed. One transaction runs at a time."""

    def __init__(
        self, configuration: Configuration, *, connect_timeout_seconds: int
    ) -> None:
        database = configuration.environment.database
        if database is None:
            msg = "the environment's configuration gives no database"
            raise StorageNotConfigured(msg)
        _refuse_libpq_environment()
        self._settings = database
        self._password = _password(configuration, database)
        self._connect_timeout = _seconds(
            connect_timeout_seconds,
            _SHORTEST_CONNECT_TIMEOUT,
            "the connection timeout",
        )
        self._connection: Connection | None = None
        self._lock = asyncio.Lock()

    async def _connect(self) -> Connection:
        _refuse_libpq_environment()
        settings = self._settings
        return await psycopg.AsyncConnection.connect(
            host=settings.host,
            port=settings.port,
            dbname=settings.name,
            user=settings.user,
            password=self._password.reveal(),
            connect_timeout=self._connect_timeout,
            # TLS when the server offers it, libpq's own default, given so that it is the
            # code's; requiring TLS, with the server's certificate verified, is production
            # hardening (SEC-009), with its own setting.
            sslmode="prefer",
            # No client certificate is sent, from the home directory or elsewhere.
            sslcertmode="disable",
            # Kerberos is not used: no GSS encryption is tried.
            gssencmode="disable",
            application_name=APPLICATION_NAME,
            client_encoding="UTF8",
            options="-c search_path=public",
        )

    async def _discard(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            # Closing does not wait for the server; a statement it is still running ends
            # without committing, since no commit was sent for it.
            await connection.close()

    async def transaction[T](
        self, work: Callable[[Connection], Awaitable[T]], *, timeout_seconds: int
    ) -> Outcome[T, StorageFailure]:
        """Run `work` in one transaction, then commit it, within `timeout_seconds` in all
        (connecting included), and give the outcome."""
        _seconds(timeout_seconds, 1, "a transaction's timeout")
        async with self._lock:
            return await self._transaction(work, timeout_seconds)

    async def _transaction[T](
        self, work: Callable[[Connection], Awaitable[T]], timeout_seconds: int
    ) -> Outcome[T, StorageFailure]:
        phase = _Phase.CONNECTING
        try:
            async with asyncio.timeout(timeout_seconds):
                if self._connection is None:
                    self._connection = await self._connect()
                connection = self._connection
                phase = _Phase.WORKING
                value = await work(connection)
                phase = _Phase.COMMITTING
                await connection.commit()
        except TimeoutError:
            await self._discard()
            if phase is _Phase.COMMITTING:
                return Outcome.timeout()
            if phase is _Phase.CONNECTING:
                return Outcome.failure(StorageFailure(FailureCause.CONNECTION_FAILED))
            return Outcome.failure(StorageFailure(FailureCause.TIMED_OUT))
        except psycopg.Error as error:
            await self._discard()
            sqlstate = error.sqlstate
            if phase is _Phase.CONNECTING:
                # No connection was made, whatever the server said: nothing was attempted.
                return Outcome.failure(
                    StorageFailure(FailureCause.CONNECTION_FAILED, sqlstate)
                )
            if sqlstate is None and not isinstance(error, psycopg.OperationalError):
                # The program's own error (a statement or a value it cannot send), raised
                # before anything reached the server: not the database's state.
                raise
            lost = sqlstate is None or sqlstate[:2] in _CONNECTION_CLASSES
            if phase is _Phase.COMMITTING:
                if lost:
                    return Outcome.unknown()
                return Outcome.failure(
                    StorageFailure(FailureCause.SERVER_ERROR, sqlstate)
                )
            if lost:
                return Outcome.failure(
                    StorageFailure(FailureCause.CONNECTION_FAILED, sqlstate)
                )
            return Outcome.failure(StorageFailure(FailureCause.SERVER_ERROR, sqlstate))
        except BaseException:
            # The work's own refusal, or a cancellation: nothing is committed, unless the
            # commit was being sent, and the connection is not reused.
            await self._discard()
            raise
        return Outcome.success(value)

    async def close(self) -> None:
        """Close the connection, if one is open."""
        async with self._lock:
            await self._discard()
