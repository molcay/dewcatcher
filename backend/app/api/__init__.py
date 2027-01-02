from __future__ import annotations

from fastapi import APIRouter

from app.api import (
    auth,
    auth_sessions,
    claimed_items,
    daily_claims,
    drop_workers,
    health,
    miner,
    notifications,
    runs,
    schedule,
    settings,
    stores,
    vnc,
)

api_router = APIRouter(prefix="/api")
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(stores.router)
api_router.include_router(runs.router)
api_router.include_router(schedule.router)
api_router.include_router(claimed_items.router)
api_router.include_router(auth_sessions.router)
api_router.include_router(drop_workers.router)
api_router.include_router(miner.router)
api_router.include_router(daily_claims.router)
api_router.include_router(notifications.router)
api_router.include_router(settings.router)

vnc_router = vnc.router

__all__ = ["api_router", "vnc_router"]
