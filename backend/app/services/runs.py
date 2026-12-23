from __future__ import annotations

from typing import Any

from app.db import Database

_RUN_COLUMNS = """
    id, "trigger", status, container_id, exit_code, error,
    started_at, finished_at, created_at
"""


async def _attach_stores(conn: Any, runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {run["id"]: run for run in runs}
    for run in runs:
        run["stores"] = []
    cursor = await conn.execute(
        f"""
        SELECT run_id, store_id, status FROM run_stores
        WHERE run_id IN ({", ".join("?" * len(by_id))})
        ORDER BY run_id, position
        """,
        list(by_id),
    )
    for row in await cursor.fetchall():
        by_id[row["run_id"]]["stores"].append(
            {"store_id": row["store_id"], "status": row["status"]}
        )
    await cursor.close()
    return runs


async def fetch_run(db: Database, run_id: str) -> dict[str, Any] | None:
    async with db.connect() as conn:
        cursor = await conn.execute(f"SELECT {_RUN_COLUMNS} FROM runs WHERE id = ?", (run_id,))
        row = await cursor.fetchone()
        await cursor.close()
        return (await _attach_stores(conn, [dict(row)]))[0] if row is not None else None


async def fetch_runs(
    db: Database,
    *,
    store_id: str | None,
    run_status: str | None,
    limit: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    clauses: list[str] = []
    params: list[Any] = []
    if store_id is not None:
        clauses.append("id IN (SELECT run_id FROM run_stores WHERE store_id = ?)")
        params.append(store_id)
    if run_status is not None:
        clauses.append("status = ?")
        params.append(run_status)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    async with db.connect() as conn:
        cursor = await conn.execute(f"SELECT COUNT(*) FROM runs{where}", params)
        total_row = await cursor.fetchone()
        await cursor.close()
        cursor = await conn.execute(
            f"""
            SELECT {_RUN_COLUMNS} FROM runs{where}
            ORDER BY created_at DESC, rowid DESC
            LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        )
        runs = [dict(row) for row in await cursor.fetchall()]
        await cursor.close()
        return await _attach_stores(conn, runs), int(total_row[0])
