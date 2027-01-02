from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import Settings
from app.db import Database, utc_now_iso

logger = logging.getLogger(__name__)

NOTIFICATION_EVENTS = (
    "claims",
    "run_failed",
    "auth_required",
    "drops",
    "miner_login",
    "miner_down",
    "daily_claims",
)


class NotificationConfigurationError(RuntimeError):
    """Notifications are disabled or no delivery channel is configured."""


@dataclass(frozen=True, slots=True)
class NotificationResult:
    channel: str
    status: str
    error: str | None
    delivery_id: int | None


class NotificationService:
    """Deliver Dewcatcher events to ntfy, Discord, and/or a generic JSON webhook."""

    def __init__(
        self,
        *,
        settings: Settings | Callable[[], Settings],
        db: Database,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings_source = settings
        self._db = db
        self._transport = transport

    @property
    def _settings(self) -> Settings:
        """Current settings; a callable source picks up changes saved while running."""
        source = self._settings_source
        return source if isinstance(source, Settings) else source()

    @property
    def public_url(self) -> str:
        return self._settings.public_url

    def _channel_configured(self, channel: str) -> bool:
        if channel == "ntfy":
            return bool(self._settings.ntfy_topic)
        if channel == "discord":
            return bool(self._settings.discord_webhook_url.get_secret_value())
        if channel == "webhook":
            return bool(self._settings.webhook_url)
        return False

    def configured_channels(self) -> list[str]:
        return [name for name in ("ntfy", "discord", "webhook") if self._channel_configured(name)]

    @property
    def active(self) -> bool:
        return self._settings.notifications_enabled and bool(self.configured_channels())

    def status(self) -> dict[str, Any]:
        channels = [
            {
                "name": "ntfy",
                "configured": self._channel_configured("ntfy"),
                "description": "Push notification via ntfy",
            },
            {
                "name": "discord",
                "configured": self._channel_configured("discord"),
                "description": "Discord webhook message",
            },
            {
                "name": "webhook",
                "configured": self._channel_configured("webhook"),
                "description": "Generic JSON webhook",
            },
        ]
        return {
            "enabled": self._settings.notifications_enabled,
            "active": self.active,
            "channels": channels,
            "events": list(NOTIFICATION_EVENTS),
        }

    async def notify(
        self,
        *,
        event: str,
        title: str,
        message: str,
        store_id: str | None = None,
        run_id: str | None = None,
        link: str | None = None,
    ) -> list[NotificationResult]:
        """Send one event to every configured channel. Never raises for delivery errors."""
        if not self._settings.notifications_enabled:
            return []
        channels = self.configured_channels()
        if not channels:
            return []

        results: list[NotificationResult] = []
        async with httpx.AsyncClient(
            transport=self._transport,
            timeout=self._settings.notification_timeout_seconds,
            follow_redirects=True,
        ) as client:
            for channel in channels:
                error: str | None = None
                status = "sent"
                try:
                    await self._send_channel(
                        client,
                        channel=channel,
                        event=event,
                        title=title,
                        message=message,
                        store_id=store_id,
                        run_id=run_id,
                        link=link,
                    )
                except Exception as exc:
                    status = "failed"
                    error = _format_error(exc)
                    logger.warning(
                        "Notification delivery failed (event=%s channel=%s): %s",
                        event,
                        channel,
                        error,
                    )

                delivery_id = await self._record_delivery(
                    event=event,
                    channel=channel,
                    store_id=store_id,
                    run_id=run_id,
                    title=title,
                    message=message,
                    status=status,
                    error=error,
                )
                results.append(
                    NotificationResult(
                        channel=channel,
                        status=status,
                        error=error,
                        delivery_id=delivery_id,
                    )
                )
        return results

    async def send_test(self) -> list[NotificationResult]:
        if not self._settings.notifications_enabled:
            raise NotificationConfigurationError("Notifications are disabled")
        if not self.configured_channels():
            raise NotificationConfigurationError("No notification channels are configured")
        message = "Dewcatcher notifications are working."
        if self._settings.public_url:
            message = f"{message} Open {self._settings.public_url}"
        return await self.notify(
            event="test",
            title="Dewcatcher test notification",
            message=message,
            link=self._settings.public_url or None,
        )

    async def list_deliveries(
        self,
        *,
        event: str | None = None,
        channel: str | None = None,
        delivery_status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []
        if event is not None:
            clauses.append("event = ?")
            params.append(event)
        if channel is not None:
            clauses.append("channel = ?")
            params.append(channel)
        if delivery_status is not None:
            clauses.append("status = ?")
            params.append(delivery_status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""

        async with self._db.connect() as conn:
            cursor = await conn.execute(
                f"SELECT COUNT(*) AS total FROM notification_deliveries{where}",
                params,
            )
            total_row = await cursor.fetchone()
            await cursor.close()
            total = int(total_row["total"]) if total_row is not None else 0

            cursor = await conn.execute(
                f"""
                SELECT id, event, channel, store_id, run_id, title, message,
                       status, error, created_at
                FROM notification_deliveries{where}
                ORDER BY created_at DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            )
            rows = await cursor.fetchall()
            await cursor.close()

        return {
            "items": [dict(row) for row in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    async def _send_channel(
        self,
        client: httpx.AsyncClient,
        *,
        channel: str,
        event: str,
        title: str,
        message: str,
        store_id: str | None,
        run_id: str | None,
        link: str | None,
    ) -> None:
        if channel == "ntfy":
            await self._send_ntfy(
                client,
                title=title,
                message=message,
                link=link,
            )
        elif channel == "discord":
            await self._send_discord(
                client,
                title=title,
                message=message,
                link=link,
            )
        elif channel == "webhook":
            await self._send_webhook(
                client,
                event=event,
                title=title,
                message=message,
                store_id=store_id,
                run_id=run_id,
                link=link,
            )
        else:
            raise ValueError(f"Unsupported notification channel: {channel}")

    async def _send_ntfy(
        self,
        client: httpx.AsyncClient,
        *,
        title: str,
        message: str,
        link: str | None,
    ) -> None:
        payload: dict[str, Any] = {
            "topic": self._settings.ntfy_topic,
            "title": title,
            "message": message,
            "priority": 3,
        }
        if link:
            payload["click"] = link
        headers: dict[str, str] = {}
        ntfy_token = self._settings.ntfy_token.get_secret_value()
        if ntfy_token:
            headers["Authorization"] = f"Bearer {ntfy_token}"
        response = await client.post(self._settings.ntfy_url, json=payload, headers=headers)
        response.raise_for_status()

    async def _send_discord(
        self,
        client: httpx.AsyncClient,
        *,
        title: str,
        message: str,
        link: str | None,
    ) -> None:
        content = f"**{title}**\n{message}"
        if link:
            content = f"{content}\n{link}"
        if len(content) > 1950:
            content = f"{content[:1947]}..."
        response = await client.post(
            self._settings.discord_webhook_url.get_secret_value(),
            # A message can quote a website, which must not alert a whole server.
            json={
                "username": "Dewcatcher",
                "content": content,
                "allowed_mentions": {"parse": []},
            },
        )
        response.raise_for_status()

    async def _send_webhook(
        self,
        client: httpx.AsyncClient,
        *,
        event: str,
        title: str,
        message: str,
        store_id: str | None,
        run_id: str | None,
        link: str | None,
    ) -> None:
        payload = {
            "event": event,
            "title": title,
            "message": message,
            "store_id": store_id,
            "run_id": run_id,
            "link": link,
            "timestamp": utc_now_iso(),
        }
        headers = {"User-Agent": "Dewcatcher"}
        webhook_token = self._settings.webhook_token.get_secret_value()
        if webhook_token:
            headers["Authorization"] = f"Bearer {webhook_token}"
        response = await client.post(
            self._settings.webhook_url,
            json=payload,
            headers=headers,
        )
        response.raise_for_status()

    async def _record_delivery(
        self,
        *,
        event: str,
        channel: str,
        store_id: str | None,
        run_id: str | None,
        title: str,
        message: str,
        status: str,
        error: str | None,
    ) -> int | None:
        try:
            async with self._db.connect() as conn:
                cursor = await conn.execute(
                    """
                    INSERT INTO notification_deliveries
                        (event, channel, store_id, run_id, title, message,
                         status, error, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event,
                        channel,
                        store_id,
                        run_id,
                        title,
                        message,
                        status,
                        error,
                        utc_now_iso(),
                    ),
                )
                delivery_id = cursor.lastrowid
                await cursor.close()
                await conn.commit()
            return int(delivery_id) if delivery_id is not None else None
        except Exception:
            logger.exception("Failed to record notification delivery")
            return None


def shorten(lines: list[str], limit: int = 20) -> str:
    """Join lines into one message, without letting a long list fill it."""
    rest = len(lines) - limit
    return "\n".join(lines[:limit] + ([f"…and {rest} more"] if rest > 0 else []))


def _format_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        response = exc.response
        detail = " ".join(response.text.strip().split())[:300]
        base = f"HTTP {response.status_code}"
        return f"{base}: {detail}" if detail else base
    text = str(exc).strip()
    if text:
        return f"{exc.__class__.__name__}: {text}"[:500]
    return exc.__class__.__name__
