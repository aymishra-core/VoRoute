import asyncio
import base64
import json
import logging
import xml.etree.ElementTree as ET
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from voroute.config import settings
from voroute.main import app
from voroute.models import Order
from voroute.voflow import ConfirmationJob, JobStatus, enqueue
from voroute.store import outcome_count
from voroute.voflow.dispatcher import apply_listen_result, get_job, note_speech
from voroute.voline import listen, speech
from voroute.voline.provider import TwilioProvider, set_provider

client = TestClient(app)


class _MemoryAudio:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put(self, key: str, body: bytes) -> None:
        self.objects[key] = body

    def exists(self, key: str) -> bool:
        return key in self.objects

    def signed_url(self, key: str) -> str:
        return f"https://signed.test/{key}?X-Amz-Expires=900"


def _order() -> Order:
    return Order(
        order_id="ORD-1001",
        customer_name="Asha",
        phone="+919876543210",
        amount=499.0,
        cod=True,
    )


def test_twilio_client_is_lazy(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[object] = []

    class FakeClient:
        def __init__(self, *args: object) -> None:
            created.append(args)

    monkeypatch.setattr("twilio.rest.Client", FakeClient)
    TwilioProvider()

    assert created == []


def test_place_call_builds_twilio_params(monkeypatch: pytest.MonkeyPatch) -> None:
    twilio = MagicMock()
    twilio.calls.create.return_value.sid = "CA123"
    monkeypatch.setattr(settings, "twilio_from_number", "+15550001111")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test/")
    job = ConfirmationJob.from_order(_order())

    call_id = TwilioProvider(client=twilio).place_call(job.phone, job)

    assert call_id == "CA123"
    twilio.calls.create.assert_called_once_with(
        to="+919876543210",
        from_="+15550001111",
        url=f"https://calls.test/voice/twiml/{job.job_id}",
        status_callback=f"https://calls.test/voice/call-status/{job.job_id}",
        status_callback_method="POST",
        status_callback_event=["completed"],
        machine_detection="Enable",
        async_amd="true",
        async_amd_status_callback=f"https://calls.test/voice/amd-status/{job.job_id}",
        async_amd_status_callback_method="POST",
        machine_detection_timeout=30,
        machine_detection_speech_threshold=6000,
        machine_detection_speech_end_threshold=1200,
        machine_detection_silence_timeout=8000,
    )


def test_place_call_uses_conservative_amd_thresholds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    twilio = MagicMock()
    twilio.calls.create.return_value.sid = "CA123"
    monkeypatch.setattr(settings, "twilio_from_number", "+15550001111")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    job = ConfirmationJob.from_order(_order())

    TwilioProvider(client=twilio).place_call(job.phone, job)

    kwargs = twilio.calls.create.call_args.kwargs
    assert kwargs["async_amd"] == "true"
    assert kwargs["machine_detection"] == "Enable"
    # Above Twilio's 2400 ms default, so a short human greeting is not a machine.
    assert kwargs["machine_detection_speech_threshold"] == 6000
    assert kwargs["machine_detection_speech_threshold"] > 2400
    assert kwargs["machine_detection_timeout"] == 30
    assert kwargs["machine_detection_speech_end_threshold"] == 1200
    assert kwargs["machine_detection_silence_timeout"] == 8000


def test_enqueue_moves_job_from_pending_to_calling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    twilio = MagicMock()
    twilio.calls.create.return_value.sid = "CA456"
    monkeypatch.setattr(settings, "twilio_from_number", "+15550001111")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    statuses: list[JobStatus] = []

    def create(**kwargs: object) -> MagicMock:
        found = get_job(str(kwargs["url"]).rsplit("/", 1)[-1])
        assert found is not None
        statuses.append(found.status)
        return twilio.calls.create.return_value

    twilio.calls.create.side_effect = create
    set_provider(TwilioProvider(client=twilio))

    job = enqueue(_order())

    assert statuses == [JobStatus.PENDING]
    assert job.status is JobStatus.CALLING
    twilio.calls.create.assert_called_once_with(
        to="+919876543210",
        from_="+15550001111",
        url=f"https://calls.test/voice/twiml/{job.job_id}",
        status_callback=f"https://calls.test/voice/call-status/{job.job_id}",
        status_callback_method="POST",
        status_callback_event=["completed"],
        machine_detection="Enable",
        async_amd="true",
        async_amd_status_callback=f"https://calls.test/voice/amd-status/{job.job_id}",
        async_amd_status_callback_method="POST",
        machine_detection_timeout=30,
        machine_detection_speech_threshold=6000,
        machine_detection_speech_end_threshold=1200,
        machine_detection_silence_timeout=8000,
    )


def _listen_tail(root: ET.Element, job_id: str) -> None:
    connect = root.find("Connect")
    assert connect is not None
    stream = connect.find("Stream")
    assert stream is not None
    assert stream.attrib["url"] == f"wss://calls.test/voice/stream/{job_id}"
    assert stream.attrib["track"] == "inbound_track"
    assert (
        stream.attrib["statusCallback"]
        == f"https://calls.test/voice/stream-status/{job_id}"
    )
    redirect = root.find("Redirect")
    assert redirect is not None
    assert redirect.attrib["method"] == "POST"
    assert redirect.text == f"https://calls.test/voice/listen-result/{job_id}"
    assert root.find("Hangup") is None
    assert root.find("Gather") is None


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_twiml_endpoint_speaks_the_hinglish_script(
    method: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "")
    monkeypatch.setattr(settings, "deepgram_api_key", "dg-test")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    job = enqueue(_order())

    response = client.request(method, f"/voice/twiml/{job.job_id}")

    assert response.status_code == 200
    assert "xml" in response.headers["content-type"]
    root = ET.fromstring(response.text)
    say = root.find("Say")
    assert say is not None
    assert say.attrib["voice"] == "Polly.Aditi"
    assert say.attrib["language"] == "hi-IN"
    assert say.text == job.script
    assert "Namaste Asha ji" in response.text
    assert "499 rupaye" in response.text
    assert "₹" not in response.text
    assert root.find("Play") is None
    _listen_tail(root, job.job_id)


def test_twiml_plays_elevenlabs_audio(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "test-key")
    monkeypatch.setattr(settings, "elevenlabs_voice_id", "0h0djH5IqUoVaa1Pnuq7")
    monkeypatch.setattr(settings, "deepgram_api_key", "dg-test")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    store = _MemoryAudio()
    monkeypatch.setattr(speech, "_store", store)

    def fake_post(url: str, **kwargs: object) -> MagicMock:
        assert url.endswith("/0h0djH5IqUoVaa1Pnuq7")
        headers = kwargs["headers"]
        body = kwargs["json"]
        assert headers["xi-api-key"] == "test-key"
        assert body["model_id"] == "eleven_flash_v2_5"
        assert body["voice_settings"] == {
            "stability": 0.85,
            "similarity_boost": 0.90,
            "style": 0.0,
            "use_speaker_boost": True,
            "speed": 0.9,
        }
        assert "Namaste Asha ji" in body["text"]
        assert '<break time="0.4s"/>' in body["text"]
        assert '<break time="0.55s"/>' in body["text"]
        response = MagicMock()
        response.status_code = 200
        response.content = b"ID3fake-mp3"
        return response

    monkeypatch.setattr(speech.httpx, "post", fake_post)
    job = enqueue(_order())

    response = client.post(f"/voice/twiml/{job.job_id}")

    assert response.status_code == 200
    root = ET.fromstring(response.text)
    play = root.find("Play")
    assert play is not None
    assert play.text == store.signed_url(f"audio/{job.job_id}.mp3")
    assert not play.text.startswith("https://calls.test/audio/")
    assert root.find("Say") is None
    _listen_tail(root, job.job_id)
    audio = client.get(f"/audio/{job.job_id}.mp3", follow_redirects=False)
    assert audio.status_code == 302
    assert audio.headers["location"] == play.text


def test_twiml_falls_back_to_say_when_elevenlabs_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "test-key")
    monkeypatch.setattr(settings, "deepgram_api_key", "dg-test")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")

    def fake_post(*args: object, **kwargs: object) -> MagicMock:
        response = MagicMock()
        response.status_code = 401
        response.content = b""
        return response

    monkeypatch.setattr(speech.httpx, "post", fake_post)
    job = enqueue(_order())

    response = client.get(f"/voice/twiml/{job.job_id}")

    assert response.status_code == 200
    root = ET.fromstring(response.text)
    say = root.find("Say")
    assert say is not None
    assert say.attrib["voice"] == "Polly.Aditi"
    assert say.attrib["language"] == "hi-IN"
    assert say.text == job.script
    assert root.find("Play") is None
    _listen_tail(root, job.job_id)


