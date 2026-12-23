from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.api.deps import DbDep, SchedulerDep, SettingsDep

router = APIRouter(tags=["health"])


@router.get("/health")
async def health(
    db: DbDep,
    scheduler: SchedulerDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    database_status = "ok"
    try:
        async with db.connect() as conn:
            await conn.execute("SELECT 1")
    except Exception:
        database_status = "unavailable"

    return {
        "status": "ok" if database_status == "ok" else "degraded",
        "version": settings.version,
        "database": database_status,
        "scheduler_running": scheduler.running,
    }
