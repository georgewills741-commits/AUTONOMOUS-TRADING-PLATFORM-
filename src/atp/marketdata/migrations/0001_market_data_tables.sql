-- atp-migration: keeps-rows
-- SYS-02's tables (the Stage 2 plan's U6 and D6; MKD-005, MKD-007, MKD-010): one for each kind
-- of item, each item with the quality assessment made when it was validated; quarantined items
-- with their records; adapters' records of input they could not translate; and the record of
-- data received and not stored. Amounts are NUMERIC, and the contracts check them again when
-- they are read. Every table but the gaps' is a hypertable of one-day chunks of nanoseconds,
-- retained for V-18 and then dropped, the OHLCV, trade, and order-book snapshot tables after
-- their Parquet archive is verified (TEC-012). Each table records its contracts (D5).

CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE marketdata_market_metadata (
    venue text NOT NULL,
    base text NOT NULL,
    quote text NOT NULL,
    instrument_type text NOT NULL,
    settle text,
    venue_symbol text NOT NULL,
    status text NOT NULL,
    price_increment numeric,
    quantity_increment numeric,
    minimum_quantity numeric,
    minimum_notional numeric,
    contract_size numeric,
    event_time_ns bigint,
    event_time_resolution text,
    receive_time_ns bigint NOT NULL,
    evidence_id text NOT NULL,
    lineage_source text NOT NULL,
    lineage_adapter text NOT NULL,
    lineage_adapter_version text NOT NULL,
    assessed_time_ns bigint NOT NULL,
    freshness text NOT NULL,
    age_ns bigint NOT NULL,
    quality_score smallint NOT NULL,
    quality_rule_version text NOT NULL,
    validation_version text NOT NULL,
    PRIMARY KEY (evidence_id, receive_time_ns)
);
SELECT create_hypertable('marketdata_market_metadata', by_range('receive_time_ns', 86400000000000));

CREATE TABLE marketdata_ticker (
    venue text NOT NULL,
    base text NOT NULL,
    quote text NOT NULL,
    instrument_type text NOT NULL,
    settle text,
    bid numeric,
    bid_size numeric,
    ask numeric,
    ask_size numeric,
    last numeric,
    base_volume_24h numeric,
    event_time_ns bigint,
    event_time_resolution text,
    receive_time_ns bigint NOT NULL,
    evidence_id text NOT NULL,
    lineage_source text NOT NULL,
    lineage_adapter text NOT NULL,
    lineage_adapter_version text NOT NULL,
    assessed_time_ns bigint NOT NULL,
    freshness text NOT NULL,
    age_ns bigint NOT NULL,
    quality_score smallint NOT NULL,
    quality_rule_version text NOT NULL,
    validation_version text NOT NULL,
    PRIMARY KEY (evidence_id, receive_time_ns)
);
SELECT create_hypertable('marketdata_ticker', by_range('receive_time_ns', 86400000000000));

CREATE TABLE marketdata_trade (
    venue text NOT NULL,
    base text NOT NULL,
    quote text NOT NULL,
    instrument_type text NOT NULL,
    settle text,
    price numeric NOT NULL,
    quantity numeric NOT NULL,
    taker_side text,
    venue_trade_id text,
    event_time_ns bigint,
    event_time_resolution text,
    receive_time_ns bigint NOT NULL,
    evidence_id text NOT NULL,
    lineage_source text NOT NULL,
    lineage_adapter text NOT NULL,
    lineage_adapter_version text NOT NULL,
    assessed_time_ns bigint NOT NULL,
    freshness text NOT NULL,
    age_ns bigint NOT NULL,
    quality_score smallint NOT NULL,
    quality_rule_version text NOT NULL,
    validation_version text NOT NULL,
    PRIMARY KEY (evidence_id, receive_time_ns)
);
SELECT create_hypertable('marketdata_trade', by_range('receive_time_ns', 86400000000000));

