from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query

from app.api.deps import DbDep
from app.schemas.claimed_item import ClaimedItemListResponse

router = APIRouter(prefix="/claimed-items", tags=["claimed-items"])


@router.get("", response_model=ClaimedItemListResponse)
async def list_claimed_items(
    db: DbDep,
    store_id: Annotated[str | None, Query()] = None,
    run_id: Annotated[str | None, Query()] = None,
    notified: Annotated[bool | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if store_id is not None:
        clauses.append("store_id = ?")
        params.append(store_id)
    if run_id is not None:
        clauses.append("run_id = ?")
        params.append(run_id)
    if notified is not None:
        clauses.append("notified_at IS NOT NULL" if notified else "notified_at IS NULL")
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""

    async with db.connect() as conn:
        cursor = await conn.execute(
            f"SELECT COUNT(*) AS total FROM claimed_items{where}",
            params,
        )
        total_row = await cursor.fetchone()
        await cursor.close()
        total = int(total_row["total"]) if total_row is not None else 0

        cursor = await conn.execute(
            f"""
            SELECT id, store_id, run_id, title, claimed_at, notified_at, raw_line
            FROM claimed_items{where}
            ORDER BY claimed_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        )
        rows = await cursor.fetchall()
        await cursor.close()

    return {
        "items": [dict(row) for row in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
    }
