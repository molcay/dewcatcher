from __future__ import annotations

import asyncio
import logging
import secrets
import uuid
from collections.abc import Callable
from typing import Any

from app.config import FGC_NOVNC_PORT, Settings, build_login_env, load_fgc_env
from app.db import Database, utc_after_iso, utc_now_iso
from app.services.docker_client import DockerBackend, DockerError
from app.services.fgc_runner import FgcRunner
from app.services.host_paths import host_fgc_folder
from app.services.locks import ProfileLocks, StoreNotFoundError
from app.services.store_catalog import STORE_BY_ID, get_store

logger = logging.getLogger(__name__)

# The upstream FGC entrypoint brings up TurboVNC + noVNC/websockify on this port.
LOGIN_NOVNC_PORT = FGC_NOVNC_PORT
_LOGIN_READY_POLL_SECONDS = 0.25

# Command executed instead of `python3 main.py` under the default upstream entrypoint.
# Chrome is launched directly against the store's persistent FGC browser profile and
# closed with SIGHUP, which saves its cookies first. On SIGTERM it drops the last 30 seconds
# of them, which loses a login that was finished right before the window was closed.
_LOGIN_SCRIPT = r"""
set -euo pipefail
PROFILE="$1"
URL="$2"
mkdir -p "$PROFILE"
rm -f "$PROFILE/SingletonLock" "$PROFILE/SingletonSocket" "$PROFILE/SingletonCookie" \
  2>/dev/null || true
CHROME="$(command -v google-chrome-stable \
  || command -v google-chrome \
  || command -v chromium || true)"
if [ -z "$CHROME" ]; then
  echo "Dewcatcher login: no Chrome/Chromium binary found" >&2
  exit 1
fi
"$CHROME" \
  --no-sandbox \
  --user-data-dir="$PROFILE" \
  --no-first-run \
  --no-default-browser-check \
  --hide-crash-restore-bubble \
  --password-store=basic \
  --use-mock-keychain \
  --disable-dev-shm-usage \
  --window-size="${WIDTH:-1280},${HEIGHT:-720}" \
  --lang=en-US \
  --accept-lang=en-US,en \
  "$URL" &
CHROME_PID=$!
flush_and_exit() {
  kill -HUP "$CHROME_PID" 2>/dev/null || true
  for _ in $(seq 1 18); do
    kill -0 "$CHROME_PID" 2>/dev/null || break
    sleep 0.5
  done
  kill -KILL "$CHROME_PID" 2>/dev/null || true
  wait "$CHROME_PID" 2>/dev/null || true
  exit 0
}
trap flush_and_exit TERM INT
wait "$CHROME_PID"
"""

_SESSION_COLUMNS = "id, store_id, container_id, status, created_at, expires_at, closed_at"
_ACTIVE_STATUSES = ("starting", "active")


class AuthSessionError(RuntimeError):
    """Base error for interactive login session operations."""


class AuthSessionNotFoundError(LookupError):
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        super().__init__(f"Auth session '{session_id}' was not found")


class AuthSessionStartupError(AuthSessionError):
    """The login container could not be created or did not become ready."""


class AuthSessionCloseError(AuthSessionError):
    """The login container could not be stopped/removed cleanly."""


def login_container_name(settings: Settings, session_id: str) -> str:
    return f"{settings.fgc_container_prefix}-login-{session_id}"


