from __future__ import annotations

import asyncio

import pytest

from app.services.locks import ProfileLocks, StoreBusyError


async def test_stores_with_the_same_profile_lock_each_other() -> None:
    locks = ProfileLocks()
    locks.try_acquire("epic")
    assert locks.is_locked("epic")
    assert locks.is_locked("fab")
    assert not locks.is_locked("steam")

    with pytest.raises(StoreBusyError, match="Fab"):
        locks.try_acquire("fab")

    locks.try_acquire("steam")
    locks.release(["epic"])
    assert not locks.is_locked("fab")
    assert locks.is_locked("steam")


async def test_acquire_all_waits_for_every_profile_without_holding_any() -> None:
    locks = ProfileLocks()
    locks.try_acquire("epic")
    locks.try_acquire("gog")
    waiting = asyncio.create_task(locks.acquire_all(["steam", "fab", "gog"]))
    await asyncio.sleep(0)

    locks.release(["epic"])
    await asyncio.sleep(0)
    assert not waiting.done()
    # Nothing is reserved while waiting, so an unrelated login can still start.
    assert not locks.is_locked("steam")

    locks.release(["gog"])
    await asyncio.wait_for(waiting, 1)
    assert all(locks.is_locked(store) for store in ("steam", "epic", "fab", "gog"))
