CREATE TABLE stores (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
    schedule_cron TEXT,
    needs_auth INTEGER NOT NULL DEFAULT 0 CHECK (needs_auth IN (0, 1)),
    last_run_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE runs (
    id TEXT PRIMARY KEY,
    store_id TEXT NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    "trigger" TEXT NOT NULL CHECK ("trigger" IN ('manual', 'scheduled', 'post_login')),
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'needs_auth', 'failed')),
    container_id TEXT,
    exit_code INTEGER,
    error TEXT,
    started_at TEXT,
    finished_at TEXT,
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX idx_runs_store_created ON runs(store_id, created_at DESC);
CREATE INDEX idx_runs_status ON runs(status);

CREATE TABLE claimed_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store_id TEXT NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    run_id TEXT REFERENCES runs(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    claimed_at TEXT NOT NULL,
    notified_at TEXT,
    raw_line TEXT,
    UNIQUE (store_id, title)
) STRICT;

CREATE INDEX idx_claimed_items_store_claimed ON claimed_items(store_id, claimed_at DESC);
CREATE INDEX idx_claimed_items_run ON claimed_items(run_id);

CREATE TABLE auth_sessions (
    id TEXT PRIMARY KEY,
    store_id TEXT NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    container_id TEXT,
    status TEXT NOT NULL CHECK (status IN ('starting', 'active', 'closing', 'closed', 'expired', 'failed')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    closed_at TEXT
) STRICT;

CREATE INDEX idx_auth_sessions_store_status ON auth_sessions(store_id, status);
CREATE INDEX idx_auth_sessions_expires ON auth_sessions(expires_at);

CREATE TABLE drop_workers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    platform TEXT NOT NULL CHECK (platform IN ('twitch', 'kick')),
    container_id TEXT,
    status TEXT NOT NULL CHECK (status IN ('stopped', 'starting', 'running', 'stopping', 'failed')),
    desired_state TEXT NOT NULL CHECK (desired_state IN ('running', 'stopped')),
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE INDEX idx_drop_workers_platform ON drop_workers(platform);
