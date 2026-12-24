"""Outbound-call providers. An ExotelProvider can implement the same place_call seam later."""

from typing import Any, Protocol

from voroute.config import settings
from voroute.voflow.job import ConfirmationJob


class TelephonyProvider(Protocol):
    def place_call(self, to: str, job: ConfirmationJob) -> str:
        """Place an outbound call and return the provider call id."""


class TwilioProvider:
    """Twilio REST client. Constructing this does not import or call Twilio."""

    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    def _rest_client(self) -> Any:
        if self._client is None:
            from twilio.rest import Client

            self._client = Client(
                settings.twilio_account_sid,
                settings.twilio_auth_token,
            )
        return self._client

    def place_call(self, to: str, job: ConfirmationJob) -> str:
        base = settings.public_base_url.rstrip("/")
        # Twilio's only terminal event name is "completed". busy, no-answer,
        # failed, and canceled arrive as CallStatus on that same callback.
        call = self._rest_client().calls.create(
            to=to,
            from_=settings.twilio_from_number,
            url=f"{base}/voice/twiml/{job.job_id}",
            status_callback=f"{base}/voice/call-status/{job.job_id}",
            status_callback_method="POST",
            status_callback_event=["completed"],
            # Async so the greeting starts at answer. The SDK forwards this
            # string as-is; Twilio's form value is "true", not a Python bool.
            machine_detection="Enable",
            async_amd="true",
            async_amd_status_callback=f"{base}/voice/amd-status/{job.job_id}",
            async_amd_status_callback_method="POST",
            # Conservative AMD. Default speech threshold is 2400 ms, which
            # classified a live "namaste" as machine_start and hung up mid-
            # greeting. 6000 ms is the longest Twilio allows: speech shorter
            # than that stays human. Timeout stays 30 s so Enable is not
            # rushed into a guess. Speech-end stays 1200 ms; raising it would
            # treat "hello ... hello" as a machine. Silence timeout 8000 ms
            # waits out a quiet pickup before returning unknown, which we
            # already leave on the line. Tradeoff: a few real voicemails may
            # now hear the greeting. That is harmless next to hanging up on
            # a real person. A confirmed machine still retries, never CONFIRMED.
            machine_detection_timeout=30,
            machine_detection_speech_threshold=6000,
            machine_detection_speech_end_threshold=1200,
            machine_detection_silence_timeout=8000,
        )
        return str(call.sid)

    def cancel_call(self, call_sid: str) -> None:
        """End a live call. Completed hangs up an answered call; canceled stops a ringing one."""

        call = self._rest_client().calls(call_sid)
        try:
            call.update(status="completed")
        except Exception:
            call.update(status="canceled")


_provider: TelephonyProvider | None = None


def get_provider() -> TelephonyProvider:
    global _provider
    if _provider is None:
        _provider = TwilioProvider()
    return _provider


def set_provider(provider: TelephonyProvider | None) -> None:
    global _provider
    _provider = provider


def place_call(to: str, job: ConfirmationJob) -> str:
    return get_provider().place_call(to, job)


def cancel_call(call_sid: str) -> None:
    """Hang up when the provider can. A stub with no cancel method leaves the call to finish."""

    if not call_sid:
        return
    cancel = getattr(get_provider(), "cancel_call", None)
    if cancel is None:
        return
    cancel(call_sid)


def update_call_twiml(call_sid: str, twiml: str) -> None:
    """Replace the live call's instructions. Used when a media stream errors."""

    from twilio.rest import Client

    Client(settings.twilio_account_sid, settings.twilio_auth_token).calls(
        call_sid
    ).update(twiml=twiml)
