"""Twilio signs the public URL. The test host is not the URL that is checked."""

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse
from twilio.request_validator import RequestValidator

from voroute.config import settings
from voroute.main import app
from voroute.models import Order
from voroute.voflow import enqueue
from voroute.voline.signature import SIGNATURE_DETAIL

client = TestClient(app)

TOKEN = "twilio-auth-token-for-tests"
BASE = "https://calls.test"
JOB_ID = "00000000-0000-0000-0000-000000000001"
_VOICE = (
    f"/voice/twiml/{JOB_ID}",
    f"/voice/listen-result/{JOB_ID}",
    f"/voice/dtmf/{JOB_ID}",
    f"/voice/call-status/{JOB_ID}",
    f"/voice/stream-status/{JOB_ID}",
    f"/voice/amd-status/{JOB_ID}",
)


def _enable(monkeypatch: pytest.MonkeyPatch, token: str = TOKEN) -> None:
    monkeypatch.setattr(settings, "twilio_validate_signature", True)
    monkeypatch.setattr(settings, "twilio_auth_token", token)
    monkeypatch.setattr(settings, "public_base_url", BASE)


def _order() -> Order:
    return Order(
        order_id="ORD-SIGN",
        customer_name="Asha",
        phone="+919876543210",
        amount=499.0,
        cod=True,
    )


def _sign(url: str, params: dict[str, str]) -> str:
    return RequestValidator(TOKEN).compute_signature(url, params)


@pytest.mark.parametrize("path", _VOICE)
def test_missing_twilio_signature_is_403(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(monkeypatch)
    response = client.post(path, data={"CallSid": "CA_TEST", "CallStatus": "completed"})
    assert response.status_code == 403
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"detail": SIGNATURE_DETAIL}


@pytest.mark.parametrize("path", _VOICE)
def test_forged_twilio_signature_is_403(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(monkeypatch)
    response = client.post(
        path,
        data={"CallSid": "CA_TEST"},
        headers={"X-Twilio-Signature": "forged-signature"},
    )
    assert response.status_code == 403
    assert response.json() == {"detail": SIGNATURE_DETAIL}


def test_signed_public_url_reaches_the_twiml_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    monkeypatch.setattr(settings, "elevenlabs_api_key", "")
    monkeypatch.setattr(settings, "deepgram_api_key", "")
    job = enqueue(_order())
    params = {"AnsweredBy": "human", "CallSid": "CA_TEST"}
    url = f"{BASE}/voice/twiml/{job.job_id}"
    response = client.post(
        f"/voice/twiml/{job.job_id}",
        data=params,
        headers={"X-Twilio-Signature": _sign(url, params)},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")
    assert "Namaste Asha ji" in response.text


def test_signature_of_the_proxy_host_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    job = enqueue(_order())
    params = {"CallSid": "CA_TEST"}
    signed_as_proxy = RequestValidator(TOKEN).compute_signature(
        f"https://testserver/voice/call-status/{job.job_id}", params
    )
    response = client.post(
        f"/voice/call-status/{job.job_id}",
        data=params,
        headers={"X-Twilio-Signature": signed_as_proxy},
    )
    assert response.status_code == 403

    signed_as_public = _sign(f"{BASE}/voice/call-status/{job.job_id}", params)
    accepted = client.post(
        f"/voice/call-status/{job.job_id}",
        data=params,
        headers={"X-Twilio-Signature": signed_as_public},
    )
    assert accepted.status_code == 204


def test_blank_auth_token_rejects_every_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch, token="")
    url = f"{BASE}/voice/twiml/{JOB_ID}"
    response = client.post(
        f"/voice/twiml/{JOB_ID}",
        headers={"X-Twilio-Signature": _sign(url, {})},
    )
    assert response.status_code == 403


def test_unsigned_media_stream_is_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch)
    with pytest.raises(WebSocketDenialResponse) as denial:
        with client.websocket_connect(f"/voice/stream/{JOB_ID}"):
            pass
    assert denial.value.status_code == 403


def test_signed_media_stream_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch)
    monkeypatch.setattr(settings, "deepgram_api_key", "")
    job = enqueue(_order())
    url = f"wss://calls.test/voice/stream/{job.job_id}"
    signature = _sign(url, {})
    with client.websocket_connect(
        f"/voice/stream/{job.job_id}",
        headers={"X-Twilio-Signature": signature},
    ):
        pass


def test_media_stream_accepts_the_documented_trailing_slash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable(monkeypatch)
    monkeypatch.setattr(settings, "deepgram_api_key", "")
    job = enqueue(_order())
    url = f"wss://calls.test/voice/stream/{job.job_id}/"
    with client.websocket_connect(
        f"/voice/stream/{job.job_id}",
        headers={"X-Twilio-Signature": _sign(url, {})},
    ):
        pass
