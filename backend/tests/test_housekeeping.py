from __future__ import annotations

from pathlib import Path

from app.db import Database, utc_after_iso, utc_now_iso
from app.services.housekeeping import delete_old_history

DAY = 86400


async def test_deletes_old_history_but_keeps_claims_and_active_runs(tmp_path: Path) -> None:
    db = Database(tmp_path / "dewcatcher.db")
    await db.initialize()
    old, recent = utc_after_iso(-100 * DAY), utc_after_iso(-10 * DAY)
    runs = [("old", "succeeded", old), ("old-active", "running", old), ("new", "failed", recent)]
    async with db.connect() as conn:
        for run_id, status, created in runs:
            await conn.execute(
                """INSERT INTO runs (id, "trigger", status, created_at)
                   VALUES (?, 'manual', ?, ?)""",
                (run_id, status, created),
            )
            await conn.execute(
                """INSERT INTO run_stores (run_id, store_id, position, status)
                   VALUES (?, 'steam', 0, ?)""",
                (run_id, status),
            )
            (tmp_path / f"{run_id}.log").write_text("log")
        await conn.execute(
            """INSERT INTO claimed_items (store_id, run_id, title, claimed_at)
               VALUES ('steam', 'old', 'Game A', ?)""",
            (utc_now_iso(),),
        )
        await conn.commit()
    (tmp_path / "notes.txt").write_text("not a log")

    assert await delete_old_history(db, tmp_path, days=0) == 0
    assert await delete_old_history(db, tmp_path, days=90) == 1

    async with db.connect() as conn:
        cursor = await conn.execute("SELECT id FROM runs ORDER BY id")
        assert [row["id"] for row in await cursor.fetchall()] == ["new", "old-active"]
        cursor = await conn.execute("SELECT COUNT(*) FROM run_stores")
        assert (await cursor.fetchone())[0] == 2
        cursor = await conn.execute("SELECT title, run_id FROM claimed_items")
        assert tuple(await cursor.fetchone()) == ("Game A", None)
    assert sorted(path.name for path in tmp_path.glob("*.*") if "dewcatcher" not in path.name) == [
        "new.log",
        "notes.txt",
        "old-active.log",
    ]
