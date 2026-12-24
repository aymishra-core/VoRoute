"""R2 holds the MP3. <Play> uses a 15-minute signed URL. /audio redirects."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from voroute.config import settings
from voroute.main import app
from voroute.models import Order
from voroute.voflow import enqueue
from voroute.voflow.dispatcher import note_speech
from voroute.voline import speech
from voroute.voline.speech import AUDIO_URL_TTL_SECONDS, SpeechError, paced_text, synthesize

client = TestClient(app)


class MemoryAudio:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.fail_put = False

    def put(self, key: str, body: bytes) -> None:
        if self.fail_put:
            raise SpeechError("r2 put failed")
        self.objects[key] = body

    def exists(self, key: str) -> bool:
        return key in self.objects

    def signed_url(self, key: str) -> str:
        return f"https://signed.test/{key}?X-Amz-Expires={AUDIO_URL_TTL_SECONDS}"


def _order(order_id: str = "ORD-AUDIO") -> Order:
    return Order(
        order_id=order_id,
        customer_name="Asha",
        phone="+919876543210",
        amount=499.0,
        cod=True,
    )


def _elevenlabs_ok(body: bytes = b"ID3fake-mp3"):
    def fake_post(url: str, **kwargs: object) -> object:
        response = type("Response", (), {})()
        response.status_code = 200
        response.content = body
        return response

    return fake_post


def test_synthesize_uploads_the_mp3_and_writes_nothing_to_disk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "elevenlabs_api_key", "test-key")
    store = MemoryAudio()
    monkeypatch.setattr(speech, "_store", store)
    monkeypatch.setattr(speech.httpx, "post", _elevenlabs_ok())

    key = synthesize("job-1", "Namaste")

    assert key == "audio/job-1.mp3"
    assert store.objects[key] == b"ID3fake-mp3"
    assert AUDIO_URL_TTL_SECONDS == 900
    assert not (tmp_path / "audio").exists()


def test_upload_failure_falls_back_to_say(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "test-key")
    monkeypatch.setattr(settings, "deepgram_api_key", "dg-test")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    store = MemoryAudio()
    store.fail_put = True
    monkeypatch.setattr(speech, "_store", store)
    monkeypatch.setattr(speech.httpx, "post", _elevenlabs_ok())
    job = enqueue(_order("ORD-AUDIO-SAY"))

    response = client.post(f"/voice/twiml/{job.job_id}")

    assert response.status_code == 200
    assert "<Say" in response.text
    assert "<Play>" not in response.text
    assert store.objects == {}


def test_play_url_is_presigned_not_the_app_audio_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "test-key")
    monkeypatch.setattr(settings, "deepgram_api_key", "")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    store = MemoryAudio()
    monkeypatch.setattr(speech, "_store", store)
    monkeypatch.setattr(speech.httpx, "post", _elevenlabs_ok())
    job = enqueue(_order("ORD-AUDIO-PLAY"))

    response = client.post(f"/voice/twiml/{job.job_id}")

    play = response.text.split("<Play>", 1)[1].split("</Play>", 1)[0]
    assert play == store.signed_url(f"audio/{job.job_id}.mp3")
    assert play != f"https://calls.test/audio/{job.job_id}.mp3"
    assert "X-Amz-Expires=900" in play


def test_synthesize_sends_calm_voice_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "test-key")
    monkeypatch.setattr(settings, "elevenlabs_voice_id", "0h0djH5IqUoVaa1Pnuq7")
    store = MemoryAudio()
    monkeypatch.setattr(speech, "_store", store)
    seen: dict[str, object] = {}

    def fake_post(url: str, **kwargs: object) -> object:
        seen["url"] = url
        seen["json"] = kwargs["json"]
        response = type("Response", (), {})()
        response.status_code = 200
        response.content = b"ID3fake-mp3"
        return response

    monkeypatch.setattr(speech.httpx, "post", fake_post)
    synthesize("job-voice", "Namaste")

    assert str(seen["url"]).endswith("/0h0djH5IqUoVaa1Pnuq7")
    body = seen["json"]
    assert isinstance(body, dict)
    assert body["model_id"] == "eleven_flash_v2_5"
    assert body["voice_settings"] == {
        "stability": 0.85,
        "similarity_boost": 0.90,
        "style": 0.0,
        "use_speaker_boost": True,
        "speed": 0.9,
    }
    assert body["text"] == "Namaste"


def test_paced_text_keeps_wording_and_leaves_decimals_alone() -> None:
    spoken = (
        "Namaste Asha ji. Aapne 1299.50 rupaye ka ek order kiya tha, cash on delivery. "
        "Main bas confirm karna chahta hoon ki aapko yeh order chahiye. "
        "Agar order chahiye toh 'haan' kahiye. Agar nahin chahiye toh 'nahin' kahiye."
    )
    paced = paced_text(spoken)
    assert "1299.50" in paced
    assert paced.replace(' <break time="0.4s"/>', "").replace(
        ' <break time="0.55s"/>', ""
    ) == spoken
    assert '<break time="0.55s"/> Agar order chahiye' in paced
    assert paced.endswith("kahiye.")


def test_speed_comes_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "test-key")
    monkeypatch.setattr(settings, "elevenlabs_speed", 0.82)
    store = MemoryAudio()
    monkeypatch.setattr(speech, "_store", store)
    seen: dict[str, object] = {}

    def fake_post(url: str, **kwargs: object) -> object:
        seen["json"] = kwargs["json"]
        response = type("Response", (), {})()
        response.status_code = 200
        response.content = b"ID3fake-mp3"
        return response

    monkeypatch.setattr(speech.httpx, "post", fake_post)
    synthesize("job-speed", "Namaste ji. Theek hai.")
    body = seen["json"]
    assert isinstance(body, dict)
    assert body["voice_settings"]["speed"] == 0.82
    assert body["text"] == 'Namaste ji. <break time="0.4s"/> Theek hai.'


def test_keypad_prompt_plays_the_same_elevenlabs_voice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "test-key")
    monkeypatch.setattr(settings, "elevenlabs_voice_id", "0h0djH5IqUoVaa1Pnuq7")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    store = MemoryAudio()
    monkeypatch.setattr(speech, "_store", store)
    spoken: list[tuple[str, str]] = []

    def fake_post(url: str, **kwargs: object) -> object:
        body = kwargs["json"]
        assert isinstance(body, dict)
        spoken.append((url, str(body["text"])))
        response = type("Response", (), {})()
        response.status_code = 200
        response.content = b"ID3keypad"
        return response

    monkeypatch.setattr(speech.httpx, "post", fake_post)
    job = enqueue(_order("ORD-AUDIO-KEYPAD"))
    note_speech(job.job_id, "UNCLEAR", "theek hai")

    response = client.post(f"/voice/listen-result/{job.job_id}")

    keypad_key = f"audio/{job.job_id}-keypad.mp3"
    assert spoken == [
        (
            "https://api.elevenlabs.io/v1/text-to-speech/0h0djH5IqUoVaa1Pnuq7",
            "Maaf kijiye, aapki baat theek se sunai nahin di. <break time=\"0.4s\"/> Koi baat nahin — aap number se bata sakte hain. <break time=\"0.4s\"/> Confirm karne ke liye ek dabaiye, aur cancel karne ke liye do dabaiye.",
        )
    ]
    assert keypad_key in store.objects
    assert store.signed_url(keypad_key) in response.text
    assert "<Gather" in response.text
    assert 'input="dtmf"' in response.text
    assert "<Say" not in response.text
    audio = client.get(f"/audio/{job.job_id}/keypad.mp3", follow_redirects=False)
    assert audio.status_code == 302
    assert audio.headers["location"] == store.signed_url(keypad_key)


def test_keypad_falls_back_to_say_when_elevenlabs_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "test-key")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    store = MemoryAudio()
    monkeypatch.setattr(speech, "_store", store)

    def fake_post(*_args: object, **_kwargs: object) -> object:
        response = type("Response", (), {})()
        response.status_code = 500
        response.content = b""
        return response

    monkeypatch.setattr(speech.httpx, "post", fake_post)
    job = enqueue(_order("ORD-AUDIO-KEYPAD-SAY"))
    note_speech(job.job_id, "UNCLEAR", "hmm")

    response = client.post(f"/voice/listen-result/{job.job_id}")

    assert "Maaf kijiye, aapki baat theek se sunai nahin di. Koi baat nahin — aap number se bata sakte hain. Confirm karne ke liye ek dabaiye, aur cancel karne ke liye do dabaiye." in response.text
    assert "<Say" in response.text
    assert "<Play>" not in response.text
    assert store.objects == {}


def test_close_clip_uses_its_own_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "elevenlabs_api_key", "test-key")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    store = MemoryAudio()
    monkeypatch.setattr(speech, "_store", store)
    monkeypatch.setattr(speech.httpx, "post", _elevenlabs_ok(b"ID3close"))
    job = enqueue(_order("ORD-AUDIO-CLOSE"))
    note_speech(job.job_id, "CONFIRMED", "haan")

    response = client.post(f"/voice/listen-result/{job.job_id}")

    close_key = f"audio/{job.job_id}-close.mp3"
    assert close_key in store.objects
    assert store.objects[close_key] == b"ID3close"
    assert f"audio/{job.job_id}.mp3" not in store.objects
    assert store.signed_url(close_key) in response.text


def test_audio_route_redirects_when_the_object_exists_and_404s_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = MemoryAudio()
    monkeypatch.setattr(speech, "_store", store)
    job_id = "00000000-0000-0000-0000-0000000000aa"
    store.put(f"audio/{job_id}.mp3", b"ID3fake-mp3")

    found = client.get(f"/audio/{job_id}.mp3", follow_redirects=False)
    assert found.status_code == 302
    assert found.headers["location"] == store.signed_url(f"audio/{job_id}.mp3")

    missing = client.get(
        "/audio/00000000-0000-0000-0000-0000000000bb.mp3",
        follow_redirects=False,
    )
    assert missing.status_code == 404
    assert missing.json()["detail"] == "audio not found"

    close_missing = client.get(f"/audio/{job_id}/close.mp3", follow_redirects=False)
    assert close_missing.status_code == 404


def test_listen_result_on_another_client_reads_the_stored_verdict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "elevenlabs_api_key", "test-key")
    monkeypatch.setattr(settings, "public_base_url", "https://calls.test")
    store = MemoryAudio()
    spoken: list[str] = []

    def fake_post(url: str, **kwargs: object) -> object:
        body = kwargs["json"]
        assert isinstance(body, dict)
        spoken.append(str(body["text"]))
        response = type("Response", (), {})()
        response.status_code = 200
        response.content = b"ID3close"
        return response

    monkeypatch.setattr(speech, "_store", store)
    monkeypatch.setattr(speech.httpx, "post", fake_post)
    job = enqueue(_order("ORD-AUDIO-OTHER"))
    note_speech(job.job_id, "DECLINED", "nahi")

    other = TestClient(app)
    response = other.post(f"/voice/listen-result/{job.job_id}")

    assert response.status_code == 200
    assert spoken == [
        "Theek hai Asha ji. <break time=\"0.4s\"/> Aapka order cancel kar diya gaya hai. <break time=\"0.4s\"/> Dhanyavaad."
    ]
    assert store.signed_url(f"audio/{job.job_id}-close.mp3") in response.text
    assert "<Hangup" in response.text
    assert not (tmp_path / "audio").exists()


def test_unconfigured_r2_raises_speech_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(speech, "_store", None)
    monkeypatch.setattr(settings, "elevenlabs_api_key", "test-key")
    for name in (
        "r2_account_id",
        "r2_access_key_id",
        "r2_secret_access_key",
        "r2_bucket",
        "r2_endpoint",
    ):
        monkeypatch.setattr(settings, name, "")
    monkeypatch.setattr(speech.httpx, "post", _elevenlabs_ok())

    with pytest.raises(SpeechError, match="R2 is not configured"):
        synthesize("job-2", "Namaste")

    assert not (tmp_path / "audio").exists()