class AuthSessionService:
    """Manages interactive noVNC login containers and their 30-minute reaper."""

    def __init__(
        self,
        *,
        settings: Settings,
        db: Database,
        docker: DockerBackend,
        locks: ProfileLocks,
        runner: FgcRunner,
        fgc_env: Callable[[], dict[str, str]] | None = None,
    ) -> None:
        self._settings = settings
        self._db = db
        self._docker = docker
        self._fgc_env = fgc_env or (lambda: load_fgc_env(settings.fgc_env_file))
        self._locks = locks
        self._runner = runner
        self._passwords: dict[str, str] = {}
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._reaper_task: asyncio.Task[None] | None = None

    @property
    def reaper_running(self) -> bool:
        return self._reaper_task is not None and not self._reaper_task.done()

    def _session_lock(self, session_id: str) -> asyncio.Lock:
        lock = self._session_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[session_id] = lock
        return lock

    async def start_reaper(self) -> None:
        if self.reaper_running:
            return
        self._reaper_task = asyncio.create_task(
            self._reaper_loop(),
            name="auth-session-reaper",
        )

    async def stop_reaper(self) -> None:
        task = self._reaper_task
        if task is None:
            return
        self._reaper_task = None
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _reaper_loop(self) -> None:
        interval = self._settings.auth_session_reap_interval_seconds
        while True:
            await asyncio.sleep(interval)
            try:
                await self.reap_expired()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Auth session reaper iteration failed")

    async def _fetch_session_row(self, session_id: str) -> dict[str, Any] | None:
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                f"SELECT {_SESSION_COLUMNS} FROM auth_sessions WHERE id = ?",
                (session_id,),
            )
            row = await cursor.fetchone()
            await cursor.close()
        return dict(row) if row is not None else None

    async def _set_container_id(self, session_id: str, container_id: str) -> None:
        async with self._db.connect() as conn:
            await conn.execute(
                "UPDATE auth_sessions SET container_id = ? WHERE id = ?",
                (container_id, session_id),
            )
            await conn.commit()

    async def _set_status(
        self,
        session_id: str,
        status: str,
        *,
        closed_at: str | None = None,
    ) -> None:
        async with self._db.connect() as conn:
            if closed_at is None:
                await conn.execute(
                    "UPDATE auth_sessions SET status = ? WHERE id = ?",
                    (status, session_id),
                )
            else:
                await conn.execute(
                    "UPDATE auth_sessions SET status = ?, closed_at = ? WHERE id = ?",
                    (status, closed_at, session_id),
                )
            await conn.commit()

    async def _mark_failed(self, session_id: str) -> None:
        async with self._db.connect() as conn:
            await conn.execute(
                """
                UPDATE auth_sessions
                SET status = 'failed', closed_at = COALESCE(closed_at, ?)
                WHERE id = ? AND status IN ('starting', 'active', 'closing')
                """,
                (utc_now_iso(), session_id),
            )
            await conn.commit()

    def _session_out(self, row: dict[str, Any]) -> dict[str, Any]:
        status = row["status"]
        password = self._passwords.get(row["id"]) if status in _ACTIVE_STATUSES else None
        return {
            "id": row["id"],
            "store_id": row["store_id"],
            "container_id": row["container_id"],
            "status": status,
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
            "closed_at": row["closed_at"],
            "websockify_path": f"/vnc/{row['id']}/websockify",
            "vnc_password": password,
        }

    async def _wait_until_ready(self, container_id: str) -> None:
        """Wait until the login container's noVNC websockify port accepts connections."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._settings.fgc_login_ready_timeout_seconds
        while True:
            info = await asyncio.to_thread(self._docker.inspect_container, container_id)
            if info is None:
                raise AuthSessionStartupError(
                    "Login container disappeared before noVNC became ready"
                )
            if not info.running and info.status in {"exited", "dead"}:
                detail = f" (exit code {info.exit_code})" if info.exit_code is not None else ""
                raise AuthSessionStartupError(
                    f"Login container exited before noVNC became ready{detail}"
                )
            ip_address = info.network_ips.get(self._settings.dewcatcher_net_name)
            if info.running and ip_address:
                ready = await asyncio.to_thread(
                    self._docker.probe_tcp,
                    ip_address,
                    LOGIN_NOVNC_PORT,
                    0.5,
                )
                if ready:
                    return
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise AuthSessionStartupError(
                    "Login container did not become ready within "
                    f"{self._settings.fgc_login_ready_timeout_seconds:g}s"
                )
            await asyncio.sleep(min(_LOGIN_READY_POLL_SECONDS, max(0.01, remaining)))

    async def create_session(
        self,
        store_id: str,
        *,
        screen: tuple[int, int] | None = None,
    ) -> dict[str, Any]:
        """Start an interactive login container for a store and hold its lock."""
        store_def = STORE_BY_ID.get(store_id)
        store = await get_store(self._db, store_id)
        if store is None or store_def is None:
            raise StoreNotFoundError(store_id)

        self._locks.try_acquire(store_id)
        session_id = str(uuid.uuid4())
        created_at = utc_now_iso()
        expires_at = utc_after_iso(self._settings.auth_session_ttl_seconds)
        password = secrets.token_urlsafe(12)
        container_id: str | None = None

        try:
            async with self._session_lock(session_id):
                async with self._db.connect() as conn:
                    await conn.execute(
                        """
                        INSERT INTO auth_sessions
                            (id, store_id, container_id, status, created_at, expires_at,
                             closed_at)
                        VALUES (?, ?, NULL, 'starting', ?, ?, NULL)
                        """,
                        (session_id, store_id, created_at, expires_at),
                    )
                    await conn.commit()
                self._passwords[session_id] = password

                try:
                    host_data_path = await asyncio.to_thread(
                        host_fgc_folder, self._settings, self._docker
                    )
                except (ValueError, DockerError, OSError) as exc:
                    raise AuthSessionStartupError(str(exc)) from exc

                base_env = self._fgc_env()
                env = build_login_env(base_env, vnc_password=password, screen=screen)
                profile_dir = f"/fgc/data/browser/{store_def.fgc_profile}"
                command = [
                    "bash",
                    "-c",
                    _LOGIN_SCRIPT,
                    "dewcatcher-login",
                    profile_dir,
                    store_def.login_url,
                ]
                image = self._settings.fgc_image
                await asyncio.to_thread(self._docker.ensure_image, image)

                container_name = login_container_name(self._settings, session_id)
                labels = {
                    "dewcatcher.managed": "true",
                    "dewcatcher.kind": "login",
                    "dewcatcher.session_id": session_id,
                    "dewcatcher.store_id": store_id,
                }
                container_id = await asyncio.to_thread(
                    self._docker.create_container,
                    name=container_name,
                    image=image,
                    command=command,
                    environment=env,
                    host_data_path=host_data_path,
                    data_mount_path="/fgc/data",
                    network=self._settings.dewcatcher_net_name,
                    labels=labels,
                    tty=True,
                    stop_timeout=self._settings.auth_session_close_timeout_seconds,
                )
                await self._set_container_id(session_id, container_id)
                await asyncio.to_thread(self._docker.start_container, container_id)
                await self._wait_until_ready(container_id)

                async with self._db.connect() as conn:
                    cursor = await conn.execute(
                        """
                        UPDATE auth_sessions
                        SET status = 'active'
                        WHERE id = ? AND status = 'starting'
                        """,
                        (session_id,),
                    )
                    activated = cursor.rowcount == 1
                    await cursor.close()
                    await conn.commit()
                if not activated:
                    raise AuthSessionStartupError(
                        "Login session was closed before it became active"
                    )
        except BaseException as exc:
            self._passwords.pop(session_id, None)
            await self._mark_failed(session_id)
            if container_id is not None:
                try:
                    await asyncio.to_thread(self._docker.remove_container, container_id)
                except Exception:
                    logger.exception(
                        "Failed to remove login container %s after startup failure",
                        container_id,
                    )
            self._locks.release([store_id])
            if isinstance(exc, (asyncio.CancelledError, AuthSessionStartupError, DockerError)):
                raise
            logger.exception("Failed to start login session for store %s", store_id)
            raise AuthSessionStartupError(f"Failed to start login session: {exc}") from exc

        row = await self._fetch_session_row(session_id)
        if row is None:
            raise RuntimeError(f"Auth session {session_id} disappeared")
        return self._session_out(row)

    async def get_session(self, session_id: str) -> dict[str, Any]:
        row = await self._fetch_session_row(session_id)
        if row is None:
            raise AuthSessionNotFoundError(session_id)
        return self._session_out(row)

    async def list_sessions(
        self,
        *,
        store_id: str | None = None,
        session_status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []
        if store_id is not None:
            clauses.append("store_id = ?")
            params.append(store_id)
        if session_status is not None:
            clauses.append("status = ?")
            params.append(session_status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""

        async with self._db.connect() as conn:
            cursor = await conn.execute(
                f"SELECT COUNT(*) AS total FROM auth_sessions{where}",
                params,
            )
            total_row = await cursor.fetchone()
            await cursor.close()
            total = int(total_row["total"]) if total_row is not None else 0

            cursor = await conn.execute(
                f"""
                SELECT {_SESSION_COLUMNS}
                FROM auth_sessions{where}
                ORDER BY created_at DESC, rowid DESC
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            )
            rows = await cursor.fetchall()
            await cursor.close()

        return {
            "items": [self._session_out(dict(row)) for row in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    async def _expire_session(self, session_id: str) -> bool:
        async with self._session_lock(session_id):
            row = await self._fetch_session_row(session_id)
            if row is None or row["status"] not in _ACTIVE_STATUSES:
                return False
            if row["expires_at"] > utc_now_iso():
                return False

            await self._set_status(session_id, "closing")
            container_id = row["container_id"]
            if container_id is not None:
                try:
                    await asyncio.to_thread(
                        self._docker.stop_container,
                        container_id,
                        self._settings.auth_session_close_timeout_seconds,
                    )
                except Exception:
                    logger.exception("Failed to stop expired login container %s", container_id)
                try:
                    await asyncio.to_thread(self._docker.remove_container, container_id)
                except Exception:
                    logger.exception("Failed to remove expired login container %s", container_id)

            await self._set_status(session_id, "expired", closed_at=utc_now_iso())
            self._passwords.pop(session_id, None)
            self._locks.release([row["store_id"]])
            logger.info("Expired login session %s for store %s", session_id, row["store_id"])
            return True

    async def reap_expired(self) -> list[str]:
        """Close login sessions whose expiry time has passed."""
        now = utc_now_iso()
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT id FROM auth_sessions
                WHERE status IN ('starting', 'active') AND expires_at <= ?
                ORDER BY created_at
                """,
                (now,),
            )
            session_ids = [row["id"] for row in await cursor.fetchall()]
            await cursor.close()

        expired: list[str] = []
        for session_id in session_ids:
            if await self._expire_session(session_id):
                expired.append(session_id)
        return expired

    async def close_session(self, session_id: str) -> dict[str, Any]:
        """Gracefully close a login session and trigger a post_login verification run."""
        async with self._session_lock(session_id):
            row = await self._fetch_session_row(session_id)
            if row is None:
                raise AuthSessionNotFoundError(session_id)

            if row["status"] not in ("starting", "active"):
                # Idempotent close for sessions that already ended (closed/expired/failed).
                return {**self._session_out(row), "verification_run_id": None}

            store_id = row["store_id"]
            container_id = row["container_id"]
            await self._set_status(session_id, "closing")

            close_error: Exception | None = None
            if container_id is not None:
                try:
                    await asyncio.to_thread(
                        self._docker.stop_container,
                        container_id,
                        self._settings.auth_session_close_timeout_seconds,
                    )
                except Exception as exc:
                    close_error = exc
                    logger.warning("Failed to stop login container %s: %s", container_id, exc)
                try:
                    await asyncio.to_thread(self._docker.remove_container, container_id)
                except Exception as exc:
                    if close_error is None:
                        close_error = exc
                    logger.warning("Failed to remove login container %s: %s", container_id, exc)

            if close_error is not None:
                await self._set_status(session_id, "failed", closed_at=utc_now_iso())
                self._passwords.pop(session_id, None)
                self._locks.release([store_id])
                raise AuthSessionCloseError(
                    f"Failed to close login session '{session_id}': {close_error}"
                ) from close_error

            closed_at = utc_now_iso()
            async with self._db.connect() as conn:
                await conn.execute(
                    "UPDATE stores SET needs_auth = 0, updated_at = ? WHERE id = ?",
                    (closed_at, store_id),
                )
                await conn.execute(
                    "UPDATE auth_sessions SET status = 'closed', closed_at = ? WHERE id = ?",
                    (closed_at, session_id),
                )
                await conn.commit()
            self._passwords.pop(session_id, None)

            self._locks.release([store_id])

            verification_run_id: str | None = None
            try:
                run = await self._runner.trigger([store_id], trigger="post_login")
                verification_run_id = run["id"]
            except Exception:
                logger.exception(
                    "Failed to trigger post_login verification run for store %s",
                    store_id,
                )

            updated = await self._fetch_session_row(session_id)
            if updated is None:
                raise RuntimeError(f"Auth session {session_id} disappeared")
            return {
                **self._session_out(updated),
                "verification_run_id": verification_run_id,
            }

    async def _shutdown_session(self, session_id: str) -> None:
        async with self._session_lock(session_id):
            row = await self._fetch_session_row(session_id)
            if row is None or row["status"] not in ("starting", "active", "closing"):
                return
            await self._set_status(session_id, "closing")
            container_id = row["container_id"]
            if container_id is not None:
                try:
                    await asyncio.to_thread(
                        self._docker.stop_container,
                        container_id,
                        self._settings.auth_session_close_timeout_seconds,
                    )
                except Exception:
                    logger.exception(
                        "Failed to stop login container %s during shutdown",
                        container_id,
                    )
                try:
                    await asyncio.to_thread(self._docker.remove_container, container_id)
                except Exception:
                    logger.exception(
                        "Failed to remove login container %s during shutdown",
                        container_id,
                    )
            await self._set_status(session_id, "failed", closed_at=utc_now_iso())
            self._passwords.pop(session_id, None)
            self._locks.release([row["store_id"]])

    async def shutdown(self) -> None:
        """Stop the reaper and gracefully close any active login containers."""
        await self.stop_reaper()
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT id FROM auth_sessions
                WHERE status IN ('starting', 'active', 'closing')
                """
            )
            session_ids = [row["id"] for row in await cursor.fetchall()]
            await cursor.close()
        if not session_ids:
            return
        await asyncio.gather(
            *(self._shutdown_session(session_id) for session_id in session_ids),
            return_exceptions=True,
        )

    async def reconcile_on_startup(self) -> tuple[int, list[str]]:
        """Mark interrupted login sessions failed and remove orphan login containers."""
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                """
                UPDATE auth_sessions
                SET status = 'failed', closed_at = COALESCE(closed_at, ?)
                WHERE status IN ('starting', 'active', 'closing')
                """,
                (utc_now_iso(),),
            )
            interrupted = cursor.rowcount
            await cursor.close()
            await conn.commit()

        removed: list[str] = []
        try:
            removed = await asyncio.wait_for(
                asyncio.to_thread(
                    self._docker.cleanup_managed_containers,
                    {"dewcatcher.managed": "true", "dewcatcher.kind": "login"},
                ),
                timeout=self._settings.docker_timeout_seconds + 10,
            )
        except Exception as exc:
            logger.warning("Could not clean up orphan login containers on startup: %s", exc)

        if interrupted or removed:
            logger.info(
                "Startup reconciliation: %d interrupted login session(s), "
                "%d orphan login container(s) removed",
                interrupted,
                len(removed),
            )
        return interrupted, removed
