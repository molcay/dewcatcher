from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from app.db import Database
from app.services.locks import StoreBusyError
from app.services.schedule import parse_cron
from app.services.scheduler import SchedulerService
from app.services.store_catalog import update_store
from tests.conftest import Harness, make_settings


class StubRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], str]] = []
        self.busy = False

    async def trigger(self, store_ids: Sequence[str], trigger: str = "manual") -> dict[str, Any]:
        self.calls.append((list(store_ids), trigger))
        if self.busy:
            raise StoreBusyError("busy")
        return {"id": "stub-run"}


class StubDailyClaimer:
    def __init__(self) -> None:
        self.starts = 0

    def start_scheduled(self) -> None:
        self.starts += 1


async def test_one_schedule_runs_every_enabled_store(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, scheduler_enabled=True, scheduler_timezone="Europe/Warsaw")
    settings.ensure_directories()
    db = Database(settings.db_path)
    await db.initialize()
    stub = StubRunner()
    daily = StubDailyClaimer()
    current = settings
    scheduler = SchedulerService(
        settings=lambda: current,
        db=db,
        runner=stub,  # type: ignore[arg-type]
        daily_claimer=daily,  # type: ignore[arg-type]
    )
    assert scheduler.next_run_at is None

    await scheduler.start()
    try:
        assert scheduler.next_run_at is not None
        assert scheduler.next_run_at.hour == 9
        assert str(scheduler.next_run_at.tzinfo) == "Europe/Warsaw"

        await scheduler._run_scheduled()
        assert daily.starts == 1
        assert stub.calls == []

        await update_store(db, "gog", {"enabled": True})
        await update_store(db, "steam", {"enabled": True})
        await scheduler._run_scheduled()
        assert stub.calls == [(["steam", "gog"], "scheduled")]
        stub.busy = True
        await scheduler._run_scheduled()

        current = settings.model_copy(update={"claim_schedule": "15 6 * * *"})
        scheduler.sync()
        assert (scheduler.next_run_at.hour, scheduler.next_run_at.minute) == (6, 15)

        for off in ("", "definitely invalid"):
            current = settings.model_copy(update={"claim_schedule": off})
            scheduler.sync()
            assert scheduler.next_run_at is None
    finally:
        await scheduler.shutdown()
    assert not scheduler.running


async def test_disabled_scheduler_never_starts(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    scheduler = SchedulerService(
        settings=lambda: settings,
        db=Database(settings.db_path),
        runner=StubRunner(),  # type: ignore[arg-type]
        daily_claimer=StubDailyClaimer(),  # type: ignore[arg-type]
    )
    await scheduler.start()
    scheduler.sync()
    assert not scheduler.running
    assert scheduler.next_run_at is None
    await scheduler.shutdown()


@pytest.mark.parametrize("value", ["0 9 * * *", "*/30 * * * *", "0 9 * * mon-fri", "0 9 1 * */2"])
def test_parse_cron_accepts(value: str) -> None:
    parse_cron(value, "Europe/Warsaw")


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("0 9 * *", "five parts"),
        ("0 9 * * 1-5", "mon-fri"),
        ("0 25 * * *", "valid cron"),
        ("a b c d e", "valid cron"),
    ],
)
def test_parse_cron_rejects(value: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_cron(value)


async def test_schedule_api(harness: Harness) -> None:
    client = harness.client
    initial = await client.get("/api/schedule")
    assert initial.json() == {"cron": "0 9 * * *", "timezone": "UTC", "next_run_at": None}

    saved = await client.patch(
        "/api/schedule", json={"cron": " 0  */6 * * * ", "timezone": "Europe/Warsaw"}
    )
    assert saved.status_code == 200
    assert saved.json()["cron"] == "0 */6 * * *"
    assert (await client.get("/api/schedule")).json()["timezone"] == "Europe/Warsaw"

    for payload in ({"cron": "0 9 * * 1"}, {"timezone": "Mars/Base"}, {"timezone": ""}, {"x": 1}):
        assert (await client.patch("/api/schedule", json=payload)).status_code == 422
    assert (await client.get("/api/schedule")).json()["cron"] == "0 */6 * * *"

    off = await client.patch("/api/schedule", json={"cron": ""})
    assert off.json()["cron"] == ""
