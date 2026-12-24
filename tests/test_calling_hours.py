"""Confirmation calls wait for 09:00–20:00 IST. A deferred job is never confirmed."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, update

from voroute.config import settings
from voroute.db import session_factory
from voroute.models import Order
from voroute.tables import JobRow, OrderRow
from voroute.voflow import enqueue
from voroute.voflow.dispatcher import dispatch_due, get_job
from voroute.voflow.job import ConfirmationJob, JobStatus
from voroute.voline.provider import set_provider

IST = ZoneInfo("Asia/Kolkata")
_NIGHT = datetime(2026, 12, 16, 2, 0, tzinfo=IST)
_OPEN = datetime(2026, 12, 16, 9, 0, tzinfo=IST)
_NOON = datetime(2026, 12, 16, 12, 0, tzinfo=IST)
_DUE = datetime(2026, 12, 16, 21, 0, tzinfo=IST)
_NEXT_OPEN = datetime(2026, 12, 17, 9, 0, tzinfo=IST)


class _Dials:
    def __init__(self) -> None:
        self.sids: list[str] = []

    def place_call(self, to: str, job: ConfirmationJob) -> str:
        sid = f"CA{len(self.sids) + 1}"
        self.sids.append(sid)
        return sid


def test_default_calling_window_opens_at_nine_ist() -> None:
    from voroute.config import Settings

    assert Settings.model_fields["calling_hours_start"].default == 9
    assert Settings.model_fields["calling_hours_end"].default == 20
    assert Settings.model_fields["calling_tz"].default == "Asia/Kolkata"


def _hours(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "calling_hours_start", 9)
    monkeypatch.setattr(settings, "calling_hours_end", 20)
    monkeypatch.setattr(settings, "calling_tz", "Asia/Kolkata")


def _freeze(monkeypatch: pytest.MonkeyPatch, moment: datetime) -> None:
    fixed = moment.astimezone(timezone.utc)

    def _clock(now: datetime | None = None) -> datetime:
        chosen = fixed if now is None else now
        if chosen.tzinfo is None:
            return chosen.replace(tzinfo=timezone.utc)
        return chosen.astimezone(timezone.utc)

    monkeypatch.setattr("voroute.voflow.dispatcher._clock", _clock)


def _order(order_id: str) -> Order:
    return Order(
        order_id=order_id,
        customer_name="Asha",
        phone="+919876543210",
        amount=499.0,
        cod=True,
    )


def _stamp_ordered(job_id: str, when: datetime) -> None:
    session = session_factory()()
    order_id = session.scalar(select(JobRow.order_id).where(JobRow.id == job_id))
    session.execute(
        update(OrderRow).where(OrderRow.id == order_id).values(created_at=when)
    )
    session.commit()
    session.close()


def test_an_order_at_2am_waits_until_9am(monkeypatch: pytest.MonkeyPatch) -> None:
    _hours(monkeypatch)
    _freeze(monkeypatch, _NIGHT)
    dials = _Dials()
    set_provider(dials)

    job = enqueue(_order("ORD-NIGHT"))
    _stamp_ordered(job.job_id, _NIGHT)
    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.status is JobStatus.PENDING
    assert stored.status is not JobStatus.CONFIRMED
    assert stored.attempt_count == 0
    assert stored.next_attempt_at is not None
    assert stored.next_attempt_at.astimezone(IST) == _OPEN
    assert dials.sids == []

    dispatch_due(_OPEN - timedelta(minutes=1))
    waiting = get_job(job.job_id)
    assert waiting is not None
    assert waiting.status is JobStatus.PENDING
    assert dials.sids == []

    dispatch_due(_OPEN)
    calling = get_job(job.job_id)
    assert calling is not None
    assert calling.status is JobStatus.CALLING
    assert calling.status is not JobStatus.CONFIRMED
    assert dials.sids == ["CA1"]


def test_an_order_at_noon_dials_immediately(monkeypatch: pytest.MonkeyPatch) -> None:
    _hours(monkeypatch)
    _freeze(monkeypatch, _NOON)
    dials = _Dials()
    set_provider(dials)

    job = enqueue(_order("ORD-NOON"))

    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.status is JobStatus.CALLING
    assert stored.status is not JobStatus.CONFIRMED
    assert stored.next_attempt_at is None
    assert dials.sids == ["CA1"]


def test_a_retry_due_at_21_defers_to_9(monkeypatch: pytest.MonkeyPatch) -> None:
    _hours(monkeypatch)
    _freeze(monkeypatch, _NOON)
    dials = _Dials()
    set_provider(dials)
    job = enqueue(_order("ORD-LATE"))
    _stamp_ordered(job.job_id, datetime(2026, 12, 16, 19, 0, tzinfo=IST))

    session = session_factory()()
    session.execute(
        update(JobRow)
        .where(JobRow.id == job.job_id)
        .values(
            status=JobStatus.PENDING.value,
            attempt_count=1,
            call_sid=None,
            next_attempt_at=_DUE.astimezone(timezone.utc),
        )
    )
    session.commit()
    session.close()

    dispatch_due(_DUE)

    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.status is JobStatus.PENDING
    assert stored.status is not JobStatus.CONFIRMED
    assert stored.attempt_count == 1
    assert stored.next_attempt_at is not None
    assert stored.next_attempt_at.astimezone(IST) == _NEXT_OPEN
    assert dials.sids == ["CA1"]
