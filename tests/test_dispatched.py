"""A shipped order is not called again, and a late webhook cannot confirm it."""

import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from voroute.config import settings
from voroute.main import app
from voroute.store import dashboard_for, find_user_by_email
from voroute.voflow.dispatcher import (
    apply_call_ended,
    apply_digits,
    apply_listen_result,
    dispatch_due,
    get_job,
    note_speech,
)
from voroute.voflow.job import ConfirmationJob, JobStatus
from voroute.voline.provider import set_provider

IST = ZoneInfo("Asia/Kolkata")
_NIGHT = datetime(2026, 12, 16, 2, 0, tzinfo=IST)
_OPEN = datetime(2026, 12, 16, 9, 0, tzinfo=IST)
PASSWORD = "longpassword"


class _Dials:
    def __init__(self) -> None:
        self.sids: list[str] = []
        self.cancelled: list[str] = []

    def place_call(self, to: str, job: ConfirmationJob) -> str:
        sid = f"CA{len(self.sids) + 1}"
        self.sids.append(sid)
        return sid

    def cancel_call(self, call_sid: str) -> None:
        self.cancelled.append(call_sid)


def _client() -> TestClient:
    return TestClient(app, base_url="https://testserver")


def _csrf(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def _signup(client: TestClient, email: str, brand: str) -> str:
    created = client.post(
        "/signup",
        data={
            "brand_name": brand,
            "email": email,
            "password": PASSWORD,
            "csrf_token": _csrf(client.get("/signup").text),
        },
    )
    assert created.status_code == 200
    match = re.search(r'id="api-token" type="text" readonly value="([^"]+)"', created.text)
    assert match is not None
    return match.group(1)


def _order(order_id: str, phone: str = "+919876543210") -> dict[str, object]:
    return {
        "order_id": order_id,
        "customer_name": "Asha",
        "phone": phone,
        "amount": 499.0,
        "cod": True,
    }


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _freeze(monkeypatch: pytest.MonkeyPatch, moment: datetime) -> None:
    fixed = moment.astimezone(timezone.utc)

    def _clock(now: datetime | None = None) -> datetime:
        chosen = fixed if now is None else now
        if chosen.tzinfo is None:
            return chosen.replace(tzinfo=timezone.utc)
        return chosen.astimezone(timezone.utc)

    monkeypatch.setattr("voroute.voflow.dispatcher._clock", _clock)


def test_a_pending_order_is_not_dialed_after_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "calling_hours_start", 9)
    monkeypatch.setattr(settings, "calling_hours_end", 20)
    _freeze(monkeypatch, _NIGHT)
    dials = _Dials()
    set_provider(dials)
    client = _client()
    token = _signup(client, "night@shop.example", "Night")
    queued = client.post("/orders", json=_order("ORD-NIGHT"), headers=_auth(token))
    assert queued.status_code == 200
    assert dials.sids == []

    stopped = client.post("/orders/ORD-NIGHT/dispatched", headers=_auth(token))

    assert stopped.status_code == 200
    assert stopped.json() == {"status": "cancelled", "order_id": "ORD-NIGHT"}
    user = find_user_by_email("night@shop.example")
    assert user is not None
    board = dashboard_for(user.merchant_id)
    assert board.counts.cancelled == 1
    assert board.counts.confirmed == 0
    assert board.counts.declined == 0
    assert board.counts.unclear == 0
    job = get_job(board.orders[0].job_id or "")
    assert job is not None
    assert job.status is JobStatus.CANCELLED
    assert job.status is not JobStatus.CONFIRMED
    assert job.next_attempt_at is None
    dispatch_due(_OPEN)
    assert dials.sids == []
    assert dials.cancelled == []
    page = client.get("/app")
    assert page.status_code == 200
    assert "CANCELLED" in page.text
    assert 'data-count="confirmed">0<' in page.text
    assert 'data-count="cancelled">1<' in page.text


