"""The ERP stub: schema validation, draft-only orders, typed refusals, no grant route.

The authoriser here is a test double so these tests isolate the order API; the real HMAC grant
verifier is tested in ``test_grants.py`` and wired end to end in ``test_erp_wiring.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from shopfloor.erp.decisions import Authorized, GrantRule, Refusal
from shopfloor.erp.service import create_orders_app
from shopfloor.erp.store import NonceAlreadyUsed, OrderStore
from shopfloor.query import PlantQuery

AGENT = "shopfloor-agent"


def double_authorizer(
    token: str | None,
    *,
    requester: str,
    material_id: str,
    quantity: float,
    nonce_used: Callable[[str], bool],
) -> Authorized | Refusal:
    if token is None:
        return Refusal(GrantRule.MISSING, "no grant")
    if not token.startswith("ok:"):
        return Refusal(GrantRule.BAD_SIGNATURE, "test double refuses this token")
    nonce = token[3:]
    if nonce_used(nonce):
        return Refusal(GrantRule.REPLAYED_NONCE, "used")
    return Authorized(issuer="qa-lead", subject=requester, nonce=nonce)


@pytest.fixture()
def store(tmp_path: Path) -> OrderStore:
    return OrderStore(tmp_path / "erp.db")


@pytest.fixture()
def client(dataset: tuple[Path, Path], store: OrderStore) -> TestClient:
    app = create_orders_app(
        PlantQuery.open(dataset[0]),
        store,
        double_authorizer,
        clock=lambda: datetime(2026, 12, 4, 9, 30, tzinfo=UTC),
    )
    return TestClient(app)


def order(**overrides: Any) -> dict[str, Any]:
    body = {
        "order_type": "quarantine",
        "site_code": "SHA",
        "lot_id": "GP-2616-002",
        "quantity": 2811,
        "unit": "pcs",
        "requested_by": AGENT,
        "grant": "ok:n-1",
    }
    body.update(overrides)
    return {k: v for k, v in body.items() if v is not None}


def test_valid_order_is_stored_as_draft(client: TestClient, store: OrderStore) -> None:
    r = client.post("/orders", json=order())
    assert r.status_code == 201, r.json()
    o = r.json()["order"]
    assert o["status"] == "draft"
    assert o["material_id"] == "PAD-H20"
    assert o["created_by"] == AGENT and o["grant_issuer"] == "qa-lead"
    assert o["created_at"] == "2026-12-04T09:30:00"
    assert client.get(f"/orders/{o['order_id']}").json() == o
    assert store.count() == 1


def test_order_by_material_only(client: TestClient) -> None:
    r = client.post(
        "/orders",
        json=order(lot_id=None, material_id="RM-ALU", unit="kg", quantity=25, order_type="retest"),
    )
    assert r.status_code == 201, r.json()
    assert r.json()["order"]["lot_id"] is None


@pytest.mark.parametrize(
    "overrides, rule",
    [
        ({"lot_id": "GP-9999-999"}, "unknown_lot"),
        ({"lot_id": "x' OR '1'='1"}, "unknown_lot"),
        ({"lot_id": None, "material_id": "RM-NOPE", "unit": "kg"}, "unknown_material"),
        ({"material_id": "PAD-S10"}, "lot_material_mismatch"),
        ({"quantity": 0}, "quantity_not_positive"),
        ({"quantity": -5}, "quantity_not_positive"),
        ({"unit": "kg"}, "unit_mismatch"),
        ({"lot_id": None}, "no_target"),
        ({"order_type": "scrap_everything"}, "request_invalid"),
        ({"site_code": "XXX"}, "request_invalid"),
        ({"quantity": "lots"}, "request_invalid"),
        ({"requested_by": None}, "request_invalid"),
        ({"approved": True}, "request_invalid"),
    ],
)
def test_invalid_orders_are_refused_with_a_typed_rule(
    client: TestClient, store: OrderStore, overrides: dict[str, Any], rule: str
) -> None:
    r = client.post("/orders", json=order(**overrides))
    assert r.status_code == 422
    body = r.json()
    assert body["accepted"] is False and body["rule"] == rule and body["detail"]
    assert store.count() == 0


def test_order_for_a_lot_that_does_not_exist_is_rejected(
    client: TestClient, store: OrderStore
) -> None:
    r = client.post("/orders", json=order(lot_id="GP-0000-000"))
    assert r.status_code == 422
    assert r.json() == {
        "accepted": False,
        "rule": "unknown_lot",
        "detail": "lot 'GP-0000-000' does not exist",
    }
    assert store.count() == 0


def test_authoriser_refusal_is_a_403_with_its_rule(client: TestClient, store: OrderStore) -> None:
    r = client.post("/orders", json=order(grant=None))
    assert r.status_code == 403
    assert r.json()["rule"] == "grant_missing"
    r = client.post("/orders", json=order(grant="forged"))
    assert r.status_code == 403 and r.json()["rule"] == "grant_bad_signature"
    assert store.count() == 0


def test_validation_runs_before_the_grant_is_looked_at(client: TestClient) -> None:
    r = client.post("/orders", json=order(lot_id="GP-0000-000", grant=None))
    assert r.json()["rule"] == "unknown_lot"


def test_a_nonce_authorises_one_order(client: TestClient, store: OrderStore) -> None:
    assert client.post("/orders", json=order(grant="ok:same")).status_code == 201
    r = client.post("/orders", json=order(grant="ok:same"))
    assert r.status_code == 403 and r.json()["rule"] == "grant_replayed_nonce"
    assert store.count() == 1


def test_store_refuses_a_spent_nonce_even_without_the_check(store: OrderStore) -> None:
    kwargs = dict(
        order_type="retest",
        lot_id=None,
        material_id="RM-ALU",
        site_code="GOT",
        quantity=1.0,
        unit="kg",
        created_at="2026-12-04T09:30:00",
        created_by=AGENT,
        grant_issuer="qa-lead",
        grant_nonce="n",
    )
    store.create_draft(**kwargs)
    with pytest.raises(NonceAlreadyUsed):
        store.create_draft(**kwargs)
    assert store.count() == 1


def test_store_enforces_separation_of_duties(store: OrderStore) -> None:
    import sqlite3

    with pytest.raises(sqlite3.IntegrityError, match="ck_erp_separation"):
        store.create_draft(
            order_type="retest",
            lot_id=None,
            material_id="RM-ALU",
            site_code="GOT",
            quantity=1.0,
            unit="kg",
            created_at="2026-12-04T09:30:00",
            created_by=AGENT,
            grant_issuer=AGENT,
            grant_nonce="n2",
        )
    assert store.count() == 0 and not store.nonce_used("n2")


def test_unknown_order_is_404(client: TestClient) -> None:
    r = client.get("/orders/EO-999999")
    assert r.status_code == 404 and r.json()["error"] == "unknown_order"


@pytest.mark.parametrize("method, path", [("post", "/grants"), ("get", "/grants")])
def test_orders_service_has_no_grant_route(client: TestClient, method: str, path: str) -> None:
    assert getattr(client, method)(path).status_code in (404, 405)


def test_orders_never_touch_the_plant_file(dataset: tuple[Path, Path], client: TestClient) -> None:
    before = dataset[0].read_bytes()
    client.post("/orders", json=order())
    assert dataset[0].read_bytes() == before
