from __future__ import annotations

from fastapi import APIRouter, WebSocket

from app.schemas.daily_claims import RemoteId

router = APIRouter(tags=["vnc"])


@router.websocket("/vnc/{session_id}/websockify")
async def websockify_proxy(websocket: WebSocket, session_id: str) -> None:
    proxy = websocket.app.state.vnc_proxy
    await proxy.serve(websocket, session_id)


@router.websocket("/vnc/daily/{sign_in_id}/screen")
async def daily_sign_in_proxy(websocket: WebSocket, sign_in_id: RemoteId) -> None:
    state = websocket.app.state
    await state.vnc_proxy.serve_daily(websocket, sign_in_id, state.daily_claimer)
