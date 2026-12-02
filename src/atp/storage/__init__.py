"""Storage: the platform's PostgreSQL database (TEC-006): its connections, the one migration
runner and the schema version, and each table's record of the contracts its rows hold.

Requirements: TEC-006 (PostgreSQL 16, V-22 of the values register, with TimescaleDB for the
market-data time series), MIG-012 (migrations keep stored data intact: forward-only, versioned,
each recorded; one that rewrites stored rows runs only after a restorable backup), SEC-005 (the
password comes from the declared server secret, read through `atp.config`, never shown),
ARCH-042 (a transaction's result is an outcome, and UNKNOWN is never SUCCESS), GOV-014 (the
configuration is the one source of the connection's settings). The rules are the Stage 2 plan's
D4 to D6; how to start the database for development and tests is in docs/development.md.

Each system keeps its own tables and migrations (SYS-02's in `atp.marketdata`); this module
gives them the database, runs their migrations, and checks what their tables record.
"""

from atp.storage._database import (
    APPLICATION_NAME,
    Connection,
    Database,
    FailureCause,
    StorageFailure,
    StorageNotConfigured,
    libpq_environment_variables,
)
from atp.storage._migrations import (
    POSTGRESQL_MAJOR_VERSION,
    STORAGE_COMPONENT,
    TIMESCALEDB_LICENSE,
    Backup,
    Migration,
    MigrationRefused,
    TableContractMismatch,
    contract_key,
    load_migrations,
    migrate,
    require_server,
    require_table_contracts,
    schema_version,
)
from atp.storage._numeric import NUMERIC_LARGEST_SCALE, numeric_holds

__all__ = [
    "APPLICATION_NAME",
    "NUMERIC_LARGEST_SCALE",
    "POSTGRESQL_MAJOR_VERSION",
    "STORAGE_COMPONENT",
    "TIMESCALEDB_LICENSE",
    "Backup",
    "Connection",
    "Database",
    "FailureCause",
    "Migration",
    "MigrationRefused",
    "StorageFailure",
    "StorageNotConfigured",
    "TableContractMismatch",
    "contract_key",
    "libpq_environment_variables",
    "load_migrations",
    "migrate",
    "numeric_holds",
    "require_server",
    "require_table_contracts",
    "schema_version",
]
