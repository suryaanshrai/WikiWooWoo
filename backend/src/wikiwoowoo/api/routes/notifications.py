"""Route that confirms a notification was seen in the browser."""

from __future__ import annotations

import uuid

from fastapi import APIRouter

from wikiwoowoo.api.deps import SessionCtxDep, StateDep
from wikiwoowoo.api.run_schemas import NotificationAckResponse
from wikiwoowoo.core.metrics import wk_notifications_total
from wikiwoowoo.db.repos import notifications as notif_repo

router = APIRouter(prefix="/v1/notifications", tags=["notifications"])


@router.post("/{notification_id}/ack", response_model=NotificationAckResponse)
async def ack_notification(
    notification_id: uuid.UUID,
    ctx: SessionCtxDep,
    state: StateDep,
) -> NotificationAckResponse:
    """Mark a notification as seen in the browser, so no email follows."""
    async with state.pools.app_pool.connection() as conn:
        row = await notif_repo.ack_notification(conn, ctx, notification_id)
        await conn.commit()

    if row["status"] == "delivered_browser":
        wk_notifications_total.labels(outcome="delivered_browser").inc()
    return NotificationAckResponse(**row)
