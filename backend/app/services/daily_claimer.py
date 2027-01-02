"""Runs Daily Claimer, which collects daily bonuses from websites, and talks to its web API.

It has no published port. Dewcatcher is the only one that signs in to it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
from pathlib import Path
from typing import Any

import httpx
from pydantic import TypeAdapter, ValidationError

from app.config import Settings
from app.db import Database
from app.schemas.daily_claims import (
    Created,
    DailyClaimsOut,
    DailyHistory,
    DailyRun,
    DailySignIn,
    DailyState,
)
from app.services.app_settings import DAILY_CLAIMER_FIELDS, AppSettingsService
from app.services.docker_client import DockerBackend, DockerError
from app.services.host_paths import host_data_folder
from app.services.managed_container import ManagedContainer
from app.services.notifications import NotificationService, shorten

logger = logging.getLogger(__name__)

PORT = 8080
# A copy of docker/seccomp.json in Daily Claimer: Docker's default rules, plus what the
# browser's own sandbox needs.
_SECCOMP_PROFILE = Path(__file__).with_name("daily_claimer_seccomp.json")
_READY_TIMEOUT_SECONDS = 60.0
# Opening a sign-in window waits for the browser to start.
_REQUEST_TIMEOUT_SECONDS = 60.0

CHECK_INTERVAL_SECONDS = 60.0
# Checks that must fail in a row before it counts as an outage, so updates stay quiet.
FAILURES_BEFORE_ALERT = 3
# It may be restarting when the schedule starts.
START_ATTEMPTS = 6
RETRY_SECONDS = 300.0
RUN_CHECK_SECONDS = 15.0
# Keeps a run's results from getting lost when Dewcatcher restarts.
_RUN_KEY = "daily_claimer_run"


class DailyClaimerError(RuntimeError):
    """Daily Claimer refused a request. The message can be shown as it is."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        self.status_code = status_code
        super().__init__(message)


class DailyClaimerUnavailableError(DailyClaimerError):
    """It is off, still starting, or doesn't answer."""

    def __init__(self, message: str) -> None:
        super().__init__(message, 503)