CREATE TABLE marketdata_book_snapshot (
    venue text NOT NULL,
    base text NOT NULL,
    quote text NOT NULL,
    instrument_type text NOT NULL,
    settle text,
    bid_prices numeric[] NOT NULL,
    bid_quantities numeric[] NOT NULL,
    ask_prices numeric[] NOT NULL,
    ask_quantities numeric[] NOT NULL,
    sequence bigint,
    event_time_ns bigint,
    event_time_resolution text,
    receive_time_ns bigint NOT NULL,
    evidence_id text NOT NULL,
    lineage_source text NOT NULL,
    lineage_adapter text NOT NULL,
    lineage_adapter_version text NOT NULL,
    assessed_time_ns bigint NOT NULL,
    freshness text NOT NULL,
    age_ns bigint NOT NULL,
    quality_score smallint NOT NULL,
    quality_rule_version text NOT NULL,
    validation_version text NOT NULL,
    PRIMARY KEY (evidence_id, receive_time_ns)
);
SELECT create_hypertable('marketdata_book_snapshot', by_range('receive_time_ns', 86400000000000));

CREATE TABLE marketdata_book_update (
    venue text NOT NULL,
    base text NOT NULL,
    quote text NOT NULL,
    instrument_type text NOT NULL,
    settle text,
    bid_prices numeric[] NOT NULL,
    bid_quantities numeric[] NOT NULL,
    ask_prices numeric[] NOT NULL,
    ask_quantities numeric[] NOT NULL,
    first_sequence bigint,
    last_sequence bigint,
    previous_sequence bigint,
    event_time_ns bigint,
    event_time_resolution text,
    receive_time_ns bigint NOT NULL,
    evidence_id text NOT NULL,
    lineage_source text NOT NULL,
    lineage_adapter text NOT NULL,
    lineage_adapter_version text NOT NULL,
    assessed_time_ns bigint NOT NULL,
    freshness text NOT NULL,
    age_ns bigint NOT NULL,
    quality_score smallint NOT NULL,
    quality_rule_version text NOT NULL,
    validation_version text NOT NULL,
    PRIMARY KEY (evidence_id, receive_time_ns)
);
SELECT create_hypertable('marketdata_book_update', by_range('receive_time_ns', 86400000000000));

CREATE TABLE marketdata_ohlcv_bar (
    venue text NOT NULL,
    base text NOT NULL,
    quote text NOT NULL,
    instrument_type text NOT NULL,
    settle text,
    interval_seconds bigint NOT NULL,
    open_time_ns bigint NOT NULL,
    open numeric NOT NULL,
    high numeric NOT NULL,
    low numeric NOT NULL,
    close numeric NOT NULL,
    base_volume numeric NOT NULL,
    quote_volume numeric,
    closed boolean NOT NULL,
    event_time_ns bigint,
    event_time_resolution text,
    receive_time_ns bigint NOT NULL,
    evidence_id text NOT NULL,
    lineage_source text NOT NULL,
    lineage_adapter text NOT NULL,
    lineage_adapter_version text NOT NULL,
    assessed_time_ns bigint NOT NULL,
    freshness text NOT NULL,
    age_ns bigint NOT NULL,
    quality_score smallint NOT NULL,
    quality_rule_version text NOT NULL,
    validation_version text NOT NULL,
    PRIMARY KEY (evidence_id, receive_time_ns)
);
SELECT create_hypertable('marketdata_ohlcv_bar', by_range('receive_time_ns', 86400000000000));

CREATE TABLE marketdata_funding_rate (
    venue text NOT NULL,
    base text NOT NULL,
    quote text NOT NULL,
    instrument_type text NOT NULL,
    settle text,
    rate numeric NOT NULL,
    funding_time_ns bigint,
    interval_seconds bigint,
    event_time_ns bigint,
    event_time_resolution text,
    receive_time_ns bigint NOT NULL,
    evidence_id text NOT NULL,
    lineage_source text NOT NULL,
    lineage_adapter text NOT NULL,
    lineage_adapter_version text NOT NULL,
    assessed_time_ns bigint NOT NULL,
    freshness text NOT NULL,
    age_ns bigint NOT NULL,
    quality_score smallint NOT NULL,
    quality_rule_version text NOT NULL,
    validation_version text NOT NULL,
    PRIMARY KEY (evidence_id, receive_time_ns)
);
SELECT create_hypertable('marketdata_funding_rate', by_range('receive_time_ns', 86400000000000));

