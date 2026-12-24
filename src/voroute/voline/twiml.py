"""Twilio voice webhook. Plays the question, then listens; keypad only if speech is not decisive."""

import logging
import re
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from voroute.config import settings
from voroute.voflow.dispatcher import (
    AfterListen,
    apply_call_ended,
    apply_digits,
    apply_listen_result,
    apply_stream_error,
    dispatch_due,
    get_job,
)
from voroute.voflow.script import build_closing
from voroute.voline.provider import update_call_twiml
from voroute.voline.signature import require_twilio_signature
from voroute.voline.speech import (
    SpeechError,
    object_key,
    redirect_target,
    signed_play_url,
    synthesize,
)

logger = logging.getLogger("voroute.voline")

router = APIRouter()

SAY_VOICE = "Polly.Aditi"
SAY_LANGUAGE = "hi-IN"
# DTMF stays 1 = confirm, 2 = decline. The spoken words are "ek" and "do"
# because ElevenLabs reads the digits as English.
KEYPAD_PROMPT = (
    "Maaf kijiye, aapki baat theek se sunai nahin di. Koi baat nahin — "
    "aap number se bata sakte hain. Confirm karne ke liye ek dabaiye, "
    "aur cancel karne ke liye do dabaiye."
)
# Positive AMD results only. unknown is a real person often enough that
# hanging up on it skips the greeting. human is left on the confirm flow.
_CONFIRMED_MACHINE = {
    "machine_start",
    "machine_end_beep",
    "machine_end_silence",
    "machine_end_other",
    "fax",
}

_JOB_ID = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def _https_base() -> str:
    return settings.public_base_url.rstrip("/")


def _wss_base() -> str:
    base = _https_base()
    if base.startswith("https://"):
        return "wss://" + base.removeprefix("https://")
    if base.startswith("http://"):
        return "ws://" + base.removeprefix("http://")
    return base


def _voice_response() -> object:
    from twilio.twiml.voice_response import VoiceResponse

    return VoiceResponse()


def render_hangup() -> str:
    response = _voice_response()
    response.hangup()
    return str(response)


def render_close(job_id: str) -> str:
    """Play the outcome line, then hang up. Polly speaks it if ElevenLabs does not."""

    job = get_job(job_id)
    if job is None or job.status.value not in {"CONFIRMED", "DECLINED", "UNCLEAR"}:
        return render_hangup()
    line = build_closing(job.customer_name, job.status.value)
    response = _voice_response()
    try:
        synthesize(job.job_id, line, clip="close")
        play_url = signed_play_url(job.job_id, clip="close")
    except SpeechError as exc:
        logger.info("job_id=%s voice=say-fallback reason=%s", job.job_id, exc)
        response.say(line, voice=SAY_VOICE, language=SAY_LANGUAGE)
    else:
        logger.info(
            "job_id=%s voice=elevenlabs close=%s",
            job.job_id,
            object_key(job.job_id, "close"),
        )
        response.play(play_url)
    response.hangup()
    return str(response)


def _append_gather(response: object, job_id: str) -> None:
    gather = response.gather(
        input="dtmf",
        num_digits=1,
        timeout=6,
        action=f"{_https_base()}/voice/dtmf/{job_id}",
        method="POST",
    )
    try:
        synthesize(job_id, KEYPAD_PROMPT, clip="keypad")
        play_url = signed_play_url(job_id, clip="keypad")
    except SpeechError as exc:
        logger.info("job_id=%s voice=say-fallback clip=keypad reason=%s", job_id, exc)
        gather.say(KEYPAD_PROMPT, voice=SAY_VOICE, language=SAY_LANGUAGE)
    else:
        logger.info(
            "job_id=%s voice=elevenlabs keypad=%s",
            job_id,
            object_key(job_id, "keypad"),
        )
        gather.play(play_url)


def render_gather(job_id: str) -> str:
    response = _voice_response()
    _append_gather(response, job_id)
    return str(response)


def _append_listen(response: object, job_id: str) -> None:
    if not settings.deepgram_api_key.strip():
        _append_gather(response, job_id)
        return
    connect = response.connect()
    connect.stream(
        url=f"{_wss_base()}/voice/stream/{job_id}",
        track="inbound_track",
        status_callback=f"{_https_base()}/voice/stream-status/{job_id}",
        status_callback_method="POST",
    )
    response.redirect(f"{_https_base()}/voice/listen-result/{job_id}", method="POST")


def render_say(script: str, job_id: str) -> str:
    response = _voice_response()
    response.say(script, voice=SAY_VOICE, language=SAY_LANGUAGE)
    _append_listen(response, job_id)
    return str(response)


def render_play(url: str, job_id: str) -> str:
    response = _voice_response()
    response.play(url)
    _append_listen(response, job_id)
    return str(response)


def _xml(action: AfterListen, job_id: str) -> Response:
    if action is AfterListen.GATHER:
        body = render_gather(job_id)
    else:
        body = render_close(job_id)
    return Response(content=body, media_type="application/xml")


@router.api_route(
    "/voice/twiml/{job_id}",
    methods=["GET", "POST"],
    dependencies=[Depends(require_twilio_signature)],
)
async def confirmation_twiml(job_id: str) -> Response:
    job = get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    try:
        synthesize(job.job_id, job.script)
        play_url = signed_play_url(job.job_id)
    except SpeechError as exc:
        logger.info("job_id=%s voice=say-fallback reason=%s", job.job_id, exc)
        xml = render_say(job.script, job.job_id)
    else:
        logger.info(
            "job_id=%s voice=elevenlabs play=%s", job.job_id, object_key(job.job_id)
        )
        xml = render_play(play_url, job.job_id)
    return Response(content=xml, media_type="application/xml")


