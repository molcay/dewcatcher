from __future__ import annotations

import sqlite3

import pytest

from app.services.fgc_history import FgcHistoryError, read_claims


def fgc_database(*rows: tuple[str, str, str, str, str]) -> bytes:
    """Build FGC's database from (store, title, status, created_at, updated_at) rows."""
    connection = sqlite3.connect(":memory:")
    connection.execute(
        """
        CREATE TABLE claimed_games (
            id INTEGER PRIMARY KEY, store VARCHAR, user VARCHAR, game_id VARCHAR,
            title VARCHAR, url VARCHAR, status VARCHAR, code VARCHAR, extra VARCHAR,
            created_at DATETIME, updated_at DATETIME
        )
        """
    )
    connection.executemany(
        """
        INSERT INTO claimed_games (store, title, status, code, created_at, updated_at)
        VALUES (?, ?, ?, 'SECRET-CODE', ?, ?)
        """,
        rows,
    )
    connection.commit()
    data = connection.serialize()
    connection.close()
    return data


def test_reads_only_claims_and_never_codes() -> None:
    day = "2026-12-24 09:00:05"
    claims = read_claims(
        fgc_database(
            ("epic", " Game A ", "claimed", day, "2026-12-24 09:01:00.123456"),
            ("prime", "Game B", "claimed and redeemed", day, day),
            ("gog", "Game C", "redeemed", day, day),
            ("epic", "Owned", "existed", day, day),
            ("gog", "Old key", "already redeemed", day, day),
            ("steam", "Broken", "failed: timeout", day, day),
            ("steam", "Skipped", "skipped: dlc", day, day),
            ("steam", " ", "claimed", day, day),
        )
    )
    assert [(claim.store_id, claim.title) for claim in claims] == [
        ("epic", "Game A"),
        ("prime", "Game B"),
        ("gog", "Game C"),
    ]
    assert claims[0].claimed_at == "2026-12-24T09:00:05.000Z"
    assert claims[0].updated_at == "2026-12-24T09:01:00.123Z"
    assert "SECRET" not in repr(claims)


@pytest.mark.parametrize("data", [b"", b"not a database", sqlite3.connect(":memory:").serialize()])
def test_unusable_database_raises_a_clear_error(data: bytes) -> None:
    with pytest.raises(FgcHistoryError):
        read_claims(data)