def test_a_scheduled_retry_is_cleared(monkeypatch: pytest.MonkeyPatch) -> None:
    dials = _Dials()
    set_provider(dials)
    client = _client()
    token = _signup(client, "retry@shop.example", "Retry")
    queued = client.post("/orders", json=_order("ORD-RETRY", "+919876543211"), headers=_auth(token))
    assert queued.status_code == 200
    assert dials.sids == ["CA1"]
    user = find_user_by_email("retry@shop.example")
    assert user is not None
    job_id = dashboard_for(user.merchant_id).orders[0].job_id
    assert job_id is not None
    stored = get_job(job_id)
    assert stored is not None
    apply_call_ended(job_id, "no-answer", stored.call_sid)
    waiting = get_job(job_id)
    assert waiting is not None
    assert waiting.status is JobStatus.PENDING
    assert waiting.next_attempt_at is not None

    stopped = client.post("/orders/ORD-RETRY/dispatched", headers=_auth(token))

    assert stopped.status_code == 200
    assert stopped.json() == {"status": "cancelled", "order_id": "ORD-RETRY"}
    cancelled = get_job(job_id)
    assert cancelled is not None
    assert cancelled.status is JobStatus.CANCELLED
    assert cancelled.next_attempt_at is None
    dispatch_due()
    assert dials.sids == ["CA1"]


def test_a_confirmed_order_is_left_alone() -> None:
    client = _client()
    token = _signup(client, "yes@shop.example", "Yes")
    queued = client.post("/orders", json=_order("ORD-YES", "+919876543212"), headers=_auth(token))
    assert queued.status_code == 200
    user = find_user_by_email("yes@shop.example")
    assert user is not None
    job_id = dashboard_for(user.merchant_id).orders[0].job_id
    assert job_id is not None
    note_speech(job_id, "CONFIRMED", "haan")
    apply_listen_result(job_id)
    assert get_job(job_id) is not None
    assert get_job(job_id).status is JobStatus.CONFIRMED  # type: ignore[union-attr]

    stopped = client.post("/orders/ORD-YES/dispatched", headers=_auth(token))

    assert stopped.status_code == 200
    assert stopped.json() == {"status": "already_final", "order_id": "ORD-YES"}
    assert get_job(job_id).status is JobStatus.CONFIRMED  # type: ignore[union-attr]


def test_another_merchants_order_is_not_found() -> None:
    owner_client = _client()
    other_client = _client()
    owner = _signup(owner_client, "owner@shop.example", "Owner")
    other = _signup(other_client, "other@shop.example", "Other")
    client = owner_client
    queued = client.post("/orders", json=_order("ORD-MINE", "+919876543213"), headers=_auth(owner))
    assert queued.status_code == 200

    stolen = client.post("/orders/ORD-MINE/dispatched", headers=_auth(other))
    missing = client.post("/orders/ORD-NO-SUCH/dispatched", headers=_auth(owner))

    assert stolen.status_code == 404
    assert stolen.json() == {"detail": "order not found"}
    assert missing.status_code == 404
    user = find_user_by_email("owner@shop.example")
    assert user is not None
    job_id = dashboard_for(user.merchant_id).orders[0].job_id
    assert job_id is not None
    assert get_job(job_id).status is JobStatus.CALLING  # type: ignore[union-attr]


def test_a_late_webhook_cannot_confirm_a_cancelled_job() -> None:
    dials = _Dials()
    set_provider(dials)
    client = _client()
    token = _signup(client, "late@shop.example", "Late")
    queued = client.post("/orders", json=_order("ORD-LATE", "+919876543214"), headers=_auth(token))
    assert queued.status_code == 200
    user = find_user_by_email("late@shop.example")
    assert user is not None
    job_id = dashboard_for(user.merchant_id).orders[0].job_id
    assert job_id is not None
    note_speech(job_id, "CONFIRMED", "haan")

    stopped = client.post("/orders/ORD-LATE/dispatched", headers=_auth(token))
    assert stopped.status_code == 200
    assert stopped.json()["status"] == "cancelled"
    assert dials.cancelled == ["CA1"]

    listen = client.post(f"/voice/listen-result/{job_id}")
    digits = client.post(f"/voice/dtmf/{job_id}", data={"Digits": "1"})
    ended = client.post(
        f"/voice/call-status/{job_id}",
        data={"CallStatus": "completed", "CallSid": "CA1"},
    )
    apply_digits(job_id, "1")
    apply_listen_result(job_id)

    assert listen.status_code == 200
    assert digits.status_code == 200
    assert ended.status_code == 204
    stored = get_job(job_id)
    assert stored is not None
    assert stored.status is JobStatus.CANCELLED
    assert stored.status is not JobStatus.CONFIRMED
