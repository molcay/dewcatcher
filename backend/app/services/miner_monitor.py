"""Keeps the miner running and turns what happens there into notifications."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.db import Database, utc_now_iso
from app.services.docker_client import DockerError
from app.services.drop_workers import DropWorkerService
from app.services.miner import MinerError, MinerService
from app.services.notifications import NotificationService

logger = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 60.0
# Checks that must fail in a row before it counts as an outage, so updates stay quiet.
FAILURES_BEFORE_ALERT = 3
_LAST_SEEN_KEY = "miner_last_notification"
_DROP_KINDS = {"claim", "daily_reward", "reward_code"}
_LOGIN_KINDS = {"auth", "needs_link"}


class MinerMonitor:
    def __init__(
        self,
        *,
        db: Database,
        miner: MinerService,
        drop_workers: DropWorkerService,
        notifier: NotificationService,
    ) -> None:
        self._db = db
        self._miner = miner
        self._drop_workers = drop_workers
        self._notifier = notifier
        self._task: asyncio.Task[None] | None = None
        self._failures = 0
        # None until the first check, so a restart doesn't repeat old alerts.
        self._failed_workers: set[str] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="miner-monitor")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _loop(self) -> None:
        while True:
            for check in (self.check_miner, self.check_workers):
                try:
                    await check()
                except Exception:
                    logger.exception("Miner check failed")
            await asyncio.sleep(CHECK_INTERVAL_SECONDS)

    async def _notify(self, event: str, title: str, message: str) -> None:
        base = self._notifier.public_url
        await self._notifier.notify(
            event=event,
            title=title,
            message=message,
            link=f"{base}/?view=miner" if base else None,
        )

    async def check_miner(self) -> None:
        if not self._miner.enabled:
            self._failures = 0
            return
        problem = "It doesn't answer."
        try:
            await self._miner.ensure_running()
        except (DockerError, OSError) as exc:
            problem = str(exc)
            logger.warning("Can't start the miner: %s", exc)
        if not await self._miner.healthy():
            # It may have been turned off while this check was running.
            if not self._miner.enabled:
                return
            self._failures += 1
            if self._failures == FAILURES_BEFORE_ALERT:
                await self._notify("miner_down", "Drops miner stopped working", problem)
            return
        if self._failures >= FAILURES_BEFORE_ALERT:
            await self._notify("miner_down", "Drops miner is working again", "It answers again.")
        self._failures = 0
        try:
            await self._forward_notifications()
        except MinerError as exc:
            logger.warning("Can't read the miner's notifications: %s", exc)

    async def _forward_notifications(self) -> None:
        items = (await self._miner.call("GET", "/notifications", params={"limit": 100}))["items"]
        newest = max((item["id"] for item in items), default=0)
        last_seen = await self._read_last_seen()
        if last_seen == newest:
            return
        await self._save_last_seen(newest)
        # Skip what happened before Dewcatcher first looked, or before the data was replaced.
        if last_seen is None or newest < last_seen:
            return
        new = [item for item in reversed(items) if item["id"] > last_seen]
        drops = [_line(item) for item in new if item["kind"] in _DROP_KINDS]
        logins = [_line(item) for item in new if item["kind"] in _LOGIN_KINDS]
        if drops:
            title = f"Claimed {len(drops)} drop{'s' if len(drops) != 1 else ''}"
            await self._notify("drops", title, _shorten(drops))
        if logins:
            await self._notify("miner_login", "Drops miner needs you", _shorten(logins))

    async def _read_last_seen(self) -> int | None:
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                "SELECT value FROM app_settings WHERE key = ?", (_LAST_SEEN_KEY,)
            )
            row = await cursor.fetchone()
        return int(row["value"]) if row is not None else None

    async def _save_last_seen(self, value: int) -> None:
        async with self._db.connect() as conn:
            await conn.execute(
                """
                INSERT INTO app_settings (key, value, encrypted, updated_at)
                VALUES (?, ?, 0, ?)
                ON CONFLICT (key) DO UPDATE SET
                    value = excluded.value, updated_at = excluded.updated_at
                """,
                (_LAST_SEEN_KEY, str(value), utc_now_iso()),
            )
            await conn.commit()

    async def check_workers(self) -> None:
        """Tell about drop workers from the config file that stopped unexpectedly."""
        workers = await self._drop_workers.list_workers()
        failed = {worker["id"]: worker for worker in workers if worker["status"] == "failed"}
        if self._failed_workers is not None:
            for worker_id in failed.keys() - self._failed_workers:
                worker = failed[worker_id]
                await self._notify(
                    "miner_down",
                    f"{worker['name']} stopped working",
                    worker["last_error"] or "Its container stopped.",
                )
        self._failed_workers = set(failed)


def _line(item: dict[str, Any]) -> str:
    if item["kind"] == "auth":
        return f"• Sign in again: {item['account_name']}"
    if item["kind"] == "needs_link":
        text = f"• Link your game account for {item['game'] or item['title']}"
        return f"{text}: {item['link']}" if item["link"] else text
    name = item["title"] or "Reward"
    return f"• {name} ({item['game']})" if item["game"] else f"• {name}"


def _shorten(lines: list[str], limit: int = 20) -> str:
    rest = len(lines) - limit
    return "\n".join(lines[:limit] + ([f"…and {rest} more"] if rest > 0 else []))