def test_missing_deepgram_key_skips_stream_and_offers_keypad(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "")
    monkeypatch.setattr(settings, "deepgram_api_key", "")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    job = enqueue(_order())

    response = client.post(f"/voice/twiml/{job.job_id}")

    assert response.status_code == 200
    root = ET.fromstring(response.text)
    assert root.find("Say") is not None
    assert root.find("Connect") is None
    assert root.find("Hangup") is None
    gather = root.find("Gather")
    assert gather is not None
    assert gather.attrib["input"] == "dtmf"
    assert gather.attrib["numDigits"] == "1"
    assert gather.attrib["action"] == f"https://calls.test/voice/dtmf/{job.job_id}"
    prompt = gather.find("Say")
    assert prompt is not None
    assert prompt.text == "Maaf kijiye, aapki baat theek se sunai nahin di. Koi baat nahin — aap number se bata sakte hain. Confirm karne ke liye ek dabaiye, aur cancel karne ke liye do dabaiye."
    assert prompt.attrib["voice"] == "Polly.Aditi"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"AnsweredBy": "human", "CallSid": "CA_TEST"},
        {"AnsweredBy": "unknown", "CallSid": "CA_TEST"},
    ],
)
def test_a_human_or_absent_amd_result_plays_the_greeting(
    payload: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "")
    monkeypatch.setattr(settings, "deepgram_api_key", "dg-test")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    job = enqueue(_order())

    response = client.post(f"/voice/twiml/{job.job_id}", data=payload)

    assert response.status_code == 200
    root = ET.fromstring(response.text)
    say = root.find("Say")
    assert say is not None
    assert say.text == job.script
    assert root.find("Hangup") is None
    _listen_tail(root, job.job_id)
    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.status is JobStatus.CALLING
    assert stored.status is not JobStatus.CONFIRMED


