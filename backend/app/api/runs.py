from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException, Query, status
from fastapi.responses import StreamingResponse

from app.api.deps import DbDep, LogBusDep, RunnerDep, SettingsDep
from app.schemas.run import RunCreate, RunListResponse, RunOut, RunStatus
from app.services.fgc_runner import RunNotActiveError
from app.services.locks import StoreBusyError, StoreNotFoundError
from app.services.log_bus import LogBus, format_sse_end, format_sse_log
from app.services.runs import fetch_run, fetch_runs
from app.services.store_catalog import list_stores

router = APIRouter(prefix="/runs", tags=["runs"])


async def _get_run_or_404(db: DbDep, run_id: str) -> dict[str, Any]:
    run = await fetch_run(db, run_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Run '{run_id}' was not found",
        )
    return run


@router.get("", response_model=RunListResponse)
async def list_runs(
    db: DbDep,
    store_id: Annotated[str | None, Query()] = None,
    run_status: Annotated[RunStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    items, total = await fetch_runs(
        db, store_id=store_id, run_status=run_status, limit=limit, offset=offset
    )
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.post("", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
async def create_run(payload: RunCreate, db: DbDep, runner: RunnerDep) -> dict[str, Any]:
    store_ids = payload.store_ids
    if store_ids is None:
        store_ids = [store["id"] for store in await list_stores(db) if store["enabled"]]
        if not store_ids:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Turn on at least one store first",
            )
    try:
        return await runner.trigger(store_ids)
    except StoreNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except StoreBusyError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get("/{run_id}", response_model=RunOut)
async def read_run(run_id: str, db: DbDep) -> dict[str, Any]:
    return await _get_run_or_404(db, run_id)


@router.post("/{run_id}/cancel", response_model=RunOut)
async def cancel_run(run_id: str, db: DbDep, runner: RunnerDep) -> dict[str, Any]:
    """Cancel a run. A running one takes a few seconds to stop."""
    await _get_run_or_404(db, run_id)
    try:
        return await runner.cancel(run_id)
    except RunNotActiveError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


async def _log_event_generator(
    *,
    run_id: str,
    log_bus: LogBus,
    log_path: Path,
    after_seq: int,
    keepalive_seconds: float,
) -> AsyncIterator[str]:
    subscription = log_bus.subscribe(run_id, after_seq)
    if subscription is not None:
        for seq, line in subscription.history:
            yield format_sse_log(seq, line)
        try:
            while True:
                try:
                    item = await asyncio.wait_for(
                        subscription.queue.get(),
                        timeout=keepalive_seconds,
                    )
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    break
                seq, line = item
                yield format_sse_log(seq, line)
        finally:
            log_bus.unsubscribe(run_id, subscription.queue)
    else:
        try:
            text = await asyncio.to_thread(log_path.read_text, encoding="utf-8")
        except OSError:
            text = ""
        for seq, line in enumerate(text.splitlines(), start=1):
            if seq > after_seq:
                yield format_sse_log(seq, line)
    yield format_sse_end()


@router.get("/{run_id}/logs")
async def stream_run_logs(
    run_id: str,
    db: DbDep,
    log_bus: LogBusDep,
    settings: SettingsDep,
    after: Annotated[int | None, Query(ge=0)] = None,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    await _get_run_or_404(db, run_id)

    after_seq = after if after is not None else 0
    if after is None and last_event_id is not None:
        try:
            header_seq = int(last_event_id)
        except ValueError:
            header_seq = 0
        if header_seq > 0:
            after_seq = header_seq

    log_path = settings.runs_log_dir / f"{run_id}.log"
    generator = _log_event_generator(
        run_id=run_id,
        log_bus=log_bus,
        log_path=log_path,
        after_seq=after_seq,
        keepalive_seconds=settings.sse_keepalive_seconds,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
