"""Reject inbound Twilio requests whose X-Twilio-Signature does not match."""

from urllib.parse import parse_qs

from fastapi import HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse
from twilio.request_validator import RequestValidator

from voroute.config import settings

SIGNATURE_DETAIL = "invalid twilio signature"


def public_webhook_url(path: str, query: str = "", *, websocket: bool = False) -> str:
    """URL Twilio signed: PUBLIC_BASE_URL plus the path, not the proxy Host."""

    base = settings.public_base_url.strip().rstrip("/")
    if websocket:
        if base.startswith("https://"):
            base = "wss://" + base.removeprefix("https://")
        elif base.startswith("http://"):
            base = "ws://" + base.removeprefix("http://")
    if not base:
        return ""
    url = f"{base}{path}"
    if query:
        url = f"{url}?{query}"
    return url


def signature_matches(
    url: str,
    params: dict[str, str],
    signature: str,
    *,
    allow_trailing_slash: bool = False,
) -> bool:
    token = settings.twilio_auth_token.strip()
    presented = signature.strip()
    if not token or not presented or not url:
        return False
    validator = RequestValidator(token)
    if validator.validate(url, params, presented):
        return True
    # Twilio documents this for voice WSS handshakes only.
    if allow_trailing_slash and "?" not in url and not url.endswith("/"):
        return bool(validator.validate(f"{url}/", params, presented))
    return False


async def require_twilio_signature(request: Request) -> None:
    """FastAPI dependency for the inbound /voice HTTP webhooks."""

    if not settings.twilio_validate_signature:
        return
    params = await _post_params(request)
    url = public_webhook_url(request.url.path, request.url.query)
    signature = request.headers.get("x-twilio-signature", "")
    if not signature_matches(url, params, signature):
        raise HTTPException(status_code=403, detail=SIGNATURE_DETAIL)


def websocket_signature_ok(websocket: WebSocket) -> bool:
    """True when validation is off, or the upgrade signature matches the public wss URL."""

    if not settings.twilio_validate_signature:
        return True
    url = public_webhook_url(
        websocket.url.path, websocket.url.query, websocket=True
    )
    signature = websocket.headers.get("x-twilio-signature", "")
    return signature_matches(url, {}, signature, allow_trailing_slash=True)


async def reject_twilio_websocket(websocket: WebSocket) -> None:
    """403 on the upgrade when the server can deny it. Otherwise close before accept."""

    try:
        await websocket.send_denial_response(
            JSONResponse(status_code=403, content={"detail": SIGNATURE_DETAIL})
        )
    except RuntimeError:
        await websocket.close(code=1008)


async def _post_params(request: Request) -> dict[str, str]:
    if request.method != "POST":
        return {}
    parsed = parse_qs((await request.body()).decode(), keep_blank_values=True)
    return {key: values[-1] for key, values in parsed.items()}