def test_unknown_amd_callback_leaves_the_call_in_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    updated: list[str] = []

    def fake_update(call_sid: str, twiml: str) -> None:
        updated.append(call_sid)

    monkeypatch.setattr("voroute.voline.twiml.update_call_twiml", fake_update)
    job = enqueue(_order())

    response = client.post(
        f"/voice/amd-status/{job.job_id}",
        data={"AnsweredBy": "unknown", "CallSid": "CA_TEST"},
    )

    assert response.status_code == 204
    assert updated == []
    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.status is JobStatus.CALLING
    assert stored.status is not JobStatus.CONFIRMED
    assert stored.next_attempt_at is None


@pytest.mark.parametrize(
    "answered_by",
    ["machine_start", "machine_end_beep", "machine_end_silence", "machine_end_other", "fax"],
)
def test_a_confirmed_machine_hangs_up_and_schedules_a_retry(
    answered_by: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "test-key")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    hung_up: list[str] = []

    def fake_update(call_sid: str, twiml: str) -> None:
        hung_up.append(twiml)

    def fail_synthesis(*_args: object, **_kwargs: object) -> MagicMock:
        raise AssertionError("a machine callback must not synthesize audio")

    monkeypatch.setattr("voroute.voline.twiml.update_call_twiml", fake_update)
    monkeypatch.setattr(speech.httpx, "post", fail_synthesis)
    job = enqueue(_order())

    response = client.post(
        f"/voice/amd-status/{job.job_id}",
        data={"AnsweredBy": answered_by, "CallSid": "CA_TEST"},
    )

    assert response.status_code == 204
    assert len(hung_up) == 1
    hangup = ET.fromstring(hung_up[0])
    assert hangup.find("Hangup") is not None
    assert hangup.find("Play") is None
    assert hangup.find("Say") is None
    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.status is JobStatus.PENDING
    assert stored.attempt_count == 1
    assert stored.next_attempt_at is not None
    assert stored.status is not JobStatus.CONFIRMED
    completed = client.post(
        f"/voice/call-status/{job.job_id}",
        data={"CallStatus": "completed", "CallSid": "CA_TEST"},
    )
    assert completed.status_code == 204
    after = get_job(job.job_id)
    assert after is not None
    assert after.status is JobStatus.PENDING
    assert after.status is not JobStatus.CONFIRMED


