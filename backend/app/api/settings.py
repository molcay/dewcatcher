from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, HTTPException, status

from app.api.deps import AppSettingsDep, AuthDep, DropWorkersDep
from app.schemas.settings import (
    NotificationSettingsOut,
    NotificationSettingsUpdate,
    SectionedSettingsOut,
)
from app.services.app_settings import (
    FGC_FIELDS,
    NOTIFICATION_FIELDS,
    AppSettingsService,
    InvalidSettingError,
    SettingField,
    SettingsKeyError,
    SettingsSourceError,
    WorkerDefaults,
    worker_fields,
)
from app.services.auth import AuthService
from app.services.drop_workers import DropWorkerService

router = APIRouter(prefix="/settings", tags=["settings"])


async def _save(
    app_settings: AppSettingsService,
    auth: AuthService,
    changes: Mapping[str, bool | str | None],
    allowed: Mapping[str, SettingField],
) -> None:
    # Without sign-in anyone could redirect a saved token to their own server.
    if not auth.enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Turn on sign-in (remove AUTH_ENABLED=false) before changing settings here",
        )
    try:
        await app_settings.update(changes, allowed=allowed)
    except InvalidSettingError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except SettingsKeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc


def _describe_fgc(app_settings: AppSettingsService, *, editable: bool) -> dict[str, Any]:
    try:
        return app_settings.describe_fgc(editable=editable)
    except SettingsSourceError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc


@router.get("/notifications", response_model=NotificationSettingsOut)
async def read_notification_settings(
    app_settings: AppSettingsDep,
    auth: AuthDep,
) -> dict[str, Any]:
    return app_settings.describe_notifications(editable=auth.enabled)


@router.patch("/notifications", response_model=NotificationSettingsOut)
async def update_notification_settings(
    payload: NotificationSettingsUpdate,
    app_settings: AppSettingsDep,
    auth: AuthDep,
) -> dict[str, Any]:
    await _save(app_settings, auth, payload.model_dump(exclude_unset=True), NOTIFICATION_FIELDS)
    return app_settings.describe_notifications(editable=True)


@router.get("/fgc", response_model=SectionedSettingsOut)
async def read_fgc_settings(app_settings: AppSettingsDep, auth: AuthDep) -> dict[str, Any]:
    return _describe_fgc(app_settings, editable=auth.enabled)


@router.patch("/fgc", response_model=SectionedSettingsOut)
async def update_fgc_settings(
    payload: dict[str, bool | str | None],
    app_settings: AppSettingsDep,
    auth: AuthDep,
) -> dict[str, Any]:
    """Save FGC variables. Omitted keys stay unchanged; ``null`` restores the default."""
    await _save(app_settings, auth, payload, FGC_FIELDS)
    return _describe_fgc(app_settings, editable=True)


def _worker_defaults(workers: DropWorkerService) -> list[WorkerDefaults]:
    return [
        WorkerDefaults(
            id=worker.id,
            name=worker.name,
            values={
                "TZ": worker.environment.get("TZ", ""),
                "stop_timeout": str(worker.stop_timeout),
            },
        )
        for worker in workers.definitions.values()
    ]


@router.get("/drop-workers", response_model=SectionedSettingsOut)
async def read_drop_worker_settings(
    app_settings: AppSettingsDep,
    auth: AuthDep,
    workers: DropWorkersDep,
) -> dict[str, Any]:
    return app_settings.describe_workers(_worker_defaults(workers), editable=auth.enabled)


@router.patch("/drop-workers", response_model=SectionedSettingsOut)
async def update_drop_worker_settings(
    payload: dict[str, bool | str | None],
    app_settings: AppSettingsDep,
    auth: AuthDep,
    workers: DropWorkersDep,
) -> dict[str, Any]:
    """Save worker options. They apply the next time each worker is started or restarted."""
    defaults = _worker_defaults(workers)
    await _save(app_settings, auth, payload, worker_fields(defaults))
    return app_settings.describe_workers(defaults, editable=True)
