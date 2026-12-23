CREATE TABLE notification_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event TEXT NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('ntfy', 'discord', 'webhook')),
    store_id TEXT,
    run_id TEXT,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('sent', 'failed')),
    error TEXT,
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX idx_notification_deliveries_created
    ON notification_deliveries(created_at DESC, id DESC);
CREATE INDEX idx_notification_deliveries_event ON notification_deliveries(event);
