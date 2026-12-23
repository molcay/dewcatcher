"""Reads claims from the database FGC keeps in its data folder."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

from app.db import utc_iso

FGC_DATABASE_PATH = "/fgc/data/fgc.db"


class FgcHistoryError(RuntimeError):
    """The FGC database is damaged or has an unexpected layout."""


@dataclass(frozen=True, slots=True)
class FgcClaim:
    store_id: str
    title: str
    claimed_at: str
    updated_at: str


def _to_utc_iso(value: str) -> str:
    # FGC stores UTC without an offset, for example "2026-12-24 09:00:05".
    return utc_iso(datetime.fromisoformat(value).replace(tzinfo=UTC))


def read_claims(database: bytes) -> list[FgcClaim]:
    """Return everything FGC recorded as claimed. Redemption codes are not read."""
    if not database:
        raise FgcHistoryError("FGC's claim history is empty")
    connection = sqlite3.connect(":memory:")
    try:
        connection.deserialize(database)
        rows = connection.execute(
            """
            SELECT store, title, created_at, updated_at
            FROM claimed_games
            WHERE (status LIKE 'claimed%' OR status = 'redeemed')
              AND TRIM(title) != ''
            ORDER BY id
            """
        ).fetchall()
        return [
            FgcClaim(
                store_id=store,
                title=title.strip(),
                claimed_at=_to_utc_iso(created_at),
                updated_at=_to_utc_iso(updated_at),
            )
            for store, title, created_at, updated_at in rows
        ]
    except (sqlite3.Error, ValueError, TypeError, AttributeError) as exc:
        raise FgcHistoryError(f"Can't read FGC's claim history: {exc}") from exc
    finally:
        connection.close()