@router.post(
    "/voice/amd-status/{job_id}",
    dependencies=[Depends(require_twilio_signature)],
)
async def amd_status(job_id: str, request: Request) -> Response:
    """Async AMD result. Hang up only a positively identified machine."""

    answered_by, call_sid = await _amd_fields(request)
    if answered_by not in _CONFIRMED_MACHINE:
        logger.info(
            "job_id=%s voice=amd answered_by=%s",
            job_id,
            answered_by or "n/a",
        )
        return Response(status_code=204)
    job = get_job(job_id)
    if (
        job is None
        or job.status.value != "CALLING"
        or not call_sid
        or job.call_sid != call_sid
    ):
        return Response(status_code=204)
    apply_call_ended(job.job_id, "no-answer", call_sid)
    logger.info("job_id=%s voice=machine answered_by=%s", job.job_id, answered_by)
    try:
        update_call_twiml(call_sid, render_hangup())
    except Exception as exc:
        logger.info("job_id=%s voice=machine update-failed reason=%s", job.job_id, exc)
    return Response(status_code=204)


@router.api_route(
    "/voice/listen-result/{job_id}",
    methods=["GET", "POST"],
    dependencies=[Depends(require_twilio_signature)],
)
def listen_result(job_id: str) -> Response:
    action = apply_listen_result(job_id)
    if action is AfterListen.NONE:
        raise HTTPException(status_code=404, detail="job not found")
    return _xml(action, job_id)


@router.api_route(
    "/voice/dtmf/{job_id}",
    methods=["GET", "POST"],
    dependencies=[Depends(require_twilio_signature)],
)
async def dtmf_result(job_id: str, request: Request) -> Response:
    form = await _form(request)
    action = apply_digits(job_id, form.get("Digits", ""))
    if action is AfterListen.NONE:
        raise HTTPException(status_code=404, detail="job not found")
    return _xml(action, job_id)


@router.post(
    "/voice/call-status/{job_id}",
    dependencies=[Depends(require_twilio_signature)],
)
async def call_status(job_id: str, request: Request) -> Response:
    form = await _form(request)
    status = form.get("CallStatus", "")
    logger.info("job_id=%s voice=call-status status=%s", job_id, status or "n/a")
    apply_call_ended(job_id, status, form.get("CallSid", ""))
    dispatch_due()
    return Response(status_code=204)


@router.post(
    "/voice/stream-status/{job_id}",
    dependencies=[Depends(require_twilio_signature)],
)
async def stream_status(job_id: str, request: Request) -> Response:
    form = await _form(request)
    if form.get("StreamEvent") != "stream-error":
        return Response(status_code=204)
    logger.info(
        "job_id=%s voice=stream-error twilio=%s",
        job_id,
        form.get("StreamError") or "n/a",
    )
    action = apply_stream_error(job_id)
    call_sid = form.get("CallSid", "")
    if action is AfterListen.NONE or not call_sid:
        return Response(status_code=204)
    twiml = render_close(job_id) if action is AfterListen.HANGUP else render_gather(job_id)
    try:
        update_call_twiml(call_sid, twiml)
    except Exception as exc:
        logger.info("job_id=%s voice=stream-error update-failed reason=%s", job_id, exc)
    else:
        logger.info(
            "job_id=%s voice=stream-error action=%s",
            job_id,
            "hangup" if action is AfterListen.HANGUP else "keypad",
        )
    return Response(status_code=204)


@router.get("/audio/{job_id}.mp3")
def confirmation_audio(job_id: str) -> RedirectResponse:
    # Compatibility for TwiML generated before Play used a signed R2 URL.
    return _audio_redirect(job_id, "")


@router.get("/audio/{job_id}/close.mp3")
def closing_audio(job_id: str) -> RedirectResponse:
    return _audio_redirect(job_id, "close")


@router.get("/audio/{job_id}/keypad.mp3")
def keypad_audio(job_id: str) -> RedirectResponse:
    return _audio_redirect(job_id, "keypad")


def _audio_redirect(job_id: str, clip: str) -> RedirectResponse:
    if _JOB_ID.fullmatch(job_id) is None:
        raise HTTPException(status_code=404, detail="audio not found")
    target = redirect_target(job_id, clip)
    if target is None:
        raise HTTPException(status_code=404, detail="audio not found")
    return RedirectResponse(target, status_code=302)


async def _amd_fields(request: Request) -> tuple[str, str]:
    """AnsweredBy is absent on direct webhook tests and on calls placed without AMD."""

    answered_by = request.query_params.get("AnsweredBy", "")
    call_sid = request.query_params.get("CallSid", "")
    if request.method == "POST":
        form = await _form(request)
        answered_by = form.get("AnsweredBy", answered_by)
        call_sid = form.get("CallSid", call_sid)
    return answered_by.strip().lower(), call_sid.strip()


async def _form(request: Request) -> dict[str, str]:
    parsed = parse_qs((await request.body()).decode(), keep_blank_values=True)
    return {key: values[-1] for key, values in parsed.items()}
