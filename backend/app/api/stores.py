from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status

from app.api.deps import DbDep, RunnerDep
from app.schemas.run import RunOut
from app.schemas.store import StoreListResponse, StoreOut, StoreUpdate
from app.services.locks import StoreBusyError, StoreNotFoundError
from app.services.store_catalog import get_store, list_stores, update_store

router = APIRouter(prefix="/stores", tags=["stores"])


def _not_found(store_id: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Store '{store_id}' was not found",
    )


@router.get("", response_model=StoreListResponse)
async def read_stores(
    db: DbDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    stores = await list_stores(db)
    total = len(stores)
    return {
        "items": stores[offset : offset + limit],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/{store_id}", response_model=StoreOut)
async def read_store(store_id: str, db: DbDep) -> dict[str, Any]:
    store = await get_store(db, store_id)
    if store is None:
        raise _not_found(store_id)
    return store


@router.patch("/{store_id}", response_model=StoreOut)
async def patch_store(
    store_id: str,
    payload: StoreUpdate,
    db: DbDep,
) -> dict[str, Any]:
    changes = payload.model_dump(exclude_unset=True)
    try:
        store = await update_store(db, store_id, changes)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    if store is None:
        raise _not_found(store_id)
    return store


@router.post("/{store_id}/run", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
async def trigger_store_run(store_id: str, runner: RunnerDep) -> dict[str, Any]:
    try:
        return await runner.trigger([store_id], trigger="manual")
    except StoreNotFoundError as exc:
        raise _not_found(store_id) from exc
    except StoreBusyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
