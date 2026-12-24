"""Turn a fixed confirmation script into an MP3 Twilio can fetch from R2."""

import logging
import re
from typing import Protocol

import httpx

from voroute.config import settings

logger = logging.getLogger("voroute.voline")

MODEL_ID = "eleven_flash_v2_5"
DEFAULT_VOICE_ID = "0h0djH5IqUoVaa1Pnuq7"
AUDIO_URL_TTL_SECONDS = 900
_TTS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
# Sentence end only. A decimal such as 1299.50 must stay intact.
_SENTENCE_END = re.compile(r"([.!?])(\s+)")
_BREAK = '<break time="0.4s"/>'
_QUESTION_BREAK = '<break time="0.55s"/>'
_QUESTION_START = "Agar order chahiye"


class SpeechError(Exception):
    """ElevenLabs or R2 did not produce a clip. The call can still use <Say>."""


class AudioStore(Protocol):
    def put(self, key: str, body: bytes) -> None:
        """Store one MP3. A later signed URL must return these bytes."""

    def exists(self, key: str) -> bool:
        """True when the object is already stored."""

    def signed_url(self, key: str) -> str:
        """GET URL that expires after AUDIO_URL_TTL_SECONDS."""


_store: AudioStore | None = None


def paced_text(text: str) -> str:
    """Insert short pauses between sentences for ElevenLabs. Wording stays the same."""

    def _pause(match: re.Match[str]) -> str:
        punct, space = match.group(1), match.group(2)
        rest = text[match.end() :]
        tag = _QUESTION_BREAK if rest.startswith(_QUESTION_START) else _BREAK
        return f"{punct} {tag}{space}"

    return _SENTENCE_END.sub(_pause, text)


def _speed() -> float:
    speed = float(settings.elevenlabs_speed)
    return min(1.2, max(0.7, speed))


def object_key(job_id: str, clip: str = "") -> str:
    stem = f"{job_id}-{clip}" if clip else job_id
    return f"audio/{stem}.mp3"


def get_audio_store() -> AudioStore:
    if _store is not None:
        return _store
    return _R2Store()


def synthesize(job_id: str, text: str, clip: str = "") -> str:
    """Upload the ElevenLabs MP3 and return its object key. Nothing is written to disk."""

    api_key = settings.elevenlabs_api_key.strip()
    if not api_key:
        raise SpeechError("ELEVENLABS_API_KEY is not set")
    voice_id = settings.elevenlabs_voice_id.strip() or DEFAULT_VOICE_ID
    try:
        response = httpx.post(
            _TTS_URL.format(voice_id=voice_id),
            headers={
                "xi-api-key": api_key,
                "Accept": "audio/mpeg",
                "Content-Type": "application/json",
            },
            json={
                "text": paced_text(text),
                "model_id": MODEL_ID,
                "voice_settings": {
                    "stability": settings.elevenlabs_stability,
                    "similarity_boost": settings.elevenlabs_similarity,
                    "style": settings.elevenlabs_style,
                    "use_speaker_boost": settings.elevenlabs_speaker_boost,
                    "speed": _speed(),
                },
            },
            timeout=20.0,
        )
    except httpx.HTTPError as exc:
        raise SpeechError(str(exc)) from exc
    if response.status_code != 200 or not response.content:
        raise SpeechError(f"elevenlabs status={response.status_code}")
    key = object_key(job_id, clip)
    try:
        get_audio_store().put(key, response.content)
    except SpeechError:
        raise
    except Exception as exc:
        raise SpeechError(str(exc)) from exc
    return key


def signed_play_url(job_id: str, clip: str = "") -> str:
    key = object_key(job_id, clip)
    try:
        return get_audio_store().signed_url(key)
    except SpeechError:
        raise
    except Exception as exc:
        raise SpeechError(str(exc)) from exc


def redirect_target(job_id: str, clip: str = "") -> str | None:
    """A fresh signed URL when the object exists. None when it does not."""

    key = object_key(job_id, clip)
    store = get_audio_store()
    try:
        if not store.exists(key):
            return None
        return store.signed_url(key)
    except SpeechError:
        return None
    except Exception as exc:
        logger.info("audio key=%s redirect failed reason=%s", key, exc)
        return None


class _R2Store:
    def put(self, key: str, body: bytes) -> None:
        endpoint, key_id, secret, bucket = _r2_settings()
        _client(endpoint, key_id, secret).put_object(
            Bucket=bucket,
            Key=key,
            Body=body,
            ContentType="audio/mpeg",
        )

    def exists(self, key: str) -> bool:
        endpoint, key_id, secret, bucket = _r2_settings()
        from botocore.exceptions import ClientError

        try:
            _client(endpoint, key_id, secret).head_object(Bucket=bucket, Key=key)
        except ClientError as exc:
            status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if status == 404 or code in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise SpeechError(f"r2 head status={status or code}") from exc
        return True

    def signed_url(self, key: str) -> str:
        endpoint, key_id, secret, bucket = _r2_settings()
        url = _client(endpoint, key_id, secret).generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": key},
            ExpiresIn=AUDIO_URL_TTL_SECONDS,
        )
        return str(url)


def _r2_settings() -> tuple[str, str, str, str]:
    endpoint = settings.r2_endpoint.strip()
    account = settings.r2_account_id.strip()
    if not endpoint and account:
        endpoint = f"https://{account}.r2.cloudflarestorage.com"
    key_id = settings.r2_access_key_id.strip()
    secret = settings.r2_secret_access_key.strip()
    bucket = settings.r2_bucket.strip()
    if not endpoint or not key_id or not secret or not bucket:
        raise SpeechError("R2 is not configured")
    return endpoint, key_id, secret, bucket


def _client(endpoint: str, key_id: str, secret: str) -> object:
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=key_id,
        aws_secret_access_key=secret,
        region_name="auto",
        config=Config(signature_version="s3v4"),
    )
