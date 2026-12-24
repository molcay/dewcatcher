from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status

from app.api.deps import DbDep, NotifierDep
from app.schemas.notification import (
    NotificationChannel,
    NotificationDeliveryListResponse,
    NotificationDeliveryStatus,
    NotificationEvent,
    NotificationStatusOut,
    NotificationTestOut,
)
from app.services.notifications import NotificationConfigurationError

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("/status", response_model=NotificationStatusOut)
async def read_notification_status(notifier: NotifierDep) -> dict[str, Any]:
    return notifier.status()


@router.get("/deliveries", response_model=NotificationDeliveryListResponse)
async def list_notification_deliveries(
    notifier: NotifierDep,
    event: Annotated[NotificationEvent | None, Query()] = None,
    channel: Annotated[NotificationChannel | None, Query()] = None,
    delivery_status: Annotated[NotificationDeliveryStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    return await notifier.list_deliveries(
        event=event,
        channel=channel,
        delivery_status=delivery_status,
        limit=limit,
        offset=offset,
    )


@router.post("/test", response_model=NotificationTestOut)
async def send_test_notification(
    notifier: NotifierDep,
    db: DbDep,
) -> dict[str, Any]:
    try:
        results = await notifier.send_test()
    except NotificationConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    delivery_ids = [result.delivery_id for result in results if result.delivery_id is not None]
    deliveries: list[dict[str, Any]] = []
    if delivery_ids:
        placeholders = ", ".join("?" for _ in delivery_ids)
        async with db.connect() as conn:
            cursor = await conn.execute(
                f"""
                SELECT id, event, channel, store_id, run_id, title, message,
                       status, error, created_at
                FROM notification_deliveries
                WHERE id IN ({placeholders})
                ORDER BY id
                """,
                delivery_ids,
            )
            deliveries = [dict(row) for row in await cursor.fetchall()]
            await cursor.close()
    else:
        deliveries = [
            {
                "id": 0,
                "event": "test",
                "channel": result.channel,
                "store_id": None,
                "run_id": None,
                "title": "Dewcatcher test notification",
                "message": "",
                "status": result.status,
                "error": result.error,
                "created_at": "1970-01-01T00:00:00.000Z",
            }
            for result in results
        ]

    sent = sum(1 for item in deliveries if item["status"] == "sent")
    return {
        "total": len(deliveries),
        "sent": sent,
        "failed": len(deliveries) - sent,
        "results": deliveries,
    }
