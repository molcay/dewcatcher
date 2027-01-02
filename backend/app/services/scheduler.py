from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.config import Settings
from app.db import Database
from app.services.daily_claimer import DailyClaimer
from app.services.fgc_runner import FgcRunner
from app.services.housekeeping import delete_old_history
from app.services.locks import StoreBusyError
from app.services.schedule import parse_cron
from app.services.store_catalog import list_stores

logger = logging.getLogger(__name__)

CLAIM_JOB_ID = "claims"


class SchedulerService:
    """Starts every enabled store and the daily claims on one schedule, and cleans up."""

    def __init__(
        self,
        *,
        settings: Callable[[], Settings],
        db: Database,
        runner: FgcRunner,
        daily_claimer: DailyClaimer,
    ) -> None:
        self._settings_source = settings
        self._db = db
        self._runner = runner
        self._daily_claimer = daily_claimer
        self._scheduler: AsyncIOScheduler | None = None
        if settings().scheduler_enabled:
            self._scheduler = AsyncIOScheduler()

    @property
    def _settings(self) -> Settings:
        """Current settings, including a schedule saved while running."""
        return self._settings_source()

    @property
    def running(self) -> bool:
        return bool(self._scheduler is not None and self._scheduler.running)

    @property
    def next_run_at(self) -> datetime | None:
        job = self._scheduler.get_job(CLAIM_JOB_ID) if self._scheduler is not None else None
        return getattr(job, "next_run_time", None)

    async def start(self) -> None:
        if self._scheduler is None:
            logger.info("Scheduler is disabled")
            return
        self.sync()
        self._scheduler.add_job(self.clean_up, IntervalTrigger(days=1), id="clean-up")
        self._scheduler.start()
        logger.info("Scheduler started, next claim run: %s", self.next_run_at or "none")

    async def shutdown(self) -> None:
        if self._scheduler is None or not self._scheduler.running:
            return
        # AsyncIOScheduler.shutdown schedules the actual stop on the event loop.
        self._scheduler.shutdown(wait=False)
        for _ in range(5):
            if not self._scheduler.running:
                return
            await asyncio.sleep(0)

    def sync(self) -> None:
        """Apply the current schedule."""
        if self._scheduler is None:
            return
        if self._scheduler.get_job(CLAIM_JOB_ID) is not None:
            self._scheduler.remove_job(CLAIM_JOB_ID)
        settings = self._settings
        if not settings.claim_schedule:
            return
        try:
            trigger = parse_cron(settings.claim_schedule, settings.scheduler_timezone)
        except ValueError as exc:
            logger.error("Scheduled runs are off: the saved schedule %s", exc)
            return
        self._scheduler.add_job(
            self._run_scheduled,
            trigger=trigger,
            id=CLAIM_JOB_ID,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )

    async def _run_scheduled(self) -> None:
        self._daily_claimer.start_scheduled()
        store_ids = [store["id"] for store in await list_stores(self._db) if store["enabled"]]
        if not store_ids:
            logger.info("Scheduled run skipped: no store is turned on")
            return
        try:
            await self._runner.trigger(store_ids, trigger="scheduled")
        except StoreBusyError:
            logger.info("Scheduled run skipped: the previous one hasn't finished")
        except Exception:
            logger.exception("Scheduled run could not be queued")

    async def clean_up(self) -> None:
        await self._runner.remove_leftover_containers()
        await self.delete_old_history()

    async def delete_old_history(self) -> None:
        settings = self._settings
        try:
            await delete_old_history(
                self._db,
                settings.runs_log_dir,
                days=settings.history_retention_days,
            )
        except Exception:
            logger.exception("Old history could not be deleted")
