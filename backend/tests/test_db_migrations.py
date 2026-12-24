from __future__ import annotations

import shutil
from pathlib import Path

import aiosqlite
import pytest

from app.db import Database, adopt_old_database, utc_now_iso
from app.services.store_catalog import STORE_CATALOG


async def test_initialize_creates_schema_wal_and_seeds(tmp_path: Path) -> None:
    db = Database(tmp_path / "data" / "dewcatcher.db")
    await db.initialize()

    async with db.connect() as conn:
        cursor = await conn.execute("PRAGMA journal_mode")
        journal = (await cursor.fetchone())[0]
        await cursor.close()
        assert journal.lower() == "wal"

        cursor = await conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        )
        tables = {row["name"] for row in await cursor.fetchall()}
        await cursor.close()

        assert {
            "stores",
            "runs",
            "run_stores",
            "claimed_items",
            "auth_sessions",
            "drop_workers",
            "notification_deliveries",
            "operator_sessions",
            "app_settings",
            "schema_migrations",
        } <= tables

        cursor = await conn.execute("SELECT id, enabled, needs_auth FROM stores ORDER BY rowid")
        stores = [dict(row) for row in await cursor.fetchall()]
        await cursor.close()

        assert [store["id"] for store in stores] == [store.id for store in STORE_CATALOG]
        assert all(store["enabled"] == 0 for store in stores)
        assert all(store["needs_auth"] == 0 for store in stores)

        cursor = await conn.execute("SELECT version FROM schema_migrations ORDER BY version")
        versions = [row["version"] for row in await cursor.fetchall()]
        await cursor.close()
        assert versions == [
            "0001_initial.sql",
            "0002_seed_stores.sql",
            "0003_notifications.sql",
            "0004_operator_sessions.sql",
            "0005_app_settings.sql",
            "0006_combined_runs.sql",
        ]


async def test_initialize_is_idempotent(tmp_path: Path) -> None:
    db = Database(tmp_path / "dewcatcher.db")
    await db.initialize()
    await db.initialize()

    async with db.connect() as conn:
        cursor = await conn.execute("SELECT COUNT(*) AS count FROM stores")
        assert (await cursor.fetchone())["count"] == len(STORE_CATALOG)
        await cursor.close()
        cursor = await conn.execute("SELECT COUNT(*) AS count FROM schema_migrations")
        assert (await cursor.fetchone())["count"] == 6
        await cursor.close()


async def test_foreign_keys_and_claimed_item_deduplication(tmp_path: Path) -> None:
    db = Database(tmp_path / "dewcatcher.db")
    await db.initialize()
    now = utc_now_iso()

    async with db.connect() as conn:
        await conn.execute(
            """
            INSERT INTO runs (id, "trigger", status, created_at)
            VALUES ('run-1', 'manual', 'running', ?)
            """,
            (now,),
        )
        await conn.commit()
        with pytest.raises(aiosqlite.IntegrityError):
            await conn.execute(
                """
                INSERT INTO run_stores (run_id, store_id, position, status)
                VALUES ('run-1', 'missing-store', 0, 'queued')
                """
            )
        await conn.rollback()

        await conn.execute(
            """
            INSERT INTO claimed_items (store_id, run_id, title, claimed_at)
            VALUES ('steam', 'run-1', 'Game A', ?)
            """,
            (now,),
        )
        cursor = await conn.execute(
            """
            INSERT INTO claimed_items (store_id, run_id, title, claimed_at)
            VALUES ('steam', 'run-1', 'Game A', ?)
            ON CONFLICT (store_id, title) DO NOTHING
            """,
            (now,),
        )
        assert cursor.rowcount == 0
        await cursor.close()
        await conn.commit()

        cursor = await conn.execute("SELECT COUNT(*) AS count FROM claimed_items")
        assert (await cursor.fetchone())["count"] == 1
        await cursor.close()


@pytest.mark.parametrize(
    ("enabled", "expected"),
    [
        ({"steam": "30 7 * * 0-4", "gog": "30 7 * * 0-4", "epic": "0 9 * * *"}, "30 7 * * mon-fri"),
        ({"steam": "0 */6 * * *"}, "0 */6 * * *"),
        ({"steam": None}, ""),
        ({}, None),
    ],
)
async def test_combined_runs_migration_keeps_history(
    tmp_path: Path, enabled: dict[str, str | None], expected: str | None
) -> None:
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    source = Database(tmp_path / "unused.db").migrations_dir
    for path in sorted(source.glob("*.sql"))[:5]:
        shutil.copy(path, migrations)
    db = Database(tmp_path / "dewcatcher.db")
    db.migrations_dir = migrations
    await db.initialize()
    now = utc_now_iso()
    async with db.connect() as conn:
        for store_id, cron in enabled.items():
            await conn.execute(
                "UPDATE stores SET enabled = 1, schedule_cron = ? WHERE id = ?", (cron, store_id)
            )
        await conn.execute(
            """
            INSERT INTO runs (id, store_id, "trigger", status, created_at)
            VALUES ('run-1', 'gog', 'manual', 'needs_auth', ?)
            """,
            (now,),
        )
        await conn.execute(
            """
            INSERT INTO claimed_items (store_id, run_id, title, claimed_at)
            VALUES ('gog', 'run-1', 'Game A', ?)
            """,
            (now,),
        )
        await conn.commit()

    db.migrations_dir = source
    await db.initialize()

    async with db.connect() as conn:
        cursor = await conn.execute("SELECT run_id, store_id, status FROM run_stores")
        assert [tuple(row) for row in await cursor.fetchall()] == [("run-1", "gog", "needs_auth")]
        cursor = await conn.execute("SELECT run_id FROM claimed_items")
        assert (await cursor.fetchone())["run_id"] == "run-1"
        cursor = await conn.execute("SELECT value FROM app_settings WHERE key = 'claim_schedule'")
        row = await cursor.fetchone()
        assert (row["value"] if row else None) == expected
        # Deleting a run still clears the reference, so the rebuilt table is really linked.
        await conn.execute("DELETE FROM runs")
        cursor = await conn.execute("SELECT run_id FROM claimed_items")
        assert (await cursor.fetchone())["run_id"] is None


async def test_old_database_is_renamed_with_unwritten_changes(tmp_path: Path) -> None:
    source = Database(tmp_path / "source" / "lootctl.db")
    await source.initialize()
    path = tmp_path / "data" / "dewcatcher.db"
    path.parent.mkdir()
    async with source.connect() as conn:
        await conn.execute("UPDATE stores SET enabled = 1 WHERE id = 'gog'")
        await conn.commit()
        # Copied while open, as after a crash: the change is only in the -wal file.
        for file in source.path.parent.iterdir():
            shutil.copy(file, path.parent / file.name)
    assert (path.parent / "lootctl.db-wal").stat().st_size > 0

    adopt_old_database(path)

    assert not list(path.parent.glob("lootctl.db*"))
    async with Database(path).connect() as conn:
        cursor = await conn.execute("SELECT enabled FROM stores WHERE id = 'gog'")
        assert (await cursor.fetchone())["enabled"] == 1
        await cursor.close()


def test_old_database_never_replaces_the_current_one(tmp_path: Path) -> None:
    path = tmp_path / "dewcatcher.db"
    path.write_text("current")
    (tmp_path / "lootctl.db").write_text("old")

    adopt_old_database(path)

    assert path.read_text() == "current"
    assert (tmp_path / "lootctl.db").read_text() == "old"