def test_a_machine_answer_settles_unclear_when_retries_are_used_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import update

    from voroute.db import session_factory
    from voroute.tables import JobRow

    monkeypatch.setattr(settings, "elevenlabs_api_key", "")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    monkeypatch.setattr(
        "voroute.voline.twiml.update_call_twiml", lambda *_args, **_kwargs: None
    )
    job = enqueue(_order())
    session = session_factory()()
    session.execute(
        update(JobRow).where(JobRow.id == job.job_id).values(attempt_count=2)
    )
    session.commit()
    session.close()

    response = client.post(
        f"/voice/amd-status/{job.job_id}",
        data={"AnsweredBy": "machine_end_beep", "CallSid": "CA_TEST"},
    )

    assert response.status_code == 204
    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.status is JobStatus.UNCLEAR
    assert stored.status is not JobStatus.CONFIRMED
    assert stored.next_attempt_at is None


def test_listen_result_records_speech_and_hangs_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    job = enqueue(_order())
    note_speech(job.job_id, "CONFIRMED", "haan ji")

    response = client.post(f"/voice/listen-result/{job.job_id}")

    assert response.status_code == 200
    root = ET.fromstring(response.text)
    say = root.find("Say")
    assert say is not None
    assert say.text == "Dhanyavaad Asha ji. Aapka order confirm ho gaya hai. Jald hi aapko mil jayega."
    assert say.attrib["voice"] == "Polly.Aditi"
    assert root.find("Hangup") is not None
    assert root.find("Gather") is None
    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.status is JobStatus.CONFIRMED
    assert stored.capture_path == "speech"
    again = client.post(f"/voice/listen-result/{job.job_id}")
    assert ET.fromstring(again.text).find("Hangup") is not None
    assert get_job(job.job_id).status is JobStatus.CONFIRMED
    assert outcome_count(job.job_id) == 1


def test_confirmed_close_plays_a_separate_elevenlabs_clip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "test-key")
    monkeypatch.setattr(settings, "elevenlabs_voice_id", "0h0djH5IqUoVaa1Pnuq7")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    store = _MemoryAudio()
    monkeypatch.setattr(speech, "_store", store)

    def fake_post(url: str, **kwargs: object) -> MagicMock:
        assert url.endswith("/0h0djH5IqUoVaa1Pnuq7")
        body = kwargs["json"]
        assert body["model_id"] == "eleven_flash_v2_5"
        assert body["text"] == (
            "Dhanyavaad Asha ji. <break time=\"0.4s\"/> Aapka order confirm ho gaya hai. <break time=\"0.4s\"/> Jald hi aapko mil jayega."
        )
        response = MagicMock()
        response.status_code = 200
        response.content = b"ID3close"
        return response

    monkeypatch.setattr(speech.httpx, "post", fake_post)
    job = enqueue(_order())
    note_speech(job.job_id, "CONFIRMED", "haan")

    response = client.post(f"/voice/listen-result/{job.job_id}")

    root = ET.fromstring(response.text)
    play = root.find("Play")
    assert play is not None
    assert play.text == store.signed_url(f"audio/{job.job_id}-close.mp3")
    assert not play.text.startswith("https://calls.test/audio/")
    assert root.find("Say") is None
    assert root.find("Hangup") is not None
    audio = client.get(f"/audio/{job.job_id}/close.mp3", follow_redirects=False)
    assert audio.status_code == 302
    assert audio.headers["location"] == play.text
    assert f"audio/{job.job_id}.mp3" not in store.objects
    missing = client.get(f"/audio/{job.job_id}.mp3", follow_redirects=False)
    assert missing.status_code == 404


def test_listen_result_offers_keypad_when_speech_is_unclear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    job = enqueue(_order())
    note_speech(job.job_id, "UNCLEAR", "theek hai")

    response = client.post(f"/voice/listen-result/{job.job_id}")

    assert response.status_code == 200
    root = ET.fromstring(response.text)
    gather = root.find("Gather")
    assert gather is not None
    assert gather.find("Say").text == "Maaf kijiye, aapki baat theek se sunai nahin di. Koi baat nahin — aap number se bata sakte hain. Confirm karne ke liye ek dabaiye, aur cancel karne ke liye do dabaiye."
    assert root.find("Hangup") is None
    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.status is JobStatus.CALLING
    assert stored.capture_path == ""


