-- One run can now cover several stores, and all enabled stores share one schedule.
CREATE TABLE runs_new (
    id TEXT PRIMARY KEY,
    "trigger" TEXT NOT NULL CHECK ("trigger" IN ('manual', 'scheduled', 'post_login')),
    status TEXT NOT NULL CHECK (
        status IN ('queued', 'running', 'succeeded', 'needs_auth', 'failed', 'cancelled')
    ),
    container_id TEXT,
    exit_code INTEGER,
    error TEXT,
    started_at TEXT,
    finished_at TEXT,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE run_stores (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    store_id TEXT NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('queued', 'running', 'succeeded', 'needs_auth', 'failed', 'cancelled')
    ),
    PRIMARY KEY (run_id, store_id)
) STRICT;

INSERT INTO runs_new (id, "trigger", status, container_id, exit_code, error,
                      started_at, finished_at, created_at)
SELECT id, "trigger", status, container_id, exit_code, error,
       started_at, finished_at, created_at
FROM runs ORDER BY rowid;

INSERT INTO run_stores (run_id, store_id, position, status)
SELECT id, store_id, 0, status FROM runs;

DROP TABLE runs;
ALTER TABLE runs_new RENAME TO runs;

CREATE INDEX idx_runs_created ON runs(created_at DESC);
CREATE INDEX idx_runs_status ON runs(status);
CREATE INDEX idx_run_stores_store ON run_stores(store_id);

-- The old schedules counted weekdays from Monday = 0. Names mean the same thing everywhere.
UPDATE stores
SET schedule_cron =
    rtrim(schedule_cron, replace(schedule_cron, ' ', ''))
    || replace(replace(replace(replace(replace(replace(replace(
        replace(schedule_cron, rtrim(schedule_cron, replace(schedule_cron, ' ', '')), ''),
        '0', 'mon'), '1', 'tue'), '2', 'wed'), '3', 'thu'), '4', 'fri'), '5', 'sat'), '6', 'sun')
WHERE schedule_cron GLOB '* *[0-6]*' AND schedule_cron NOT GLOB '* */*[0-9]';

-- Keep the schedule most enabled stores used. Stores that only ran by hand stay that way.
INSERT INTO app_settings (key, value, encrypted, updated_at)
SELECT 'claim_schedule',
       COALESCE(
           (SELECT schedule_cron FROM stores
            WHERE enabled = 1 AND schedule_cron IS NOT NULL
            GROUP BY schedule_cron
            ORDER BY COUNT(*) DESC, schedule_cron
            LIMIT 1),
           ''
       ),
       0,
       strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
WHERE EXISTS (SELECT 1 FROM stores WHERE enabled = 1);

ALTER TABLE stores DROP COLUMN schedule_cron;
