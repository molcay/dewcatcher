from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, status

from app.api.deps import AppSettingsDep, SchedulerDep
from app.schemas.schedule import ScheduleOut, ScheduleUpdate
from app.services.app_settings import SCHEDULE_FIELDS, AppSettingsService, InvalidSettingError
from app.services.scheduler import SchedulerService

router = APIRouter(prefix="/schedule", tags=["schedule"])

_SETTING_KEYS = {"cron": "claim_schedule", "timezone": "scheduler_timezone"}


def _describe(app_settings: AppSettingsService, scheduler: SchedulerService) -> dict[str, Any]:
    current = app_settings.effective
    return {
        "cron": current.claim_schedule,
        "timezone": current.scheduler_timezone,
        "next_run_at": scheduler.next_run_at,
    }


@router.get("", response_model=ScheduleOut)
async def read_schedule(app_settings: AppSettingsDep, scheduler: SchedulerDep) -> dict[str, Any]:
    return _describe(app_settings, scheduler)


@router.patch("", response_model=ScheduleOut)
async def update_schedule(
    payload: ScheduleUpdate,
    app_settings: AppSettingsDep,
    scheduler: SchedulerDep,
) -> dict[str, Any]:
    changes = {
        _SETTING_KEYS[name]: value
        for name, value in payload.model_dump(exclude_unset=True).items()
        if value is not None
    }
    try:
        await app_settings.update(changes, allowed=SCHEDULE_FIELDS)
    except InvalidSettingError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    scheduler.sync()
    return _describe(app_settings, scheduler)
