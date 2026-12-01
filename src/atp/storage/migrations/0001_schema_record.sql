-- atp-migration: keeps-rows
-- atp.storage's own tables: the record of the migrations applied, which is the schema version,
-- and each table's record of the contracts its rows hold, by identity and version (the Stage 2
-- plan's D5 and D6).

CREATE TABLE atp_schema_migration (
    component text NOT NULL CHECK (component ~ '^[a-z][a-z0-9_]*$'),
    version integer NOT NULL CHECK (version >= 1),
    name text NOT NULL,
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    rewrites_rows boolean NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (component, version)
);

CREATE TABLE atp_table_contract (
    table_name text NOT NULL,
    contract_id text NOT NULL,
    contract_version text NOT NULL
        CHECK (contract_version ~ '^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'),
    PRIMARY KEY (table_name, contract_id)
);
