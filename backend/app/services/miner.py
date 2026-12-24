"""Runs GrubDrops, the Twitch and Kick drops miner, and talks to its web API.

The miner has no published port. Dewcatcher is the only one that signs in to it.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import secrets
from typing import Any

import httpx

from app.config import Settings
from app.db import utc_now_iso
from app.services.app_settings import MINER_FIELDS, AppSettingsService
from app.services.docker_client import ContainerInfo, DockerBackend, DockerError
from app.services.host_paths import host_data_folder

logger = logging.getLogger(__name__)

MINER_PORT = 8080
_CONFIG_LABEL = "dewcatcher.config_hash"
_READY_TIMEOUT_SECONDS = 30.0
_REQUEST_TIMEOUT_SECONDS = 30.0
_MINER_DATA_PATH = "/data"

_MESSAGES = {
    "tdm_no_token": "That file has no Twitch login. Use cookies.jar from TwitchDropsMiner.",
    "android_no_token": "That file has no Twitch login. Use cookies.jar from TwitchDropsMiner.",
    "android_wrong_client": "Twitch issued that login to another app, so it can't be used here.",
    "android_invalid_token": "Twitch no longer accepts that login. Sign in with a code instead.",
    "upstream": "Twitch or Kick didn't answer. Try again in a minute.",
    "conflict": "That game is already on your list.",
    "not_found": "The miner doesn't know that account or game.",
}


class MinerError(RuntimeError):
    """The miner refused a request. The message can be shown as it is."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        self.status_code = status_code
        super().__init__(message)


class MinerUnavailableError(MinerError):
    """The miner is off, still starting, or doesn't answer."""

    def __init__(self, message: str) -> None:
        super().__init__(message, 503)


def _error_from(response: httpx.Response) -> MinerError:
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    message = str(payload.get("message") or _MESSAGES.get(str(payload.get("error"))) or "")
    message = message[:1].upper() + message[1:]
    status_code = response.status_code if response.status_code in (400, 404, 409) else 502
    return MinerError(message or f"The miner answered with an error ({status_code})", status_code)


