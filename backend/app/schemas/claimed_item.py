from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class ClaimedItemOut(BaseModel):
    id: int
    store_id: str
    run_id: str | None
    title: str
    claimed_at: datetime
    notified_at: datetime | None
    raw_line: str | None


class ClaimedItemListResponse(BaseModel):
    items: list[ClaimedItemOut]
    total: int
    limit: int
    offset: int