@pytest.mark.parametrize(
    ("digits", "status", "path", "line"),
    [
        (
            "1",
            JobStatus.CONFIRMED,
            "keypad",
            "Dhanyavaad Asha ji. Aapka order confirm ho gaya hai. Jald hi aapko mil jayega.",
        ),
        (
            "2",
            JobStatus.DECLINED,
            "keypad",
            "Theek hai Asha ji. Aapka order cancel kar diya gaya hai. Dhanyavaad.",
        ),
        (
            "9",
            JobStatus.UNCLEAR,
            "unclear",
            "Koi baat nahin. Humari team aapse jald hi sampark karegi. Dhanyavaad.",
        ),
        (
            "",
            JobStatus.UNCLEAR,
            "unclear",
            "Koi baat nahin. Humari team aapse jald hi sampark karegi. Dhanyavaad.",
        ),
    ],
)
def test_dtmf_records_the_keypad_answer(
    monkeypatch: pytest.MonkeyPatch,
    digits: str,
    status: JobStatus,
    path: str,
    line: str,
) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    job = enqueue(_order())
    note_speech(job.job_id, "UNCLEAR", "")

    response = client.post(f"/voice/dtmf/{job.job_id}", data={"Digits": digits})

    assert response.status_code == 200
    root = ET.fromstring(response.text)
    say = root.find("Say")
    assert say is not None
    assert say.text == line
    assert root.find("Hangup") is not None
    if status is JobStatus.UNCLEAR:
        assert "confirm" not in line
        assert "cancel" not in line
    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.status is status
    assert stored.capture_path == path
    assert stored.attempt_count == 0


@pytest.mark.parametrize("call_status", ["completed", "canceled"])
def test_terminal_call_status_resolves_a_calling_job_to_unclear(
    call_status: str,
) -> None:
    job = enqueue(
        Order(
            order_id=f"ORD-{call_status}",
            customer_name="Asha",
            phone="+919876543210",
            amount=499.0,
            cod=True,
        )
    )

    response = client.post(
        f"/voice/call-status/{job.job_id}",
        data={"CallStatus": call_status, "CallSid": "CA_TEST"},
    )

    assert response.status_code == 204
    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.status is JobStatus.UNCLEAR
    assert stored.status is not JobStatus.CONFIRMED
    assert stored.capture_path == "unclear"
    assert outcome_count(job.job_id) == 1

    again = client.post(
        f"/voice/call-status/{job.job_id}",
        data={"CallStatus": call_status, "CallSid": "CA_TEST"},
    )
    assert again.status_code == 204
    assert get_job(job.job_id).status is JobStatus.UNCLEAR  # type: ignore[union-attr]
    assert outcome_count(job.job_id) == 1


def test_call_status_does_not_promote_unrecorded_speech_to_confirmed() -> None:
    job = enqueue(_order())
    note_speech(job.job_id, "CONFIRMED", "haan")
    assert get_job(job.job_id).status is JobStatus.CALLING  # type: ignore[union-attr]

    response = client.post(
        f"/voice/call-status/{job.job_id}",
        data={"CallStatus": "completed", "CallSid": "CA_TEST"},
    )

    assert response.status_code == 204
    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.status is JobStatus.UNCLEAR
    assert stored.capture_path == "unclear"


@pytest.mark.parametrize(
    ("verdict", "transcript", "status"),
    [
        ("CONFIRMED", "haan", JobStatus.CONFIRMED),
        ("DECLINED", "nahi", JobStatus.DECLINED),
    ],
)
def test_late_call_status_does_not_overwrite_a_recorded_answer(
    verdict: str,
    transcript: str,
    status: JobStatus,
) -> None:
    job = enqueue(
        Order(
            order_id=f"ORD-{verdict}",
            customer_name="Asha",
            phone="+919876543210",
            amount=499.0,
            cod=True,
        )
    )
    note_speech(job.job_id, verdict, transcript)
    assert apply_listen_result(job.job_id) is not None
    assert get_job(job.job_id).status is status  # type: ignore[union-attr]

    response = client.post(
        f"/voice/call-status/{job.job_id}",
        data={"CallStatus": "completed", "CallSid": "CA_TEST"},
    )

    assert response.status_code == 204
    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.status is status
    assert stored.capture_path == "speech"
    assert outcome_count(job.job_id) == 1