class MinerService:
    def __init__(
        self,
        *,
        settings: Settings,
        app_settings: AppSettingsService,
        docker: DockerBackend,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base = settings
        self._app_settings = app_settings
        self._docker = docker
        self._transport = transport
        self._lock = asyncio.Lock()
        self._sign_in_lock = asyncio.Lock()
        self._client: httpx.AsyncClient | None = None
        self._csrf_token = ""

    @property
    def enabled(self) -> bool:
        return self._app_settings.effective.miner_enabled

    # Container

    async def _inspect(self) -> ContainerInfo | None:
        return await asyncio.to_thread(
            self._docker.inspect_container, self._base.miner_container_name
        )

    async def ensure_running(self) -> None:
        """Create, replace, or start the container so it matches the current settings."""
        async with self._lock:
            if not self.enabled:
                return
            options: dict[str, Any] = {
                "image": self._base.miner_image,
                "environment": {
                    "GRUB_SECURE_COOKIES": "0",
                    "GRUB_UPDATE_CHECK": "0",
                    "TZ": self._app_settings.effective.scheduler_timezone,
                },
                "host_data_path": await asyncio.to_thread(
                    host_data_folder, self._base, self._docker, "miner"
                ),
                "network": self._base.dewcatcher_net_name,
                "run_as": f"{os.getuid()}:{os.getgid()}",
            }
            config_hash = hashlib.sha256(json.dumps(options, sort_keys=True).encode()).hexdigest()
            info = await self._inspect()
            if info is not None and info.labels.get(_CONFIG_LABEL) != config_hash:
                # Pull first, so a failed download leaves the old miner running.
                await asyncio.to_thread(self._docker.ensure_image, options["image"])
                await asyncio.to_thread(self._docker.stop_container, info.id, 15)
                await asyncio.to_thread(self._docker.remove_container, info.id)
                info = None
            if info is None:
                await asyncio.to_thread(self._docker.ensure_image, options["image"])
                container_id = await asyncio.to_thread(
                    lambda: self._docker.create_container(
                        name=self._base.miner_container_name,
                        command=None,
                        data_mount_path=_MINER_DATA_PATH,
                        tty=False,
                        labels={
                            "dewcatcher.managed": "true",
                            "dewcatcher.kind": "miner",
                            _CONFIG_LABEL: config_hash,
                        },
                        **options,
                    )
                )
                await asyncio.to_thread(self._docker.start_container, container_id)
            elif not info.running and info.status != "restarting":
                await asyncio.to_thread(self._docker.start_container, info.id)

    async def start(self) -> None:
        await self._app_settings.update({"miner_enabled": True}, allowed=MINER_FIELDS)
        await self.ensure_running()
        deadline = asyncio.get_running_loop().time() + _READY_TIMEOUT_SECONDS
        while not await self.healthy():
            if asyncio.get_running_loop().time() > deadline:
                raise MinerUnavailableError("The miner started but doesn't answer yet")
            await asyncio.sleep(0.5)

    async def stop(self) -> None:
        await self._app_settings.update({"miner_enabled": False}, allowed=MINER_FIELDS)
        async with self._lock:
            info = await self._inspect()
            if info is not None:
                await asyncio.to_thread(self._docker.stop_container, info.id, 15)
            await self._close_client()

    async def close(self) -> None:
        """Forget the connection. The miner itself keeps running."""
        await self._close_client()

    # Connection

    async def _close_client(self) -> None:
        client, self._client = self._client, None
        self._csrf_token = ""
        if client is not None:
            await client.aclose()

    async def _connect(self) -> httpx.AsyncClient:
        if not self.enabled:
            raise MinerUnavailableError("The miner is off")
        info = await self._inspect()
        ip_address = info.network_ips.get(self._base.dewcatcher_net_name) if info else None
        if info is None or not info.running or not ip_address:
            raise MinerUnavailableError("The miner isn't running")
        base_url = httpx.URL(f"http://{ip_address}:{MINER_PORT}")
        if self._client is None or self._client.base_url != base_url:
            await self._close_client()
            self._client = httpx.AsyncClient(
                base_url=base_url,
                timeout=_REQUEST_TIMEOUT_SECONDS,
                transport=self._transport,
                trust_env=False,
            )
        return self._client

    async def healthy(self) -> bool:
        try:
            client = await self._connect()
            return (await client.get("/healthz", timeout=5)).status_code == 200
        except (MinerUnavailableError, DockerError, httpx.HTTPError):
            return False

    def _password(self) -> str:
        path = self._base.miner_password_path
        try:
            return path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            password = secrets.token_urlsafe(24)
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(password)
            return password

    async def _sign_in(self, client: httpx.AsyncClient) -> None:
        async with self._sign_in_lock:
            session = (await client.get("/api/session")).raise_for_status().json()
            if not session["authed"]:
                password = await asyncio.to_thread(self._password)
                body = {"password": password}
                path = "/api/login"
                if session["setup_needed"]:
                    body["confirm"] = password
                    path = "/api/setup"
                response = await client.post(
                    path, json=body, headers={"X-CSRF-Token": session["csrf_token"]}
                )
                if response.status_code == 401:
                    raise MinerError(
                        "The miner's data has a different password. Put it in "
                        f"{self._base.miner_password_path.name}, inside the data folder."
                    )
                response.raise_for_status()
                session = (await client.get("/api/session")).raise_for_status().json()
            self._csrf_token = session["csrf_token"]

    async def call(self, method: str, path: str, **kwargs: Any) -> Any:
        """Call the miner's API, signing in when needed. Returns the decoded answer."""
        client = await self._connect()
        try:
            if not self._csrf_token:
                await self._sign_in(client)
            for attempt in (1, 2):
                response = await client.request(
                    method, f"/api{path}", headers={"X-CSRF-Token": self._csrf_token}, **kwargs
                )
                if response.status_code not in (401, 403) or attempt == 2:
                    break
                await self._sign_in(client)
            if response.is_error:
                raise _error_from(response)
            return response.json() if response.content else None
        except httpx.HTTPError as exc:
            raise MinerUnavailableError("The miner doesn't answer") from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise MinerError("The miner gave an answer Dewcatcher doesn't understand") from exc

    # What the page shows

    async def describe(self, *, show_codes: bool) -> dict[str, Any]:
        page: dict[str, Any] = {
            "status": "off",
            "error": None,
            "accounts": [],
            "games": [],
            "drops": [],
            "drop_total": 0,
        }
        if not self.enabled:
            return page
        try:
            accounts, runners, games, claims = await asyncio.gather(
                self.call("GET", "/accounts"),
                self.call("GET", "/runners"),
                self.call("GET", "/games"),
                self.call("GET", "/claims", params={"limit": 20}),
            )
            by_account = {runner["account_id"]: runner for runner in runners}
            page["accounts"] = [
                _account_out(account, by_account.get(account["id"], {})) for account in accounts
            ]
            page["games"] = [_game_out(game) for game in games["games"]]
            page["drops"] = [_drop_out(item, show_codes=show_codes) for item in claims["items"]]
            page["drop_total"] = claims["total"]
            page["status"] = "running"
        except MinerUnavailableError as exc:
            page.update(status="unavailable", error=str(exc))
        except (MinerError, DockerError) as exc:
            page.update(status="failed", error=str(exc))
        except (KeyError, TypeError) as exc:
            logger.warning("Unexpected answer from the miner: %r", exc)
            page.update(
                status="failed", error="The miner gave an answer Dewcatcher doesn't understand"
            )
        return page

    # Changes

    async def _create_account(self, platform: str) -> str:
        created = await self.call("POST", "/accounts", json={"platform": platform})
        return str(created["id"])

    async def start_twitch_code(self, account_id: str | None) -> dict[str, Any]:
        """Ask Twitch for a code to enter on its site. Adds an account when none is given."""
        is_new = account_id is None
        account_id = account_id or await self._create_account("twitch")
        try:
            code = await self.call("POST", f"/accounts/{account_id}/twitch/device")
        except MinerError:
            if is_new:
                await self.remove_account(account_id)
            raise
        return {"account_id": account_id, **code}

    async def twitch_code_status(self, account_id: str) -> str:
        return str((await self.call("GET", f"/accounts/{account_id}/twitch/device"))["status"])

    async def import_twitch(self, cookies_jar: bytes, account_id: str | None) -> None:
        body = {"jar": base64.b64encode(cookies_jar).decode("ascii")}
        if account_id:
            body["account_id"] = account_id
        await self.call("POST", "/login/twitch/android", json=body)

    async def save_kick_cookies(self, cookies_txt: str, account_id: str | None) -> bool:
        """Store a Kick login. Returns whether Kick accepted it."""
        is_new = account_id is None
        account_id = account_id or await self._create_account("kick")
        try:
            result = await self.call(
                "POST", f"/accounts/{account_id}/kick/session", json={"cookies_txt": cookies_txt}
            )
        except MinerError:
            if is_new:
                await self.remove_account(account_id)
            raise
        return bool(result["verified"])

    async def set_account_enabled(self, account_id: str, enabled: bool) -> None:
        await self.call("PUT", f"/accounts/{account_id}/enabled", json={"enabled": enabled})

    async def remove_account(self, account_id: str) -> None:
        await self.call("DELETE", f"/accounts/{account_id}")

    async def search_games(self, query: str) -> list[str]:
        """Names of matching games that aren't on the list yet."""
        hits = await self.call("GET", "/games/search", params={"q": query})
        return [hit["name"] for hit in hits if not hit["chosen"]][:10]

    async def add_game(self, name: str) -> None:
        await self.call("POST", "/games", json={"name": name})

    async def set_games(self, game_ids: list[str]) -> None:
        await self.call("PUT", "/games", json={"ids": game_ids})


def _account_out(account: dict[str, Any], runner: dict[str, Any]) -> dict[str, Any]:
    current = runner.get("current")
    return {
        "id": account["id"],
        "platform": account["platform"],
        "name": account["name"],
        "enabled": account["enabled"],
        "needs_login": account["needs_login"],
        "state": runner.get("state") or account["state"],
        "channel": runner.get("channel") or None,
        "current": {
            "game": current["game"],
            "reward": current["benefit_name"],
            "minutes": current["minutes"],
            "required_minutes": current["required_minutes"],
        }
        if current
        else None,
    }


def _web_link(url: str) -> str | None:
    return url if url.startswith(("https://", "http://")) else None


def _game_out(game: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": game["id"],
        "name": game["name"],
        "campaigns": [
            {"platform": item["platform"], "name": item["name"], "ends_at": item["ends_at"]}
            for item in game["campaigns"] or []
        ],
        "needs_link": [
            {"account_name": item["account_name"], "url": _web_link(item["url"])}
            for item in game["needs_link"] or []
        ],
    }


def _drop_out(item: dict[str, Any], *, show_codes: bool) -> dict[str, Any]:
    return {
        "name": item["benefit_name"],
        "game": item["game"],
        "platform": item["platform"],
        "account_name": item["account_name"],
        "claimed_at": item["claimed_at"] or utc_now_iso(),
        "has_code": bool(item["code"]),
        "code": (item["code"] or None) if show_codes else None,
    }
