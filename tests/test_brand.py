"""Merchant brand name is spoken on the call and stays off the order payload."""

import re

from fastapi.testclient import TestClient
from sqlalchemy import inspect

from voroute.db import session_factory
from voroute.main import app
from voroute.models import Order
from voroute.store import (
    dashboard_for,
    ensure_pilot_merchant,
    find_user_by_email,
    merchant_brand_name,
    order_merchant_id,
)
from voroute.voflow.dispatcher import get_job

PASSWORD = "longpassword"
ORDER = {
    "order_id": "ORD-BRAND",
    "customer_name": "Asha",
    "phone": "+919876543210",
    "amount": 499.0,
    "cod": True,
}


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


def _script_for(email: str) -> str:
    user = find_user_by_email(email)
    assert user is not None
    board = dashboard_for(user.merchant_id)
    assert board.orders
    job_id = board.orders[0].job_id
    assert job_id is not None
    stored = get_job(job_id)
    assert stored is not None
    return stored.script


def test_orders_payload_still_has_five_fields() -> None:
    assert set(Order.model_fields) == {
        "order_id",
        "customer_name",
        "phone",
        "amount",
        "cod",
    }


def test_migration_adds_brand_name() -> None:
    with session_factory()() as session:
        columns = {
            column["name"] for column in inspect(session.get_bind()).get_columns("merchants")
        }
    assert "brand_name" in columns
    assert merchant_brand_name(ensure_pilot_merchant()) == ""


def test_signup_stores_the_brand_and_the_call_uses_it() -> None:
    client = _client()
    token = _signup(client, "brand@shop.example", "Kora")
    user = find_user_by_email("brand@shop.example")
    assert user is not None
    assert merchant_brand_name(user.merchant_id) == "Kora"
    board = client.get("/app")
    assert 'name="brand_name"' in board.text
    assert 'value="Kora"' in board.text

    queued = client.post(
        "/orders",
        json={**ORDER, "brand_name": "Not This Brand"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert queued.status_code == 200
    script = _script_for("brand@shop.example")
    assert "Main Kora ki taraf se baat kar raha hoon." in script
    assert "Not This Brand" not in script
    assert "499 rupaye" in script
    assert "₹" not in script


def test_dashboard_can_clear_the_brand_and_later_calls_fall_back() -> None:
    client = _client()
    token = _signup(client, "clear@shop.example", "Kora")
    page = client.get("/app")
    saved = client.post(
        "/app/brand",
        data={"brand_name": "", "csrf_token": _csrf(page.text)},
        follow_redirects=False,
    )
    assert saved.status_code == 303
    assert saved.headers["location"].endswith("/app")
    user = find_user_by_email("clear@shop.example")
    assert user is not None
    assert merchant_brand_name(user.merchant_id) == ""
    cleared = client.get("/app")
    assert 'value=""' in cleared.text

    queued = client.post(
        "/orders",
        json=ORDER,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert queued.status_code == 200
    script = _script_for("clear@shop.example")
    assert "Main aapke order ke liye baat kar raha hoon." in script
    assert "ki taraf se" not in script
    assert "Kora" not in script


def test_dashboard_brand_update_stays_on_the_session_merchant() -> None:
    alpha = _client()
    beta = _client()
    _signup(alpha, "a-brand@shop.example", "Alpha")
    _signup(beta, "b-brand@shop.example", "Beta")
    user_b = find_user_by_email("b-brand@shop.example")
    assert user_b is not None
    page = alpha.get("/app")
    response = alpha.post(
        "/app/brand",
        data={
            "brand_name": "Hijack",
            "csrf_token": _csrf(page.text),
            "merchant_id": user_b.merchant_id,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    user_a = find_user_by_email("a-brand@shop.example")
    assert user_a is not None
    assert merchant_brand_name(user_a.merchant_id) == "Hijack"
    assert merchant_brand_name(user_b.merchant_id) == "Beta"


def test_brand_update_requires_csrf_and_a_session() -> None:
    anonymous = _client()
    denied = anonymous.post(
        "/app/brand",
        data={"brand_name": "Kora", "csrf_token": "missing-session"},
        follow_redirects=False,
    )
    assert denied.status_code == 302
    assert denied.headers["location"].endswith("/login")

    client = _client()
    _signup(client, "csrf-brand@shop.example", "Kora")
    missing = client.post("/app/brand", data={"brand_name": "Other"})
    assert missing.status_code == 400
    user = find_user_by_email("csrf-brand@shop.example")
    assert user is not None
    assert merchant_brand_name(user.merchant_id) == "Kora"


def test_pilot_orders_use_the_no_brand_greeting() -> None:
    client = TestClient(app)
    queued = client.post(
        "/orders",
        json={**ORDER, "order_id": "ORD-PILOT-BRAND"},
        headers={"Authorization": "Bearer test-key"},
    )
    assert queued.status_code == 200
    merchant_id = order_merchant_id("ORD-PILOT-BRAND")
    assert merchant_id == ensure_pilot_merchant()
    board = dashboard_for(merchant_id)
    job_id = board.orders[0].job_id
    assert job_id is not None
    stored = get_job(job_id)
    assert stored is not None
    assert "Main aapke order ke liye baat kar raha hoon." in stored.script
    assert "Pilot" not in stored.script
