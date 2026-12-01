-- Budget held for provider calls that have not finished.
CREATE TABLE reservations (
    id TEXT PRIMARY KEY,
    expires_at DOUBLE PRECISION NOT NULL,
    day TEXT NOT NULL,
    month TEXT NOT NULL,
    key_name TEXT,
    team TEXT,
    route TEXT NOT NULL,
    amount_microusd BIGINT NOT NULL
);

-- One row for each provider call that cost something, or may have.
CREATE TABLE spend (
    id TEXT PRIMARY KEY,
    started_at DOUBLE PRECISION NOT NULL,
    key_name TEXT,
    team TEXT,
    route TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    operation TEXT NOT NULL,
    input_tokens BIGINT NOT NULL,
    cached_input_tokens BIGINT NOT NULL,
    output_tokens BIGINT NOT NULL,
    cost_microusd BIGINT,
    usage_source TEXT NOT NULL
);

CREATE INDEX spend_started_at ON spend (started_at);

-- Running totals, so that checking a budget does not read every row of spend.
CREATE TABLE spend_totals (
    scope_kind TEXT NOT NULL,
    scope_value TEXT NOT NULL,
    period TEXT NOT NULL,
    period_start TEXT NOT NULL,
    spent_microusd BIGINT NOT NULL,
    PRIMARY KEY (scope_kind, scope_value, period, period_start)
);

-- Cached answers. They are not redacted.
CREATE TABLE cache (
    team TEXT NOT NULL,
    cache_key TEXT NOT NULL,
    answer TEXT NOT NULL,
    expires_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (team, cache_key)
);

CREATE INDEX cache_expires_at ON cache (expires_at);
