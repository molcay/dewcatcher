from __future__ import annotations

from fastapi import APIRouter, WebSocket

router = APIRouter(tags=["vnc"])


@router.websocket("/vnc/{session_id}/websockify")
async def websockify_proxy(websocket: WebSocket, session_id: str) -> None:
    proxy = websocket.app.state.vnc_proxy
    await proxy.serve(websocket, session_id)
