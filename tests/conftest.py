"""Test-session setup: the platform's decimal context, set once as at process start, and the
database the storage tests run against (TEC-009; the Stage 2 plan's U6).

The database is PostgreSQL 16 with TimescaleDB, from the image named by its digest, started once
per test session by testcontainers with `timescaledb.license=apache`, and only when a test asks
for it; each such test gets a database of its own, dropped after it. The Docker daemon must be
running, and the image is pulled if it is not present (docs/development.md, "Checks"). Ryuk,
testcontainers' helper that removes containers left by a crashed session, is not used, so no
other image is pulled; the session stops its container itself. libpq's environment variables
are removed for the session, since the platform refuses to connect while one is set; a test
that needs one sets it itself.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from dataclasses import dataclass

import psycopg
import pytest
from psycopg import sql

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
from atp.numeric import configure_decimal_context
from atp.storage import libpq_environment_variables

configure_decimal_context()


@pytest.fixture(scope="session", autouse=True)
def _without_libpq_environment() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        for name in libpq_environment_variables():
            patch.delenv(name, raising=False)
        yield


TIMESCALEDB_IMAGE = (
    "timescale/timescaledb"
    "@sha256:2f87efeaec6fbdd3ba4a6993b921c05d069cd8e980792cb23c7c5f32a6fe68a7"
)
"""PostgreSQL 16.15 with TimescaleDB 2.32.0, Docker Hub's `2.32.0-pg16` index, by its digest
(the Stage 2 record, "Checkpoint A: environment readiness"); the workflow pulls the same."""

CREDENTIAL_VARIABLE = "ATP_TEST_DATABASE_CREDENTIAL"
"""The secret the tests' configurations declare the database password under."""


@dataclass(frozen=True)
class DatabaseServer:
    """The test session's database server: where it listens, and its superuser."""

    host: str
    port: int
    user: str
    password: str

    def admin(self) -> psycopg.Connection[tuple[object, ...]]:
        """A connection, in autocommit, to the server's own database."""
        return psycopg.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            dbname="postgres",
            autocommit=True,
        )

    def connect(self, database: str) -> psycopg.Connection[tuple[object, ...]]:
        """A connection of another session to `database`, in a transaction."""
        return psycopg.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            dbname=database,
        )

    def configuration(self, database: str, *, port: int | None = None) -> Configuration:
        """A testing environment's configuration of `database` on this server, or on another
        port, with the password as its declared server secret."""
        declaration = SecretDeclaration(
            name=CREDENTIAL_VARIABLE, kind=SecretKind.SERVER
        )
        environment = EnvironmentConfiguration(
            environment=Environment.TESTING,
            environment_id="tests",
            secrets=(declaration,),
            database=DatabaseSettings(
                host=self.host,
                port=self.port if port is None else port,
                name=database,
                user=self.user,
                password_secret=CREDENTIAL_VARIABLE,
            ),
        )
        return Configuration(
            portable=PortableConfiguration(platform_id="tests"),
            environment=environment,
            secrets=((declaration, Secret(self.password)),),
        )


@pytest.fixture(scope="session")
def database_server() -> Iterator[DatabaseServer]:
    from testcontainers.community.postgres import PostgresContainer
    from testcontainers.core.config import testcontainers_config

    testcontainers_config.ryuk_disabled = True
    password = secrets.token_hex(16)
    container = PostgresContainer(
        TIMESCALEDB_IMAGE, username="atp", password=password, dbname="atp", driver=None
    ).with_command("postgres -c timescaledb.license=apache")
    with container:
        yield DatabaseServer(
            host=container.get_container_host_ip(),
            port=int(container.get_exposed_port(5432)),
            user="atp",
            password=password,
        )


@pytest.fixture
def database_name(database_server: DatabaseServer) -> Iterator[str]:
    """A new, empty database of its own for one test, dropped after it."""
    name = f"test_{secrets.token_hex(8)}"
    with database_server.admin() as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    yield name
    with database_server.admin() as admin:
        admin.execute(
            sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
        )


@pytest.fixture
def configuration(database_server: DatabaseServer, database_name: str) -> Configuration:
    """A configuration of the test's own database."""
    return database_server.configuration(database_name)
