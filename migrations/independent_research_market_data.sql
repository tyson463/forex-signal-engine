-- Independent research market-data store. Does not touch trading or cTrader tables.
CREATE TABLE IF NOT EXISTS research_market_data_batches (
    batch_id BIGSERIAL PRIMARY KEY,
    source_name TEXT NOT NULL,
    source_reference TEXT,
    timeframe TEXT NOT NULL CHECK (timeframe = 'M15'),
    imported_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    file_sha256 CHAR(64) NOT NULL,
    rows_received INTEGER NOT NULL CHECK (rows_received >= 0),
    rows_inserted INTEGER NOT NULL CHECK (rows_inserted >= 0),
    rows_rejected INTEGER NOT NULL CHECK (rows_rejected >= 0),
    first_candle_at TIMESTAMPTZ,
    last_candle_at TIMESTAMPTZ,
    notes TEXT,
    UNIQUE (file_sha256, timeframe)
);

CREATE TABLE IF NOT EXISTS research_market_candles (
    symbol TEXT NOT NULL CHECK (symbol ~ '^[A-Z]{6}$'),
    timeframe TEXT NOT NULL CHECK (timeframe = 'M15'),
    candle_at TIMESTAMPTZ NOT NULL,
    open DOUBLE PRECISION NOT NULL CHECK (open > 0),
    high DOUBLE PRECISION NOT NULL CHECK (high > 0),
    low DOUBLE PRECISION NOT NULL CHECK (low > 0),
    close DOUBLE PRECISION NOT NULL CHECK (close > 0),
    tick_volume BIGINT CHECK (tick_volume IS NULL OR tick_volume >= 0),
    spread_pips DOUBLE PRECISION CHECK (spread_pips IS NULL OR spread_pips >= 0),
    source_name TEXT NOT NULL,
    source_batch_id BIGINT REFERENCES research_market_data_batches(batch_id),
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (symbol, timeframe, candle_at),
    CHECK (high >= GREATEST(open, close, low)),
    CHECK (low <= LEAST(open, close, high))
);

CREATE INDEX IF NOT EXISTS research_market_candles_time_idx
    ON research_market_candles (timeframe, candle_at);
CREATE INDEX IF NOT EXISTS research_market_candles_symbol_time_idx
    ON research_market_candles (symbol, candle_at DESC);

CREATE TABLE IF NOT EXISTS research_market_data_quality (
    quality_id BIGSERIAL PRIMARY KEY,
    batch_id BIGINT NOT NULL REFERENCES research_market_data_batches(batch_id) ON DELETE CASCADE,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL CHECK (timeframe = 'M15'),
    candle_count BIGINT NOT NULL,
    duplicate_count BIGINT NOT NULL,
    invalid_count BIGINT NOT NULL,
    gap_count BIGINT NOT NULL,
    first_candle_at TIMESTAMPTZ,
    last_candle_at TIMESTAMPTZ,
    assessed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (batch_id, symbol)
);
