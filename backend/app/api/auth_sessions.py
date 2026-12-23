from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status

from app.api.deps import AuthSessionsDep
from app.schemas.auth_session import (
    AuthSessionCloseOut,
    AuthSessionListResponse,
    AuthSessionOut,
    AuthSessionStatus,
    LoginRequest,
)
from app.services.auth_sessions import (
    AuthSessionCloseError,
    AuthSessionNotFoundError,
    AuthSessionStartupError,
)
from app.services.docker_client import DockerError
from app.services.locks import StoreBusyError, StoreNotFoundError

router = APIRouter(tags=["auth"])


def _not_found(session_id: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Auth session '{session_id}' was not found",
    )


@router.post(
    "/stores/{store_id}/login",
    response_model=AuthSessionOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_store_login(
    store_id: str,
    sessions: AuthSessionsDep,
    payload: LoginRequest | None = None,
) -> dict[str, Any]:
    screen = (payload.width, payload.height) if payload else None
    try:
        return await sessions.create_session(store_id, screen=screen)
    except StoreNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Store '{store_id}' was not found",
        ) from exc
    except StoreBusyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except AuthSessionStartupError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except DockerError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Docker operation failed: {exc}",
        ) from exc


@router.get("/auth-sessions", response_model=AuthSessionListResponse)
async def list_auth_sessions(
    sessions: AuthSessionsDep,
    store_id: Annotated[str | None, Query()] = None,
    session_status: Annotated[AuthSessionStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    return await sessions.list_sessions(
        store_id=store_id,
        session_status=session_status,
        limit=limit,
        offset=offset,
    )


@router.get("/auth-sessions/{session_id}", response_model=AuthSessionOut)
async def read_auth_session(session_id: str, sessions: AuthSessionsDep) -> dict[str, Any]:
    try:
        return await sessions.get_session(session_id)
    except AuthSessionNotFoundError as exc:
        raise _not_found(session_id) from exc


@router.delete("/auth-sessions/{session_id}", response_model=AuthSessionCloseOut)
async def close_auth_session(session_id: str, sessions: AuthSessionsDep) -> dict[str, Any]:
    try:
        return await sessions.close_session(session_id)
    except AuthSessionNotFoundError as exc:
        raise _not_found(session_id) from exc
    except AuthSessionCloseError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
