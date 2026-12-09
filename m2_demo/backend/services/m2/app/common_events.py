"""公共通知/审计 outbox：本地事务落库，远程失败保持待发送。"""
from __future__ import annotations

import json
from datetime import timedelta

import httpx
from sqlalchemy import event, insert, select

from .db import utcnow
from .models import Application, ApprovalRecord, CommonEvent


@event.listens_for(ApprovalRecord, "after_insert")
def approval_event(mapper, connection, record):
    application = connection.execute(
        select(Application.__table__).where(Application.id == record.application_id)
    ).mappings().one()
    event_id = f"approval-{record.id}"
    detail = record.comment or record.action
    connection.execute(insert(CommonEvent), [
        {"kind": "audit", "payload": json.dumps({"event_id": event_id, "actor": record.approver_id,
            "action": "application_" + record.action.lower(), "target": record.application_id, "detail": detail})},
        {"kind": "notifications", "payload": json.dumps({"event_id": event_id,
            "user_id": application["applicant_id"], "text": f"教室申请 {record.application_id[:8]}：{detail}"})},
    ])


def deliver(session_factory, settings):
    if not settings.common_base_url:
        return
    with session_factory() as db:
        rows = db.scalars(select(CommonEvent).where(CommonEvent.delivered.is_(False),
            CommonEvent.next_run <= utcnow()).order_by(CommonEvent.id).limit(50)).all()
    with httpx.Client(base_url=settings.common_base_url, timeout=5, trust_env=False,
                      headers={"X-Service-Token": settings.common_service_token}) as client:
        for row in rows:
            error = ""
            try:
                response = client.post("/api/integrations/" + row.kind, json=json.loads(row.payload))
                response.raise_for_status()
            except (httpx.HTTPError, ValueError):
                error = "公共事件投递失败，等待重试"
            with session_factory.begin() as db:
                current = db.get(CommonEvent, row.id)
                current.attempts += 1
                current.last_error = error
                current.delivered = not error
                current.next_run = utcnow() + timedelta(seconds=min(60, 2 ** min(current.attempts, 6)))