class DailyClaimer:
    def __init__(
        self,
        *,
        settings: Settings,
        app_settings: AppSettingsService,
        db: Database,
        docker: DockerBackend,
        notifier: NotificationService,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base = settings
        self._app_settings = app_settings
        self._db = db
        self._docker = docker
        self._notifier = notifier
        self._transport = transport
        self._container = ManagedContainer(
            docker,
            name=settings.daily_claimer_container_name,
            kind="daily-claimer",
            network=settings.dewcatcher_net_name,
            # Time for its browser to save the newest cookies.
            stop_seconds=30,
        )
        self._sign_in_lock = asyncio.Lock()
        self._client: httpx.AsyncClient | None = None
        # For starting runs. Replaced on every sign-in, so it is never saved.
        self._token = ""
        self._run_id: str | None = None
        self._run_task: asyncio.Task[None] | None = None
        self._check_task: asyncio.Task[None] | None = None
        self._failures = 0

    @property
    def enabled(self) -> bool:
        return self._app_settings.effective.daily_claimer_enabled and bool(
            self._base.daily_claimer_image
        )

    # Container

    async def _options(self) -> dict[str, Any]:
        return {
            "image": self._base.daily_claimer_image,
            "environment": {"BROWSER_PROXY": self._base.daily_claimer_proxy},
            "host_data_path": await asyncio.to_thread(
                host_data_folder, self._base, self._docker, "daily-claimer"
            ),
            "data_mount_path": "/data",
            "run_as": f"{os.getuid()}:{os.getgid()}",
            "init": True,
            "stop_timeout": 30,
            "shm_size": 1024**3,
            "tmpfs": {"/tmp": "mode=1777,size=512m"},
            "seccomp_profile": _SECCOMP_PROFILE.read_text(encoding="utf-8"),
        }

    async def ensure_running(self) -> None:
        """Create, replace, or start the container so it matches the current settings."""
        await self._container.ensure(lambda: self.enabled, self._options)

    async def start(self) -> None:
        if not self._base.daily_claimer_image:
            raise DailyClaimerError("Set DAILY_CLAIMER_IMAGE in .env first", 409)
        await self._app_settings.update(
            {"daily_claimer_enabled": True}, allowed=DAILY_CLAIMER_FIELDS
        )
        await self.ensure_running()
        deadline = asyncio.get_running_loop().time() + _READY_TIMEOUT_SECONDS
        while not await self.healthy():
            if asyncio.get_running_loop().time() > deadline:
                raise DailyClaimerUnavailableError("Daily Claimer started but doesn't answer yet")
            await asyncio.sleep(0.5)

    async def stop(self) -> None:
        await self._app_settings.update(
            {"daily_claimer_enabled": False}, allowed=DAILY_CLAIMER_FIELDS
        )
        await self._cancel(self._run_task)
        self._run_id = None
        await self._db.save_state(_RUN_KEY, None)
        await self._container.stop()
        await self._close_client()

    async def shutdown(self) -> None:
        """Forget the connection. Daily Claimer itself keeps running."""
        await self._cancel(self._check_task)
        await self._cancel(self._run_task)
        await self._close_client()

    @staticmethod
    async def _cancel(task: asyncio.Task[None] | None) -> None:
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # Connection

    async def _close_client(self) -> None:
        client, self._client = self._client, None
        self._token = ""
        if client is not None:
            await client.aclose()

    async def _connect(self) -> httpx.AsyncClient:
        if not self.enabled:
            raise DailyClaimerUnavailableError("Daily claims are off")
        ip_address = await self._container.address()
        if not ip_address:
            raise DailyClaimerUnavailableError("Daily Claimer isn't running")
        base_url = httpx.URL(f"http://{ip_address}:{PORT}")
        if self._client is None or self._client.base_url != base_url:
            await self._close_client()
            self._client = httpx.AsyncClient(
                base_url=base_url,
                # What its own page sends, which other websites can't.
                headers={"X-Daily-Claimer": "1"},
                timeout=_REQUEST_TIMEOUT_SECONDS,
                transport=self._transport,
                trust_env=False,
            )
        return self._client

    async def healthy(self) -> bool:
        try:
            client = await self._connect()
            return (await client.get("/api/health", timeout=5)).status_code == 200
        except DailyClaimerUnavailableError, DockerError, httpx.HTTPError:
            return False

    def _account(self) -> dict[str, str]:
        """The account Dewcatcher uses, saved as username:password."""
        path = self._base.daily_claimer_account_path
        try:
            text = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            text = f"dewcatcher:{secrets.token_urlsafe(24)}"
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
        username, _, password = text.partition(":")
        return {"username": username, "password": password}

    async def _sign_in(self, client: httpx.AsyncClient, old_token: str) -> None:
        async with self._sign_in_lock:
            if self._token != old_token:
                return  # Another request was faster.
            account = await asyncio.to_thread(self._account)
            status = (await client.get("/api/auth/status")).raise_for_status().json()
            path = "/api/auth/setup" if status["setup_needed"] else "/api/auth/login"
            response = await client.post(path, json=account)
            if response.status_code in (401, 422, 429):
                raise DailyClaimerError(
                    "Daily Claimer's data has a different account. Put its name and password in "
                    f"{self._base.daily_claimer_account_path.name}, inside the data folder, as "
                    "name:password. After several tries, it needs 15 minutes."
                )
            response.raise_for_status()
            # Dewcatcher runs the schedule and sends the messages, so nothing happens twice.
            timezone = self._app_settings.effective.scheduler_timezone
            response = await client.post("/api/connection", json={"timezone": timezone})
            token = response.raise_for_status().json()["token"]
            (await client.delete("/api/discord")).raise_for_status()
            self._token = token

    async def _send(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Call Daily Claimer, signing in when needed."""
        client = await self._connect()
        try:
            for attempt in (1, 2):
                token = self._token
                if not token or attempt == 2:
                    await self._sign_in(client, token)
                response = await client.request(
                    method, path, headers={"Authorization": f"Bearer {self._token}"}, **kwargs
                )
                if response.status_code != 401:
                    break
            if response.is_error:
                raise _error_from(response)
            return response
        except httpx.HTTPError as exc:
            raise DailyClaimerUnavailableError("Daily Claimer doesn't answer") from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise DailyClaimerError(_NOT_UNDERSTOOD) from exc

    async def call[T](self, answer: type[T], method: str, path: str, **kwargs: Any) -> T:
        response = await self._send(method, path, **kwargs)
        try:
            return TypeAdapter(answer).validate_json(response.content)
        except ValidationError as exc:
            raise DailyClaimerError(_NOT_UNDERSTOOD) from exc

    # What the page shows and changes

    async def describe(self) -> DailyClaimsOut:
        if not self._base.daily_claimer_image:
            return DailyClaimsOut(status="no_image")
        if not self.enabled:
            return DailyClaimsOut(status="off")
        try:
            state = await self.call(DailyState, "GET", "/api/state")
            run = await self._current_run()
        except DailyClaimerUnavailableError as exc:
            return DailyClaimsOut(status="unavailable", error=str(exc))
        except (DailyClaimerError, DockerError) as exc:
            return DailyClaimsOut(status="failed", error=str(exc))
        waiting = [item.account_id for item in run.accounts if item.status == "waiting"]
        return DailyClaimsOut(
            status="running",
            waiting=waiting,
            run_active=run.status == "running",
            **state.model_dump(),
        )

    async def _current_run(self) -> DailyRun:
        run_id = self._run_id
        if run_id is not None:
            try:
                run = await self._read_run(run_id)
                if run.status == "running":
                    return run
            except DailyClaimerError as exc:
                if exc.status_code != 404:
                    raise
            if self._run_id == run_id:
                self._run_id = None
        return _NO_RUN

    async def save_site(self, fields: dict[str, Any], site_id: str | None = None) -> None:
        if site_id is None:
            await self._send("POST", "/api/sites", json=fields)
        else:
            await self._send("PUT", f"/api/sites/{site_id}", json=fields)

    async def delete_site(self, site_id: str) -> None:
        await self._send("DELETE", f"/api/sites/{site_id}")

    async def add_account(self, site_id: str, label: str) -> None:
        await self._send("POST", f"/api/sites/{site_id}/accounts", json={"label": label})

    async def update_account(self, account_id: str, change: dict[str, Any]) -> None:
        await self._send("PUT", f"/api/accounts/{account_id}", json=change)

    async def delete_account(self, account_id: str) -> None:
        await self._send("DELETE", f"/api/accounts/{account_id}")

    async def history(self, account_id: str, skip: int) -> DailyHistory:
        path = f"/api/accounts/{account_id}/claims"
        return await self.call(DailyHistory, "GET", path, params={"skip": skip})

    async def screenshot(self, claim_id: str) -> bytes:
        return (await self._send("GET", f"/api/claims/{claim_id}/screenshot")).content

    async def claim(self, account_id: str) -> None:
        await self._send("POST", f"/api/accounts/{account_id}/claim")

    async def claim_all(self) -> None:
        self._run_id = await self._start_run(manual=True)

    # Signing in to a website

    async def start_sign_in(self, account_id: str, size: dict[str, int]) -> DailySignIn:
        path = f"/api/accounts/{account_id}/sign-in"
        return await self.call(DailySignIn, "POST", path, json=size)

    async def finish_sign_in(self, sign_in_id: str) -> None:
        await self._send("POST", f"/api/sign-ins/{sign_in_id}/done")

    async def screen(self, sign_in_id: str) -> tuple[str, dict[str, Any]]:
        """Where the sign-in browser can be seen, and how to be let in."""
        # Also signs in when needed.
        await self._send("GET", "/api/state")
        client = await self._connect()
        address = f"{client.base_url.host}:{client.base_url.port}"
        cookies = "; ".join(f"{name}={value}" for name, value in client.cookies.items())
        return f"ws://{address}/vnc/{sign_in_id}", {
            "origin": f"http://{address}",
            "additional_headers": {"Cookie": cookies},
            "proxy": None,
        }

    # Scheduled claims

    async def _start_run(self, *, manual: bool) -> str:
        return (await self.call(Created, "POST", "/run", json={"manual": manual})).id

    async def _read_run(self, run_id: str) -> DailyRun:
        return await self.call(DailyRun, "GET", f"/runs/{run_id}")

    def start_scheduled(self) -> None:
        """Start today's claims in the background. Accounts already claimed today are left alone."""
        if not self.enabled:
            return
        if self._run_task is not None and not self._run_task.done():
            logger.info("Daily claims skipped: the previous ones haven't finished")
            return
        self._run_task = asyncio.create_task(self._run_scheduled(), name="daily-claims")

    async def _run_scheduled(self) -> None:
        for attempt in range(1, START_ATTEMPTS + 1):
            try:
                run_id = await self._start_run(manual=False)
                break
            except (DailyClaimerError, DockerError) as exc:
                logger.warning("Daily claims didn't start: %s", exc)
                if attempt == START_ATTEMPTS:
                    await self._notify("Today's daily claims didn't start", str(exc))
                    return
            await asyncio.sleep(RETRY_SECONDS)
        self._run_id = run_id
        await self._db.save_state(_RUN_KEY, run_id)
        await self._follow(run_id)

    async def _follow(self, run_id: str) -> None:
        """Wait until the run ends, then tell about the accounts that need the user."""
        while True:
            try:
                run = await self._read_run(run_id)
                if run.status == "finished":
                    break
            except DailyClaimerError as exc:
                if exc.status_code == 404:
                    logger.warning("The results of the daily claims are gone")
                    await self._db.save_state(_RUN_KEY, None)
                    return
            except DockerError:
                pass  # An outage gets its own message.
            await asyncio.sleep(RUN_CHECK_SECONDS)
        # Asking again on the same day repeats older results, which were already told.
        new = [
            account
            for account in run.accounts
            if account.started_at is not None and account.started_at >= run.started_at
        ]
        lines = []
        for account in new:
            name = f"• {account.site}, {account.label}"
            if account.result == "needs_sign_in":
                lines.append(f"{name}: sign in again")
            elif account.result == "failed":
                lines.append(f"{name}: {account.message or 'the claim failed'}")
        logger.info("Daily claims finished: %d new, %d with a problem", len(new), len(lines))
        if lines:
            title = f"{len(lines)} daily claim{'s need' if len(lines) != 1 else ' needs'} you"
            await self._notify(title, shorten(lines))
        await self._db.save_state(_RUN_KEY, None)

    # Keeping it running

    async def start_checks(self) -> None:
        run_id = await self._db.read_state(_RUN_KEY)
        if run_id and self.enabled:
            self._run_id = run_id
            self._run_task = asyncio.create_task(self._follow(run_id), name="daily-claims")
        self._check_task = asyncio.create_task(self._check_loop(), name="daily-claimer-checks")

    async def _check_loop(self) -> None:
        while True:
            try:
                await self.check()
            except Exception:
                logger.exception("Daily Claimer check failed")
            await asyncio.sleep(CHECK_INTERVAL_SECONDS)

    async def check(self) -> None:
        if not self.enabled:
            self._failures = 0
            return
        problem = "It doesn't answer."
        try:
            await self.ensure_running()
        except (DockerError, OSError) as exc:
            problem = str(exc)
            logger.warning("Can't start Daily Claimer: %s", exc)
        if await self.healthy():
            if self._failures >= FAILURES_BEFORE_ALERT:
                await self._notify("Daily Claimer is working again", "It answers again.")
            self._failures = 0
            return
        # It may have been turned off while this check was running.
        if self.enabled:
            self._failures += 1
            if self._failures == FAILURES_BEFORE_ALERT:
                await self._notify("Daily Claimer stopped working", problem)

    async def _notify(self, title: str, message: str) -> None:
        base = self._notifier.public_url
        await self._notifier.notify(
            event="daily_claims",
            title=title,
            message=message,
            link=f"{base}/?view=daily" if base else None,
        )


_NOT_UNDERSTOOD = "Daily Claimer gave an answer Dewcatcher doesn't understand"
_NO_RUN = DailyRun(status="finished", started_at="1970-01-01T00:00:00Z", accounts=[])


def _error_from(response: httpx.Response) -> DailyClaimerError:
    detail = None
    with contextlib.suppress(ValueError, KeyError, TypeError):
        detail = response.json()["detail"]
    # Never 401, which would sign the user out of Dewcatcher.
    status_code = response.status_code if response.status_code in (404, 409, 422) else 502
    if not isinstance(detail, str) or status_code == 502:
        detail = f"Daily Claimer answered with an error ({response.status_code})"
    return DailyClaimerError(detail, status_code)
