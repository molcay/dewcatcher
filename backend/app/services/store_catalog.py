from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.db import Database, utc_now_iso


@dataclass(frozen=True, slots=True)
class StoreDefinition:
    id: str
    display_name: str
    fgc_profile: str
    login_url: str


STORE_CATALOG: tuple[StoreDefinition, ...] = (
    StoreDefinition(
        id="steam",
        display_name="Steam",
        fgc_profile="steam",
        login_url="https://store.steampowered.com/login/",
    ),
    StoreDefinition(
        id="epic",
        display_name="Epic Games",
        fgc_profile="epic",
        login_url=(
            "https://www.epicgames.com/id/login?lang=en-US&noHostRedirect=true"
            "&redirectUrl=https://store.epicgames.com/en-US/free-games"
        ),
    ),
    StoreDefinition(
        id="fab",
        display_name="Fab",
        fgc_profile="epic",
        login_url="https://www.fab.com/login",
    ),
    StoreDefinition(
        id="prime",
        display_name="Prime Gaming",
        fgc_profile="prime",
        login_url="https://gaming.amazon.com/home",
    ),
    StoreDefinition(
        id="gog",
        display_name="GOG",
        fgc_profile="gog",
        login_url="https://login.gog.com/login",
    ),
    StoreDefinition(
        id="microsoft",
        display_name="Microsoft",
        fgc_profile="microsoft",
        login_url="https://account.microsoft.com/",
    ),
    StoreDefinition(
        id="ubisoft",
        display_name="Ubisoft",
        fgc_profile="ubisoft",
        login_url="https://connect.ubisoft.com/login",
    ),
    StoreDefinition(
        id="unity",
        display_name="Unity",
        fgc_profile="unity",
        login_url="https://login.unity.com/",
    ),
    StoreDefinition(
        id="aliexpress",
        display_name="AliExpress",
        fgc_profile="aliexpress",
        login_url="https://www.aliexpress.com/p/ug-login-page/login.html?fromMsite=true",
    ),
    StoreDefinition(
        id="itchio",
        display_name="itch.io",
        fgc_profile="base",
        login_url="https://itch.io/login",
    ),
    StoreDefinition(
        id="fanatical",
        display_name="Fanatical",
        fgc_profile="base",
        login_url="https://www.fanatical.com/en/login",
    ),
    StoreDefinition(
        id="indiegala",
        display_name="IndieGala",
        fgc_profile="base",
        login_url="https://www.indiegala.com/login",
    ),
    StoreDefinition(
        id="alienware",
        display_name="Alienware Arena",
        fgc_profile="base",
        login_url="https://www.alienwarearena.com/login",
    ),
    StoreDefinition(
        id="legacygames",
        display_name="Legacy Games",
        fgc_profile="legacygames",
        login_url="https://legacygames.com/my-account/free-games/",
    ),
)

STORE_BY_ID: dict[str, StoreDefinition] = {store.id: store for store in STORE_CATALOG}


async def list_stores(db: Database) -> list[dict[str, Any]]:
    async with db.connect() as conn:
        cursor = await conn.execute(
            """
            SELECT id, display_name, enabled, needs_auth,
                   last_run_at, created_at, updated_at
            FROM stores
            ORDER BY rowid
            """
        )
        rows = await cursor.fetchall()
        await cursor.close()
    return [dict(row) for row in rows]


async def get_store(db: Database, store_id: str) -> dict[str, Any] | None:
    async with db.connect() as conn:
        cursor = await conn.execute(
            """
            SELECT id, display_name, enabled, needs_auth,
                   last_run_at, created_at, updated_at
            FROM stores
            WHERE id = ?
            """,
            (store_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
    return dict(row) if row is not None else None


async def update_store(
    db: Database,
    store_id: str,
    changes: dict[str, Any],
) -> dict[str, Any] | None:
    """Update mutable store settings. Returns None when the store does not exist."""
    allowed = {"enabled"}
    unknown = set(changes) - allowed
    if unknown:
        raise ValueError(f"Unsupported store fields: {', '.join(sorted(unknown))}")

    if not changes:
        return await get_store(db, store_id)

    assignments: list[str] = []
    params: list[Any] = []
    if "enabled" in changes:
        assignments.append("enabled = ?")
        params.append(int(bool(changes["enabled"])))

    assignments.append("updated_at = ?")
    params.append(utc_now_iso())
    params.append(store_id)

    async with db.connect() as conn:
        cursor = await conn.execute(
            f"UPDATE stores SET {', '.join(assignments)} WHERE id = ?",
            params,
        )
        await conn.commit()
        changed = cursor.rowcount
        await cursor.close()

    if changed == 0:
        return None
    return await get_store(db, store_id)