def test_in_progress_call_status_leaves_the_job_calling() -> None:
    job = enqueue(_order())

    for call_status in ("ringing", "in-progress", ""):
        response = client.post(
            f"/voice/call-status/{job.job_id}",
            data={"CallStatus": call_status},
        )
        assert response.status_code == 204

    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.status is JobStatus.CALLING
    assert outcome_count(job.job_id) == 0


def test_stream_error_sends_keypad_when_redirect_has_no_answer(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    sent: list[tuple[str, str]] = []

    def fake_update(call_sid: str, twiml: str) -> None:
        sent.append((call_sid, twiml))

    monkeypatch.setattr("voroute.voline.twiml.update_call_twiml", fake_update)
    job = enqueue(_order())
    caplog.set_level(logging.INFO, logger="voroute.voline")

    response = client.post(
        f"/voice/stream-status/{job.job_id}",
        data={
            "StreamEvent": "stream-error",
            "CallSid": "CA_ERR",
            "StreamError": "31903 Stream - WebSocket - Connection Broken Pipe",
        },
    )

    assert response.status_code == 204
    assert "voice=stream-error twilio=31903 Stream - WebSocket - Connection Broken Pipe" in caplog.text
    assert job.status is JobStatus.CALLING
    assert sent[0][0] == "CA_ERR"
    gather = ET.fromstring(sent[0][1]).find("Gather")
    assert gather is not None
    assert gather.find("Say").text == "Maaf kijiye, aapki baat theek se sunai nahin di. Koi baat nahin — aap number se bata sakte hain. Confirm karne ke liye ek dabaiye, aur cancel karne ke liye do dabaiye."


def test_stream_error_hangs_up_a_decisive_speech_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    sent: list[str] = []

    def fake_update(call_sid: str, twiml: str) -> None:
        sent.append(twiml)

    monkeypatch.setattr("voroute.voline.twiml.update_call_twiml", fake_update)
    job = enqueue(_order())
    note_speech(job.job_id, "DECLINED", "nahi")

    response = client.post(
        f"/voice/stream-status/{job.job_id}",
        data={"StreamEvent": "stream-error", "CallSid": "CA_ERR"},
    )

    assert response.status_code == 204
    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.status is JobStatus.DECLINED
    assert stored.capture_path == "speech"
    root = ET.fromstring(sent[0])
    say = root.find("Say")
    assert say is not None
    assert say.text == (
        "Theek hai Asha ji. Aapka order cancel kar diya gaya hai. Dhanyavaad."
    )
    assert root.find("Hangup") is not None
    assert root.find("Gather") is None


def test_stream_stopped_does_not_update_the_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[str] = []
    monkeypatch.setattr(
        "voroute.voline.twiml.update_call_twiml",
        lambda *_args: called.append("called"),
    )
    job = enqueue(_order())

    response = client.post(
        f"/voice/stream-status/{job.job_id}",
        data={"StreamEvent": "stream-stopped", "CallSid": "CA_OK"},
    )

    assert response.status_code == 204
    assert called == []
    assert job.status is JobStatus.CALLING


def test_deepgram_open_failure_is_logged_apart_from_a_midstream_drop(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(settings, "deepgram_api_key", "dg-test")
    job = enqueue(_order())

    def _refuse() -> object:
        raise ConnectionError("handshake failed")

    monkeypatch.setattr(listen, "open_deepgram", _refuse)
    caplog.set_level(logging.INFO, logger="voroute.voline")
    asyncio.run(listen.listen_turn(object(), job.job_id))  # type: ignore[arg-type]
    assert "speech=deepgram-open" in caplog.text
    assert "error=ConnectionError" in caplog.text
    assert "detail=handshake failed" in caplog.text
    assert "speech=midstream" not in caplog.text

    class _Drop:
        async def receive_text(self) -> str:
            raise WebSocketDisconnect(code=1006)

    class _Silent:
        def __aiter__(self) -> "_Silent":
            return self

        async def __anext__(self) -> str:
            await asyncio.sleep(30)
            raise StopAsyncIteration

        async def send(self, _data: object) -> None:
            return None

    class _Open:
        async def __aenter__(self) -> _Silent:
            return _Silent()

        async def __aexit__(self, *_args: object) -> bool:
            return False

    monkeypatch.setattr(listen, "open_deepgram", lambda: _Open())
    monkeypatch.setattr(listen, "LISTEN_CAP_S", 0.2)
    caplog.clear()
    asyncio.run(listen.listen_turn(_Drop(), job.job_id))  # type: ignore[arg-type]
    assert "speech=midstream pump=twilio" in caplog.text
    assert "error=WebSocketDisconnect" in caplog.text
    assert "close=1006" in caplog.text
    assert "speech=deepgram-open" not in caplog.text


def test_media_stream_plays_through_to_a_confirmed_hangup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "deepgram_api_key", "dg-test")
    monkeypatch.setattr(settings, "elevenlabs_api_key", "")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    monkeypatch.setattr(listen, "LISTEN_CAP_S", 2.0)
    seen: dict[str, object] = {}

    class FakeDeepgram:
        def __init__(self) -> None:
            self.sent: list[object] = []

        async def send(self, data: object) -> None:
            self.sent.append(data)
            if isinstance(data, (bytes, bytearray)):
                await self._messages.put(
                    json.dumps(
                        {
                            "type": "Results",
                            "is_final": True,
                            "speech_final": True,
                            "channel": {
                                "alternatives": [
                                    {"transcript": "haan ji", "confidence": 0.91}
                                ]
                            },
                        }
                    )
                )

        def __aiter__(self) -> "FakeDeepgram":
            return self

        async def __anext__(self) -> str:
            import asyncio

            item = await self._messages.get()
            if item is None:
                raise StopAsyncIteration
            return item

        async def __aenter__(self) -> "FakeDeepgram":
            import asyncio

            self._messages = asyncio.Queue()
            return self

        async def __aexit__(self, *_args: object) -> bool:
            await self._messages.put(None)
            return False

    def fake_open() -> FakeDeepgram:
        socket = FakeDeepgram()
        seen["socket"] = socket
        return socket

    monkeypatch.setattr(listen, "open_deepgram", fake_open)
    job = enqueue(_order())
    payload = base64.b64encode(b"\xff").decode()

    with client.websocket_connect(f"/voice/stream/{job.job_id}") as ws:
        ws.send_json({"event": "connected"})
        ws.send_json({"event": "start"})
        ws.send_json({"event": "media", "media": {"payload": payload}})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()

    socket = seen["socket"]
    assert isinstance(socket, FakeDeepgram)
    assert b"\xff" in socket.sent
    assert json.dumps({"type": "CloseStream"}) in socket.sent
    stored = get_job(job.job_id)
    assert stored is not None
    assert stored.speech_result == "CONFIRMED"
    assert stored.transcript == "haan ji"
    response = client.post(f"/voice/listen-result/{job.job_id}")
    assert ET.fromstring(response.text).find("Hangup") is not None
    finished = get_job(job.job_id)
    assert finished is not None
    assert finished.status is JobStatus.CONFIRMED
    assert finished.capture_path == "speech"


def test_deepgram_url_is_nova3_mulaw_hinglish(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "deepgram_api_key", "dg-test")
    captured: dict[str, object] = {}

    def fake_connect(url: str, **kwargs: object) -> object:
        captured["url"] = url
        captured["headers"] = kwargs["additional_headers"]
        return object()

    monkeypatch.setattr(listen.websockets, "connect", fake_connect)
    listen.open_deepgram()

    url = str(captured["url"])
    headers = captured["headers"]
    assert isinstance(headers, dict)
    assert "model=nova-3" in url
    assert "language=multi" in url
    assert "encoding=mulaw" in url
    assert "sample_rate=8000" in url
    assert "endpointing=300" in url
    assert "utterance_end_ms=1000" in url
    query = parse_qs(urlparse(url).query)
    assert "keywords" not in query
    assert query["keyterm"] == [
        "haan",
        "haan ji",
        "han",
        "ji",
        "bilkul",
        "theek hai",
        "ok",
        "chahiye",
        "yes",
        "nahi",
        "nahin",
        "nahi ji",
        "na",
        "cancel",
        "nahi chahiye",
        "no",
    ]
    assert headers["Authorization"] == "Token dg-test"


# SUBSTAGE-2-LIVE: set .env, run ngrok, POST an order to a verified number.
@pytest.mark.skip(
    reason="SUBSTAGE-2-LIVE: set .env, run ngrok, POST an order to a verified number"
)
def test_live_outbound_call() -> None:
    """Real end-to-end call once Twilio credentials and a public webhook exist."""
