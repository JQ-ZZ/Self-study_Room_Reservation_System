from __future__ import annotations

import logging
import threading
from datetime import timedelta

from sqlalchemy import or_, update

from .common_events import deliver
from .db import utcnow
from .m1_client import M1Error
from .models import (
    PENDING_STATUSES,
    Application,
    ApplicationStatus,
    ApprovalAction,
    ApprovalRecord,
    SyncAction,
    SyncRecord,
    SyncStatus,
)

logger = logging.getLogger("m2.worker")

# 单轮超时撤销的上限：积压时逐轮消化，避免一次性把整表读进内存。
EXPIRE_BATCH = 200

# 同步记录的租约时长。远大于 M1 单次调用超时（默认 3 秒），
# 保证正常处理期间不会被别的 worker 重复抢占；进程崩在调用途中，租约到期自动恢复。
SYNC_LEASE_SECONDS = 60


def _expire_pending(session_factory, now) -> int:
    with session_factory() as db:
        apps = (
            db.query(Application)
            .filter(Application.status.in_(PENDING_STATUSES), Application.expires_at <= now)
            .order_by(Application.expires_at.asc())
            .limit(EXPIRE_BATCH)
            .all()
        )
        for app in apps:
            app.status = ApplicationStatus.EXPIRED.value
            app.decided_at = now
            app.reject_reason = "审批超时，系统自动撤销"
            db.add(
                ApprovalRecord(
                    application_id=app.id,
                    level=0,
                    approver_id="system",
                    approver_name="系统定时任务",
                    action=ApprovalAction.EXPIRE.value,
                    comment="待审批超过时限，自动撤销",
                )
            )
            logger.info("application %s expired", app.id)
        db.commit()
        return len(apps)


def _due_sync_records(session_factory, now) -> list[int]:
    with session_factory() as db:
        recs = (
            db.query(SyncRecord.id)
            .filter(
                SyncRecord.status.in_([SyncStatus.PENDING.value, SyncStatus.FAILED.value]),
                or_(SyncRecord.next_retry_at.is_(None), SyncRecord.next_retry_at <= now),
            )
            .order_by(SyncRecord.id.asc())
            .limit(50)
            .all()
        )
        return [r[0] for r in recs]


def _claim(rec_id: int, session_factory, now) -> dict | None:
    """条件 UPDATE 抢占一条待处理记录，返回处理快照；抢不到返回 None。

    租约借用 next_retry_at：抢占后推后 SYNC_LEASE_SECONDS，期间其他 worker
    （包括其他进程/副本）不会再选中同一条记录。抢占本身是一个极短的写事务。
    """
    with session_factory() as db:
        claimed = db.execute(
            update(SyncRecord)
            .where(
                SyncRecord.id == rec_id,
                SyncRecord.status.in_([SyncStatus.PENDING.value, SyncStatus.FAILED.value]),
                or_(SyncRecord.next_retry_at.is_(None), SyncRecord.next_retry_at <= now),
            )
            .values(next_retry_at=now + timedelta(seconds=SYNC_LEASE_SECONDS))
            .execution_options(synchronize_session=False)
        ).rowcount
        if claimed != 1:
            db.rollback()
            return None
        rec = db.get(SyncRecord, rec_id)
        app = db.get(Application, rec.application_id)
        if app is None:
            rec.status = SyncStatus.SKIPPED.value
            rec.last_error = "关联申请不存在"
            rec.next_retry_at = None
            db.commit()
            return None
        if rec.action == SyncAction.OCCUPY.value and app.status != ApplicationStatus.APPROVED.value:
            rec.status = SyncStatus.SKIPPED.value
            rec.last_error = "申请不再有效，禁止重新占用"
            rec.next_retry_at = None
            db.commit()
            return None
        snapshot = {
            "action": rec.action,
            "attempts": rec.attempts,
            "application_id": app.id,
            "room_id": app.room_id,
            "start_time": app.start_time,
            "end_time": app.end_time,
            "purpose": app.purpose,
        }
        db.commit()
        return snapshot


def _mark(rec_id: int, session_factory, *, status: str, last_error: str | None,
          next_retry_at, attempts_delta: int = 0) -> None:
    """把一次处理的结果写回记录；独立短事务，与网络调用互不重叠。"""
    with session_factory() as db:
        rec = db.get(SyncRecord, rec_id)
        if rec is None:
            return
        rec.status = status
        rec.last_error = last_error
        rec.next_retry_at = next_retry_at
        if attempts_delta:
            rec.attempts += attempts_delta
        db.commit()


