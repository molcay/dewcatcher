from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from app.db import Database, utc_after_iso

logger = logging.getLogger(__name__)


def _remove_logs(logs_dir: Path, keep: set[str]) -> int:
    removed = 0
    for path in logs_dir.glob("*.log"):
        if path.stem not in keep:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


async def delete_old_history(db: Database, logs_dir: Path, *, days: int) -> int:
    """Delete finished runs, their logs, logins, and deliveries. Claims are always kept."""
    if days <= 0:
        return 0
    cutoff = utc_after_iso(-days * 86400)
    async with db.connect() as conn:
        cursor = await conn.execute(
            """
            DELETE FROM runs
            WHERE status NOT IN ('queued', 'running') AND created_at < ?
            """,
            (cutoff,),
        )
        removed_runs = cursor.rowcount
        await conn.execute(
            """
            DELETE FROM auth_sessions
            WHERE status IN ('closed', 'expired', 'failed') AND created_at < ?
            """,
            (cutoff,),
        )
        await conn.execute("DELETE FROM notification_deliveries WHERE created_at < ?", (cutoff,))
        cursor = await conn.execute("SELECT id FROM runs")
        keep = {row["id"] for row in await cursor.fetchall()}
        await conn.commit()
    try:
        # A run's row exists before its log file, so a missing row means the run is gone.
        await asyncio.to_thread(_remove_logs, logs_dir, keep)
    except OSError:
        logger.exception("Could not delete old run logs")
    if removed_runs:
        logger.info("Deleted %d run(s) older than %d days", removed_runs, days)
    return removed_runs
