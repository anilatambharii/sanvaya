-- Agent Passports. A row starts as incomplete and is completed once, then never changed.
CREATE TABLE passports (
    run_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    started_at DOUBLE PRECISION NOT NULL,
    team TEXT,
    route TEXT NOT NULL,
    status TEXT NOT NULL,
    stop_reason TEXT NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (run_id, revision)
);

CREATE INDEX passports_started_at ON passports (started_at);
