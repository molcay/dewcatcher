from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status

from app.api.deps import DropWorkersDep
from app.schemas.drop_worker import (
    DropWorkerListResponse,
    DropWorkerOut,
    DropWorkerPlatform,
    DropWorkerStatus,
)
from app.services.docker_client import DockerError
from app.services.drop_workers import DropWorkerNotFoundError

router = APIRouter(prefix="/drop-workers", tags=["drop-workers"])


def _not_found(worker_id: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Drop worker '{worker_id}' was not found",
    )


def _docker_failure(exc: DockerError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=f"Docker operation failed: {exc}",
    )


@router.get("", response_model=DropWorkerListResponse)
async def list_drop_workers(
    workers: DropWorkersDep,
    platform: Annotated[DropWorkerPlatform | None, Query()] = None,
    worker_status: Annotated[DropWorkerStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    items = await workers.list_workers(platform=platform, worker_status=worker_status)
    return {
        "items": items[offset : offset + limit],
        "total": len(items),
        "limit": limit,
        "offset": offset,
    }


@router.get("/{worker_id}", response_model=DropWorkerOut)
async def read_drop_worker(worker_id: str, workers: DropWorkersDep) -> dict[str, Any]:
    try:
        return await workers.get_worker(worker_id)
    except DropWorkerNotFoundError as exc:
        raise _not_found(worker_id) from exc


@router.post("/{worker_id}/start", response_model=DropWorkerOut)
async def start_drop_worker(worker_id: str, workers: DropWorkersDep) -> dict[str, Any]:
    try:
        return await workers.start_worker(worker_id)
    except DropWorkerNotFoundError as exc:
        raise _not_found(worker_id) from exc
    except DockerError as exc:
        raise _docker_failure(exc) from exc


@router.post("/{worker_id}/stop", response_model=DropWorkerOut)
async def stop_drop_worker(worker_id: str, workers: DropWorkersDep) -> dict[str, Any]:
    try:
        return await workers.stop_worker(worker_id)
    except DropWorkerNotFoundError as exc:
        raise _not_found(worker_id) from exc
    except DockerError as exc:
        raise _docker_failure(exc) from exc


@router.post("/{worker_id}/restart", response_model=DropWorkerOut)
async def restart_drop_worker(worker_id: str, workers: DropWorkersDep) -> dict[str, Any]:
    try:
        return await workers.restart_worker(worker_id)
    except DropWorkerNotFoundError as exc:
        raise _not_found(worker_id) from exc
    except DockerError as exc:
        raise _docker_failure(exc) from exc
