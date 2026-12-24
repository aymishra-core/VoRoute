"""The dashboard is view-only and scoped to the session merchant."""

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from voroute.db import session_factory
from voroute.main import _when, app
from voroute.store import dashboard_for, find_user_by_email
from voroute.tables import OrderRow
from voroute.voflow.dispatcher import apply_digits, apply_listen_result, note_speech

PASSWORD = "longpassword"
PHONE_A = "+919111110001"
PHONE_B = "+919222220002"
PHONE_B_DECLINED = "+919222220003"


def _client() -> TestClient:
    return TestClient(app, base_url="https://testserver")


def _csrf(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def _signup(client: TestClient, email: str, brand: str) -> str:
    token = _csrf(client.get("/signup").text)
    created = client.post(
        "/signup",
        data={
            "brand_name": brand,
            "email": email,
            "password": PASSWORD,
            "csrf_token": token,
        },
    )
    assert created.status_code == 200
    match = re.search(r'id="api-token" type="text" readonly value="([^"]+)"', created.text)
    assert match is not None
    return match.group(1)


def _queue(
    client: TestClient,
    api_token: str,
    order_id: str,
    phone: str,
    name: str,
) -> None:
    response = client.post(
        "/orders",
        json={
            "order_id": order_id,
            "customer_name": name,
            "phone": phone,
            "amount": 499.0,
            "cod": True,
        },
        headers={"Authorization": f"Bearer {api_token}"},
    )
    assert response.status_code == 200


def _count(html: str, label: str) -> int:
    match = re.search(rf'data-count="{label}">(\d+)', html)
    assert match is not None
    return int(match.group(1))


def _ids(email: str) -> tuple[str, str]:
    user = find_user_by_email(email)
    assert user is not None
    board = dashboard_for(user.merchant_id)
    assert board.orders
    item = board.orders[0]
    assert item.job_id is not None
    return item.order_id, item.job_id


def test_app_hides_the_other_merchants_phone_and_counts() -> None:
    alpha = _client()
    beta = _client()
    token_a = _signup(alpha, "a@shop.example", "Alpha")
    token_b = _signup(beta, "b@shop.example", "Beta")
    _queue(alpha, token_a, "ORD-A", PHONE_A, "Asha")
    _queue(beta, token_b, "ORD-B", PHONE_B, "Bina")
    _queue(beta, token_b, "ORD-B2", PHONE_B_DECLINED, "Bina Two")
    _order_b, job_b = _ids("b@shop.example")
    confirmed = dashboard_for(find_user_by_email("b@shop.example").merchant_id)  # type: ignore[union-attr]
    confirmed_job = next(row.job_id for row in confirmed.orders if row.phone == PHONE_B)
    declined_job = next(
        row.job_id for row in confirmed.orders if row.phone == PHONE_B_DECLINED
    )
    assert confirmed_job is not None and declined_job is not None
    note_speech(confirmed_job, "CONFIRMED", "haan")
    apply_listen_result(confirmed_job)
    note_speech(declined_job, "DECLINED", "nahi")
    apply_listen_result(declined_job)

    page = alpha.get("/app")
    assert page.status_code == 200
    assert PHONE_A in page.text
    assert PHONE_B not in page.text
    assert PHONE_B_DECLINED not in page.text
    assert _count(page.text, "confirmed") == 0
    assert _count(page.text, "declined") == 0
    assert "RTO" not in page.text
    assert "Decline share" not in page.text

    user_b = find_user_by_email("b@shop.example")
    assert user_b is not None
    overridden = alpha.get(f"/app?merchant_id={user_b.merchant_id}")
    assert overridden.status_code == 200
    assert PHONE_A in overridden.text
    assert PHONE_B not in overridden.text
    assert PHONE_B_DECLINED not in overridden.text


def test_other_merchants_order_and_job_are_not_found() -> None:
    alpha = _client()
    beta = _client()
    token_a = _signup(alpha, "a2@shop.example", "Alpha Two")
    token_b = _signup(beta, "b2@shop.example", "Beta Two")
    _queue(alpha, token_a, "ORD-A2", PHONE_A, "A & B")
    _queue(beta, token_b, "ORD-B3", PHONE_B, "Bina")
    order_b, job_b = _ids("b2@shop.example")
    order_a, job_a = _ids("a2@shop.example")

    hidden_order = alpha.get(f"/app/orders/{order_b}")
    assert hidden_order.status_code == 404
    assert PHONE_B not in hidden_order.text
    assert "forbidden" not in hidden_order.text.lower()
    assert "ORD-B3" not in hidden_order.text

    hidden_job = alpha.get(f"/app/jobs/{job_b}")
    assert hidden_job.status_code == 404
    assert PHONE_B not in hidden_job.text
    assert "forbidden" not in hidden_job.text.lower()

    own_order = alpha.get(f"/app/orders/{order_a}")
    assert own_order.status_code == 200
    assert PHONE_A in own_order.text
    assert "A &amp; B" in own_order.text

    own_job = alpha.get(f"/app/jobs/{job_a}")
    assert own_job.status_code == 200
    assert PHONE_A in own_job.text

    missing = alpha.get("/app/orders/00000000-0000-0000-0000-000000000099")
    assert missing.status_code == 404
    assert missing.text == hidden_order.text
    assert PHONE_A not in missing.text
    assert PHONE_B not in missing.text


def test_live_partial_counts_this_merchant_only() -> None:
    alpha = _client()
    beta = _client()
    token_a = _signup(alpha, "live-a@shop.example", "Live A")
    token_b = _signup(beta, "live-b@shop.example", "Live B")
    _queue(alpha, token_a, "LIVE-A", PHONE_A, "Asha")
    _queue(beta, token_b, "LIVE-B", PHONE_B, "Bina")
    job_b = next(
        row.job_id
        for row in dashboard_for(find_user_by_email("live-b@shop.example").merchant_id).orders  # type: ignore[union-attr]
        if row.phone == PHONE_B
    )
    assert job_b is not None
    note_speech(job_b, "CONFIRMED", "haan")
    apply_listen_result(job_b)

    live = alpha.get("/app/live")
    assert live.status_code == 200
    assert "hx-redirect" not in {name.lower() for name in live.headers}
    assert _count(live.text, "confirmed") == 0
    assert _count(live.text, "in_progress") == 1
    assert PHONE_A in live.text
    assert "LIVE-A" in live.text
    assert PHONE_B not in live.text
    assert "LIVE-B" not in live.text
    assert "API &amp; settings" not in live.text
    assert "API & settings" not in live.text
    assert 'id="outcomes-data"' in live.text
    assert 'id="outcomes-chart"' in live.text

    user_b = find_user_by_email("live-b@shop.example")
    assert user_b is not None
    overridden = alpha.get(f"/app/live?merchant_id={user_b.merchant_id}")
    assert overridden.status_code == 200
    assert PHONE_A in overridden.text
    assert PHONE_B not in overridden.text

    other = beta.get("/app/live")
    assert _count(other.text, "confirmed") == 1
    assert PHONE_B in other.text
    assert PHONE_A not in other.text


def test_live_poll_without_a_session_sends_hx_redirect() -> None:
    client = _client()
    token = _signup(client, "live-out@shop.example", "Live Out")
    _queue(client, token, "LIVE-OUT", PHONE_A, "Asha")
    anonymous = _client()
    response = anonymous.get("/app/live", follow_redirects=False)
    assert response.status_code == 200
    assert response.headers["hx-redirect"] == "/login"
    assert "location" not in {name.lower() for name in response.headers}
    assert PHONE_A not in response.text
    assert "LIVE-OUT" not in response.text
    assert "data-count" not in response.text


def test_waiting_retry_row_names_the_next_attempt() -> None:
    client = _client()
    token = _signup(client, "retry-row@shop.example", "Retry Row")
    _queue(client, token, "ORD-RETRY", PHONE_A, "Asha")
    order_id, job_id = _ids("retry-row@shop.example")
    first = client.get("/app")
    assert first.status_code == 200
    assert "CALLING" in first.text
    assert "Retry scheduled" not in first.text

    ended = client.post(
        f"/voice/call-status/{job_id}",
        data={"CallStatus": "no-answer", "CallSid": "CA_TEST"},
    )
    assert ended.status_code == 204
    page = client.get("/app")
    assert "Retry scheduled" in page.text
    assert "attempt 2 of 3" in page.text
    assert "In progress" in page.text
    assert _count(page.text, "in_progress") == 1
    detail = client.get(f"/app/orders/{order_id}")
    assert detail.status_code == 200
    assert "Retry scheduled" in detail.text
    assert "attempt 2 of 3" in detail.text


def test_dashboard_routes_redirect_without_a_session() -> None:
    client = _client()
    for path in (
        "/app",
        "/app/orders/00000000-0000-0000-0000-000000000099",
        "/app/jobs/00000000-0000-0000-0000-000000000099",
    ):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 302
        assert response.headers["location"].endswith("/login")


def test_empty_dashboard_has_no_specimen_row() -> None:
    client = _client()
    _signup(client, "empty@shop.example", "Empty")
    page = client.get("/app")
    assert page.status_code == 200
    assert "No orders yet." in page.text
    assert "SPECIMEN" not in page.text
    assert "Decline share" not in page.text
    assert _count(page.text, "confirmed") == 0
    assert "₹0" in page.text
    assert "confirmed for dispatch" in page.text
    assert "Total value of COD orders verified by call before dispatch." in page.text
    assert "Confirm rate" in page.text
    assert "Orders handled" in page.text
    assert 'class="wordmark-name">Vo<span>Route</span>' in page.text
    assert "Vo Route" not in page.text
    assert 'hx-trigger="every 5s"' in page.text
    assert 'class="stat-grid"' in page.text
    assert "/static/cockpit.css?v=dash7" in page.text
    assert "Outcomes · last 14 days" in page.text
    assert 'id="outcomes-chart"' in page.text
    assert 'id="outcomes-data"' in page.text
    assert "/static/chart.umd.min.js" in page.text


def test_hero_shows_confirmed_order_value_only() -> None:
    client = _client()
    token = _signup(client, "hero@shop.example", "Hero Shop")
    yes = client.post(
        "/orders",
        json={
            "order_id": "ORD-YES",
            "customer_name": "Yes",
            "phone": "+919555550001",
            "amount": 1499.0,
            "cod": True,
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    no = client.post(
        "/orders",
        json={
            "order_id": "ORD-NO",
            "customer_name": "No",
            "phone": "+919555550002",
            "amount": 899.0,
            "cod": True,
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert yes.status_code == 200 and no.status_code == 200
    board = dashboard_for(find_user_by_email("hero@shop.example").merchant_id)  # type: ignore[union-attr]
    confirmed = next(row.job_id for row in board.orders if row.external_order_id == "ORD-YES")
    declined = next(row.job_id for row in board.orders if row.external_order_id == "ORD-NO")
    assert confirmed is not None and declined is not None
    note_speech(confirmed, "CONFIRMED", "haan")
    apply_listen_result(confirmed)
    note_speech(declined, "DECLINED", "nahi")
    apply_listen_result(declined)
    page = client.get("/app")
    assert page.status_code == 200
    assert "₹1,499" in page.text
    assert "confirmed for dispatch" in page.text
    assert "₹899" in page.text
    board = dashboard_for(find_user_by_email("hero@shop.example").merchant_id)  # type: ignore[union-attr]
    assert board.confirmed_value == 1499.0
    assert board.confirm_rate == 0.5
    assert board.orders_handled == 2
    live = client.get("/app/live")
    assert "confirmed for dispatch" in live.text
    assert "₹1,499" in live.text


def test_decline_share_appears_only_when_a_call_was_decisive() -> None:
    client = _client()
    token = _signup(client, "share@shop.example", "Share")
    _queue(client, token, "ORD-YES", "+919333330001", "Yes")
    _queue(client, token, "ORD-NO", "+919333330002", "No")
    board = dashboard_for(find_user_by_email("share@shop.example").merchant_id)  # type: ignore[union-attr]
    yes = next(row.job_id for row in board.orders if row.external_order_id == "ORD-YES")
    no = next(row.job_id for row in board.orders if row.external_order_id == "ORD-NO")
    assert yes is not None and no is not None
    note_speech(yes, "CONFIRMED", "haan")
    apply_listen_result(yes)
    note_speech(no, "DECLINED", "nahi")
    apply_listen_result(no)
    page = client.get("/app")
    assert page.status_code == 200
    assert "Decline share 50.0%" in page.text
    assert "₹499" in page.text
    assert "confirmed for dispatch" in page.text
    assert "50%" in page.text
    assert "RTO" not in page.text
    assert "place" not in page.text.lower()
    assert "retry" not in page.text.lower()


def test_cockpit_stylesheet_uses_the_landing_palette() -> None:
    response = _client().get("/static/cockpit.css?v=dash7")
    assert response.status_code == 200
    assert "stat-grid" in response.text
    assert "hero-line" in response.text
    assert "hero-stats" in response.text
    assert "chart-wrap" in response.text
    chart = _client().get("/static/chart.umd.min.js")
    assert chart.status_code == 200
    assert "Chart" in chart.text
    package = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
    assert '"static/*.js"' in package
    assert "#0a0e1a" in response.text
    assert "#38bdf8" in response.text
    assert "#34d399" in response.text
    assert "#f87171" in response.text
    assert "#fbbf24" in response.text
    assert "#0c0d0c" not in response.text
    assert "#c6f54e" not in response.text


def test_store_has_no_unscoped_order_list() -> None:
    import voroute.store as store

    assert not hasattr(store, "list_orders")


def test_dashboard_times_display_in_ist() -> None:
    # 16:30 UTC is 22:00 IST. Storage stays UTC; only the rendered clock moves.
    utc = datetime(2026, 12, 16, 16, 30, tzinfo=timezone.utc)
    assert _when(utc) == "2026-12-16 22:00"
    assert _when(datetime(2026, 12, 16, 16, 30)) == "2026-12-16 22:00"

    client = _client()
    token = _signup(client, "ist@shop.example", "Ist Shop")
    _queue(client, token, "ORD-IST", PHONE_A, "Asha")
    order_id, job_id = _ids("ist@shop.example")
    session = session_factory()()
    session.execute(update(OrderRow).where(OrderRow.id == order_id).values(created_at=utc))
    session.commit()
    session.close()

    page = client.get("/app")
    assert page.status_code == 200
    assert "2026-12-16 22:00" in page.text
    assert "2026-12-16 16:30" not in page.text

    detail = client.get(f"/app/orders/{order_id}")
    assert detail.status_code == 200
    assert "2026-12-16 22:00" in detail.text


def _outcomes(html: str) -> list[dict[str, object]]:
    match = re.search(
        r'<script type="application/json" id="outcomes-data">(.*?)</script>',
        html,
        re.S,
    )
    assert match is not None
    payload = json.loads(match.group(1))
    assert isinstance(payload, list)
    return payload


def test_outcomes_chart_buckets_real_orders_by_ist_day() -> None:
    client = _client()
    token = _signup(client, "chart@shop.example", "Chart Shop")
    _queue(client, token, "ORD-YES", "+919444440001", "Yes")
    _queue(client, token, "ORD-NO", "+919444440002", "No")
    _queue(client, token, "ORD-MAYBE", "+919444440003", "Maybe")
    _queue(client, token, "ORD-WAIT", "+919444440004", "Wait")
    board = dashboard_for(find_user_by_email("chart@shop.example").merchant_id)  # type: ignore[union-attr]
    jobs = {row.external_order_id: row.job_id for row in board.orders}
    assert jobs["ORD-YES"] and jobs["ORD-NO"] and jobs["ORD-MAYBE"]
    note_speech(jobs["ORD-YES"], "CONFIRMED", "haan")
    apply_listen_result(jobs["ORD-YES"])
    note_speech(jobs["ORD-NO"], "DECLINED", "nahi")
    apply_listen_result(jobs["ORD-NO"])
    apply_digits(jobs["ORD-MAYBE"], "9")

    ist = ZoneInfo("Asia/Kolkata")
    today = datetime.now(timezone.utc).astimezone(ist).date()
    yesterday = today - timedelta(days=1)
    older = today - timedelta(days=20)
    stamps = {
        "ORD-YES": datetime(yesterday.year, yesterday.month, yesterday.day, 12, 0, tzinfo=timezone.utc),
        "ORD-NO": datetime(today.year, today.month, today.day, 4, 0, tzinfo=timezone.utc),
        "ORD-MAYBE": datetime(yesterday.year, yesterday.month, yesterday.day, 20, 0, tzinfo=timezone.utc),
        "ORD-WAIT": datetime(older.year, older.month, older.day, 12, 0, tzinfo=timezone.utc),
    }
    # 20:00 UTC is 01:30 IST the next calendar day.
    session = session_factory()()
    for order in board.orders:
        session.execute(
            update(OrderRow)
            .where(OrderRow.id == order.order_id)
            .values(created_at=stamps[order.external_order_id])
        )
    session.commit()
    session.close()

    page = client.get("/app")
    assert page.status_code == 200
    days = _outcomes(page.text)
    assert len(days) == 14
    by_day = {str(item["day"]): item for item in days}
    yes_day = stamps["ORD-YES"].astimezone(ist).date().isoformat()
    no_day = stamps["ORD-NO"].astimezone(ist).date().isoformat()
    maybe_day = stamps["ORD-MAYBE"].astimezone(ist).date().isoformat()
    assert by_day[yes_day]["confirmed"] == 1
    assert by_day[no_day]["declined"] == 1
    assert by_day[maybe_day]["unclear"] == 1
    assert sum(int(item["confirmed"]) for item in days) == 1
    assert sum(int(item["declined"]) for item in days) == 1
    assert sum(int(item["unclear"]) for item in days) == 1
    live = client.get("/app/live")
    assert live.status_code == 200
    assert _outcomes(live.text) == days


def test_outcomes_chart_hides_the_other_merchant() -> None:
    alpha = _client()
    beta = _client()
    token_a = _signup(alpha, "chart-a@shop.example", "Chart A")
    token_b = _signup(beta, "chart-b@shop.example", "Chart B")
    _queue(alpha, token_a, "CHART-A", PHONE_A, "Asha")
    _queue(beta, token_b, "CHART-B", PHONE_B, "Bina")
    job_b = next(
        row.job_id
        for row in dashboard_for(find_user_by_email("chart-b@shop.example").merchant_id).orders  # type: ignore[union-attr]
        if row.phone == PHONE_B
    )
    assert job_b is not None
    note_speech(job_b, "CONFIRMED", "haan")
    apply_listen_result(job_b)

    days = _outcomes(alpha.get("/app").text)
    assert sum(int(item["confirmed"]) for item in days) == 0
    other = _outcomes(beta.get("/app").text)
    assert sum(int(item["confirmed"]) for item in other) == 1