def _process_one(rec_id: int, session_factory, settings, m1) -> str | None:
    """返回 SUCCEEDED / FAILED / None(跳过)。

    事务边界：抢占与写回各是一个短事务，M1 调用发生在两者之间、不持有写锁。
    否则一轮最多 50 条记录 × 3 秒超时会连续占锁上百秒，其他请求只能排队。
    """
    snapshot = _claim(rec_id, session_factory, utcnow())
    if snapshot is None:
        return None
    try:
        if snapshot["action"] == SyncAction.OCCUPY.value:
            m1.occupy(
                application_id=snapshot["application_id"],
                room_id=snapshot["room_id"],
                start=snapshot["start_time"],
                end=snapshot["end_time"],
                reason=snapshot["purpose"],
            )
        else:
            m1.release(snapshot["application_id"])
    except M1Error as exc:
        attempts = snapshot["attempts"] + 1
        if not exc.retryable:
            # 4xx、释放后复用编号、占用未生效等：重试不会改变结果，直接暴露给运维。
            _mark(
                rec_id, session_factory,
                status=SyncStatus.DEAD.value, last_error=str(exc)[:500],
                next_retry_at=None, attempts_delta=1,
            )
            logger.error("sync %s permanent failure: %s", rec_id, exc)
            return "FAILED"
        if attempts >= settings.sync_max_attempts:
            _mark(
                rec_id, session_factory,
                status=SyncStatus.DEAD.value, last_error=str(exc)[:500],
                next_retry_at=None, attempts_delta=1,
            )
        else:
            _mark(
                rec_id, session_factory,
                status=SyncStatus.FAILED.value, last_error=str(exc)[:500],
                next_retry_at=utcnow() + timedelta(seconds=min(2 ** attempts, 60)),
                attempts_delta=1,
            )
        logger.warning("sync %s failed (attempt %s): %s", rec_id, attempts, exc)
        return "FAILED"
    _mark(rec_id, session_factory, status=SyncStatus.SUCCEEDED.value, last_error=None, next_retry_at=None)
    logger.info("sync %s succeeded (%s %s)", rec_id, snapshot["action"], snapshot["application_id"])
    return "SUCCEEDED"


def run_sweep(session_factory, settings, m1, lock: threading.Lock | None = None) -> dict:
    """执行一轮：超时撤销 + outbox 重试。返回统计，供演示页手动触发。

    lock 只用于避免同一进程内两轮扫描重叠（定时线程与手动触发）；跨进程/副本的
    互斥由 _claim 的条件 UPDATE 保证，不依赖进程内锁。
    """
    if lock is not None and not lock.acquire(blocking=False):
        return {"expired": 0, "sync_attempted": 0, "sync_succeeded": 0, "sync_failed": 0, "skipped": True}
    try:
        now = utcnow()
        expired = _expire_pending(session_factory, now)
        attempted = succeeded = failed = 0
        for rec_id in _due_sync_records(session_factory, now):
            result = _process_one(rec_id, session_factory, settings, m1)
            if result is None:
                continue
            attempted += 1
            if result == "SUCCEEDED":
                succeeded += 1
            else:
                failed += 1
        deliver(session_factory, settings)
        return {
            "expired": expired,
            "sync_attempted": attempted,
            "sync_succeeded": succeeded,
            "sync_failed": failed,
        }
    finally:
        if lock is not None:
            lock.release()


class Sweeper:
    def __init__(self, session_factory, settings, m1, lock):
        self.session_factory = session_factory
        self.settings = settings
        self.m1 = m1
        self.lock = lock
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="m2-sweeper", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=3)

    def _loop(self) -> None:
        # 启动后先跑一轮，再按间隔执行
        while not self._stop.is_set():
            try:
                result = run_sweep(self.session_factory, self.settings, self.m1, self.lock)
                if any(result.get(k) for k in ("expired", "sync_attempted")):
                    logger.info("sweep result: %s", result)
            except Exception:  # 定时任务不能因单次异常退出
                logger.exception("sweeper iteration failed")
            self._stop.wait(self.settings.sync_interval_seconds)
