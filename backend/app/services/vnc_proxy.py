from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from starlette.websockets import WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed

from app.config import FGC_NOVNC_PORT, Settings
from app.db import Database, utc_now_iso
from app.services.docker_client import DockerBackend, DockerError

logger = logging.getLogger(__name__)

# Upstream websockify serves the noVNC WebSocket endpoint at this path.
UPSTREAM_WEBSOCKIFY_PATH = "/websockify"

UpstreamConnector = Callable[..., Awaitable[Any]]


class VncProxyError(RuntimeError):
    """Base error for VNC proxy connection/rejection handling."""

    close_code: int = 1011
    close_reason: str = "VNC proxy error"


class VncSessionNotFoundError(VncProxyError):
    close_code = 4404
    close_reason = "Auth session not found"


class VncSessionInactiveError(VncProxyError):
    close_code = 4409
    close_reason = "Auth session is not active"


class VncTargetUnavailableError(VncProxyError):
    close_code = 4502
    close_reason = "Login container unavailable"


class VncUpstreamError(VncProxyError):
    close_code = 4502
    close_reason = "Could not connect to login container"


@dataclass(frozen=True, slots=True)
class VncTarget:
    session_id: str
    container_id: str
    host: str
    port: int
    uri: str


async def _default_connect(
    uri: str,
    *,
    subprotocols: list[str] | None = None,
    open_timeout: float = 10.0,
) -> Any:
    """Open a websocket to the login container's websockify endpoint."""
    return await ws_connect(
        uri,
        subprotocols=subprotocols,
        open_timeout=open_timeout,
        max_size=None,
    )


async def _close_upstream(upstream: Any) -> None:
    close = getattr(upstream, "close", None)
    if close is None:
        return
    try:
        result = close()
        if inspect.isawaitable(result):
            await result
    except Exception:
        pass


async def _safe_ws_close(websocket: WebSocket, *, code: int, reason: str = "") -> None:
    try:
        await websocket.close(code=code, reason=reason)
    except Exception:
        pass


class VncProxyService:
    """Bridges browser noVNC WebSockets to a login container's websockify."""

    def __init__(
        self,
        *,
        settings: Settings,
        db: Database,
        docker: DockerBackend,
        connector: UpstreamConnector | None = None,
    ) -> None:
        self._settings = settings
        self._db = db
        self._docker = docker
        self._connector: UpstreamConnector = connector or _default_connect

    async def resolve_target(self, session_id: str) -> VncTarget:
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT id, container_id, status, expires_at
                FROM auth_sessions
                WHERE id = ?
                """,
                (session_id,),
            )
            row = await cursor.fetchone()
            await cursor.close()
        if row is None:
            raise VncSessionNotFoundError(f"Auth session '{session_id}' was not found")
        if row["status"] != "active" or row["expires_at"] <= utc_now_iso():
            raise VncSessionInactiveError(f"Auth session '{session_id}' is not active")
        container_id = row["container_id"]
        if not container_id:
            raise VncTargetUnavailableError(f"Auth session '{session_id}' has no login container")

        try:
            info = await asyncio.to_thread(self._docker.inspect_container, container_id)
        except DockerError as exc:
            raise VncTargetUnavailableError(
                f"Could not inspect login container for session '{session_id}': {exc}"
            ) from exc
        if info is None or not info.running:
            raise VncTargetUnavailableError(
                f"Login container for session '{session_id}' is not running"
            )
        host = info.network_ips.get(self._settings.dewcatcher_net_name)
        if not host:
            raise VncTargetUnavailableError(
                f"Login container for session '{session_id}' is not attached to "
                f"'{self._settings.dewcatcher_net_name}'"
            )
        uri_host = f"[{host}]" if ":" in host else host
        uri = f"ws://{uri_host}:{FGC_NOVNC_PORT}{UPSTREAM_WEBSOCKIFY_PATH}"
        return VncTarget(
            session_id=session_id,
            container_id=container_id,
            host=host,
            port=FGC_NOVNC_PORT,
            uri=uri,
        )

    async def open_upstream(
        self,
        session_id: str,
        *,
        subprotocols: list[str] | None = None,
    ) -> tuple[Any, VncTarget]:
        target = await self.resolve_target(session_id)
        try:
            upstream = await self._connector(
                target.uri,
                subprotocols=subprotocols,
                open_timeout=self._settings.vnc_connect_timeout_seconds,
            )
        except Exception as exc:
            raise VncUpstreamError(
                f"Could not connect to websockify for session '{session_id}': {exc}"
            ) from exc
        return upstream, target

    async def _bridge(self, websocket: WebSocket, upstream: Any) -> None:
        async def client_to_upstream() -> None:
            try:
                while True:
                    message = await websocket.receive()
                    kind = message.get("type")
                    if kind == "websocket.disconnect":
                        return
                    if kind != "websocket.receive":
                        continue
                    data = message.get("bytes")
                    if data is not None:
                        await upstream.send(data)
                        continue
                    text = message.get("text")
                    if text is not None:
                        await upstream.send(text)
            except (WebSocketDisconnect, ConnectionClosed, RuntimeError):
                return

        async def upstream_to_client() -> None:
            try:
                while True:
                    message = await upstream.recv()
                    if isinstance(message, bytes):
                        await websocket.send_bytes(message)
                    elif isinstance(message, str):
                        await websocket.send_text(message)
            except (ConnectionClosed, WebSocketDisconnect, RuntimeError):
                return

        tasks = [
            asyncio.create_task(client_to_upstream(), name="vnc-client-upstream"),
            asyncio.create_task(upstream_to_client(), name="vnc-upstream-client"),
        ]
        try:
            done, pending = await asyncio.wait(
                tasks,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                if task.cancelled():
                    continue
                exc = task.exception()
                if exc is not None:
                    logger.debug("VNC forwarding task ended with error: %s", exc)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def serve(self, websocket: WebSocket, session_id: str) -> None:
        requested = list(websocket.scope.get("subprotocols") or [])
        subprotocol = "binary" if "binary" in requested else None
        await websocket.accept(subprotocol=subprotocol)
        upstream_subprotocols = [subprotocol] if subprotocol is not None else None
        try:
            upstream, target = await self.open_upstream(
                session_id,
                subprotocols=upstream_subprotocols,
            )
        except VncProxyError as exc:
            logger.info("Rejected VNC websocket for session %s: %s", session_id, exc)
            await _safe_ws_close(
                websocket,
                code=exc.close_code,
                reason=exc.close_reason,
            )
            return
        except Exception:
            logger.exception("Unexpected VNC proxy failure for session %s", session_id)
            await _safe_ws_close(websocket, code=1011, reason="VNC proxy error")
            return

        logger.debug(
            "VNC websocket for session %s connected to %s:%s",
            session_id,
            target.host,
            target.port,
        )
        try:
            await self._bridge(websocket, upstream)
        finally:
            await _close_upstream(upstream)
            await _safe_ws_close(websocket, code=1000)