CREATE TABLE marketdata_venue_state (
    venue text NOT NULL,
    status text NOT NULL,
    cause text,
    event_time_ns bigint,
    event_time_resolution text,
    receive_time_ns bigint NOT NULL,
    evidence_id text NOT NULL,
    lineage_source text NOT NULL,
    lineage_adapter text NOT NULL,
    lineage_adapter_version text NOT NULL,
    assessed_time_ns bigint NOT NULL,
    freshness text NOT NULL,
    age_ns bigint NOT NULL,
    quality_score smallint NOT NULL,
    quality_rule_version text NOT NULL,
    validation_version text NOT NULL,
    PRIMARY KEY (evidence_id, receive_time_ns)
);
SELECT create_hypertable('marketdata_venue_state', by_range('receive_time_ns', 86400000000000));

CREATE TABLE marketdata_quarantine (
    evidence_id text NOT NULL,
    venue text NOT NULL,
    base text,
    quote text,
    instrument_type text,
    settle text,
    market_venue text,
    stream text NOT NULL,
    cause text NOT NULL,
    quarantined_time_ns bigint NOT NULL,
    rule_version text NOT NULL,
    item_contract_id text NOT NULL,
    item_contract_version text NOT NULL,
    item json NOT NULL,
    PRIMARY KEY (evidence_id, quarantined_time_ns)
);
SELECT create_hypertable('marketdata_quarantine', by_range('quarantined_time_ns', 86400000000000));

CREATE TABLE marketdata_untranslatable_input (
    venue text NOT NULL,
    stream text NOT NULL,
    lineage_source text NOT NULL,
    lineage_adapter text NOT NULL,
    lineage_adapter_version text NOT NULL,
    receive_time_ns bigint NOT NULL,
    cause text NOT NULL,
    content_sha256 text NOT NULL,
    content_length bigint NOT NULL,
    PRIMARY KEY (venue, stream, content_sha256, receive_time_ns)
);
SELECT create_hypertable('marketdata_untranslatable_input', by_range('receive_time_ns', 86400000000000));

CREATE TABLE marketdata_gap (
    gap_id text NOT NULL,
    record_kind text NOT NULL,
    venue text NOT NULL,
    base text,
    quote text,
    instrument_type text,
    settle text,
    market_venue text,
    stream text NOT NULL,
    cause text NOT NULL,
    records bigint NOT NULL,
    first_receive_time_ns bigint NOT NULL,
    last_receive_time_ns bigint NOT NULL,
    recorded_time_ns bigint NOT NULL,
    PRIMARY KEY (gap_id)
);

INSERT INTO atp_table_contract (table_name, contract_id, contract_version) VALUES
    ('marketdata_market_metadata', 'atp.marketdata.market-metadata', '1.0'),
    ('marketdata_market_metadata', 'atp.marketdata.quality', '1.0'),
    ('marketdata_ticker', 'atp.marketdata.ticker', '1.0'),
    ('marketdata_ticker', 'atp.marketdata.quality', '1.0'),
    ('marketdata_trade', 'atp.marketdata.trade', '1.0'),
    ('marketdata_trade', 'atp.marketdata.quality', '1.0'),
    ('marketdata_book_snapshot', 'atp.marketdata.book-snapshot', '1.0'),
    ('marketdata_book_snapshot', 'atp.marketdata.quality', '1.0'),
    ('marketdata_book_update', 'atp.marketdata.book-update', '1.0'),
    ('marketdata_book_update', 'atp.marketdata.quality', '1.0'),
    ('marketdata_ohlcv_bar', 'atp.marketdata.ohlcv-bar', '1.0'),
    ('marketdata_ohlcv_bar', 'atp.marketdata.quality', '1.0'),
    ('marketdata_funding_rate', 'atp.marketdata.funding-rate', '1.0'),
    ('marketdata_funding_rate', 'atp.marketdata.quality', '1.0'),
    ('marketdata_venue_state', 'atp.marketdata.venue-state', '1.0'),
    ('marketdata_venue_state', 'atp.marketdata.quality', '1.0'),
    ('marketdata_quarantine', 'atp.marketdata.quarantine-record', '2.0'),
    ('marketdata_untranslatable_input', 'atp.marketdata.untranslatable-input', '1.0'),
    ('marketdata_gap', 'atp.marketdata.data-gap', '1.0');
