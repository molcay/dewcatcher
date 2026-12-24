from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aiosqlite

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def utc_iso(value: datetime) -> str:
    """Format a datetime as a sortable UTC timestamp with millisecond precision."""
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def utc_now_iso() -> str:
    """Return a sortable UTC timestamp with millisecond precision."""
    return utc_iso(datetime.now(UTC))


def utc_after_iso(seconds: float) -> str:
    """Return a sortable UTC timestamp offset from now."""
    return utc_iso(datetime.now(UTC) + timedelta(seconds=seconds))


def adopt_old_database(path: Path) -> None:
    """Rename the database of an installation from when the project was called LootCTL."""
    old = path.with_name("lootctl.db")
    if path.exists() or not old.is_file():
        return
    # The main file goes last, so an interrupted move is finished by the next start.
    for suffix in ("-wal", "-shm", ""):
        source = old.with_name(old.name + suffix)
        if source.exists():
            source.rename(path.with_name(path.name + suffix))


class Database:
    """Small aiosqlite wrapper with per-connection pragmas and SQL migrations."""

    def __init__(self, path: Path, migrations_dir: Path | None = None) -> None:
        self.path = path
        self.migrations_dir = migrations_dir or MIGRATIONS_DIR

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[aiosqlite.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(self.path)
        try:
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA foreign_keys = ON")
            await conn.execute("PRAGMA busy_timeout = 5000")
            await conn.execute("PRAGMA synchronous = NORMAL")
            yield conn
        finally:
            await conn.close()

    async def initialize(self) -> None:
        """Enable WAL mode and apply pending SQL migrations exactly once."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        async with self.connect() as conn:
            await conn.execute("PRAGMA journal_mode = WAL")
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    applied_at TEXT NOT NULL
                ) STRICT
                """
            )
            await conn.commit()
            cursor = await conn.execute("SELECT version FROM schema_migrations")
            applied = {row["version"] for row in await cursor.fetchall()}
            await cursor.close()

            # Rebuilding a table drops the old one, which must not cascade into other tables.
            await conn.execute("PRAGMA foreign_keys = OFF")
            for migration_path in sorted(self.migrations_dir.glob("*.sql")):
                version = migration_path.name
                if version in applied:
                    continue
                sql = migration_path.read_text(encoding="utf-8")
                escaped_version = version.replace("'", "''")
                script = (
                    "BEGIN IMMEDIATE;\n"
                    f"{sql}\n"
                    "INSERT INTO schema_migrations (version, applied_at) "
                    f"VALUES ('{escaped_version}', '{utc_now_iso()}');\n"
                    "COMMIT;\n"
                )
                try:
                    await conn.executescript(script)
                except Exception:
                    try:
                        await conn.rollback()
                    except Exception:
                        pass
                    raise
            cursor = await conn.execute("PRAGMA foreign_key_check")
            broken = await cursor.fetchone()
            await cursor.close()
            if broken is not None:
                raise RuntimeError(f"The database has a broken reference in table {broken[0]!r}")
