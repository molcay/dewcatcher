from __future__ import annotations

import asyncio
from collections.abc import Iterable

from app.services.store_catalog import STORE_BY_ID


class StoreBusyError(RuntimeError):
    """A run or login session is already using the store."""


class StoreNotFoundError(LookupError):
    def __init__(self, store_id: str) -> None:
        self.store_id = store_id
        super().__init__(f"Store '{store_id}' was not found")


def _profiles(store_ids: Iterable[str]) -> set[str]:
    return {STORE_BY_ID[store_id].fgc_profile for store_id in store_ids}


class ProfileLocks:
    """Keeps two browsers off the same FGC profile.

    Some stores share one profile (Fab uses Epic's), so locks are per profile, not per store.
    Dewcatcher is intentionally single-instance: these locks are process-local.
    """

    def __init__(self) -> None:
        self._held: set[str] = set()
        self._released = asyncio.Event()

    def is_locked(self, store_id: str) -> bool:
        return not self._held.isdisjoint(_profiles([store_id]))

    def try_acquire(self, store_id: str) -> None:
        if self.is_locked(store_id):
            raise StoreBusyError(
                f"{STORE_BY_ID[store_id].display_name} is in use by a run or another login. "
                "Wait for it to finish or cancel it first."
            )
        self._held |= _profiles([store_id])

    async def acquire_all(self, store_ids: Iterable[str]) -> None:
        """Wait until every profile is free, then take them together."""
        wanted = _profiles(store_ids)
        while not self._held.isdisjoint(wanted):
            self._released.clear()
            await self._released.wait()
        self._held |= wanted

    def release(self, store_ids: Iterable[str]) -> None:
        self._held -= _profiles(store_ids)
        self._released.set()
