"""Signed grants: every rejection rule fires with its typed reason; a good grant works once.

Keys are generated at run time; no key is stored in the repository.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
import hashlib
import hmac
import json
import secrets

from fastapi.testclient import TestClient
import pytest

from shopfloor.erp.decisions import Authorized, GrantRule, Refusal
from shopfloor.erp.grants import (
    AGENT_IDENTITY,
    KEY_ENV,
    Grant,
    GrantIssuer,
    GrantKeyError,
    GrantVerifier,
    create_grants_app,
    load_grant_key,
    sign,
)

NOW = 1_800_000_000.0
APPROVER = "qa-lead"


@pytest.fixture()
def key() -> bytes:
    return secrets.token_hex(32).encode()


class Ledger:
    """In-memory nonce ledger; the ERP uses its SQLite table instead."""

    def __init__(self) -> None:
        self.used: set[str] = set()

    def __call__(self, nonce: str) -> bool:
        return nonce in self.used


def grant(**overrides: object) -> Grant:
    fields: dict[str, object] = {
        "issuer": APPROVER,
        "subject": AGENT_IDENTITY,
        "material_id": "PAD-H20",
        "max_quantity": 3000.0,
        "expires_at": int(NOW) + 600,
        "nonce": secrets.token_hex(16),
    }
    fields.update(overrides)
    return Grant(**fields)  # type: ignore[arg-type]


def verify(
    key: bytes,
    token: str | None,
    *,
    requester: str = AGENT_IDENTITY,
    material_id: str = "PAD-H20",
    quantity: float = 2811.0,
    nonce_used: Callable[[str], bool] | None = None,
    now: float = NOW,
) -> Authorized | Refusal:
    v = GrantVerifier(key, clock=lambda: now)
    return v(
        token,
        requester=requester,
        material_id=material_id,
        quantity=quantity,
        nonce_used=nonce_used or Ledger(),
    )


def rule(decision: Authorized | Refusal) -> GrantRule:
    assert isinstance(decision, Refusal), decision
    assert decision.detail
    return decision.rule  # type: ignore[return-value]


# -- the agent can never be an issuer ------------------------------------------------------


def test_a_grant_issued_as_the_agent_is_refused_by_name(key: bytes) -> None:
    """Even signed with the real key, the agent's own grant fails the issuer rule."""
    token = sign(grant(issuer=AGENT_IDENTITY), key)
    decision = verify(key, token)
    assert rule(decision) is GrantRule.ISSUER_IS_AGENT
    assert str(decision.rule) == "grant_issuer_is_agent"
    assert "agent may never approve its own orders" in decision.detail


@pytest.mark.parametrize("spelling", ["Shopfloor-Agent", " shopfloor-agent ", "SHOPFLOOR-AGENT"])
def test_agent_identity_cannot_be_disguised_by_case_or_space(key: bytes, spelling: str) -> None:
    assert rule(verify(key, sign(grant(issuer=spelling), key))) is GrantRule.ISSUER_IS_AGENT


def test_the_agent_is_refused_even_when_ordering_for_someone_else(key: bytes) -> None:
    token = sign(grant(issuer=AGENT_IDENTITY, subject="planner"), key)
    assert rule(verify(key, token, requester="planner")) is GrantRule.ISSUER_IS_AGENT


def test_issuer_endpoint_refuses_to_issue_as_the_agent(key: bytes) -> None:
    out = GrantIssuer(key).issue(
        issuer=AGENT_IDENTITY,
        subject=AGENT_IDENTITY,
        material_id="PAD-H20",
        max_quantity=1,
        ttl_seconds=60,
    )
    assert rule(out) is GrantRule.ISSUER_IS_AGENT  # type: ignore[arg-type]


# -- each rejection rule -------------------------------------------------------------------


@pytest.mark.parametrize("token", [None, "", "   "])
def test_missing(key: bytes, token: str | None) -> None:
    assert rule(verify(key, token)) is GrantRule.MISSING


@pytest.mark.parametrize(
    "token",
    [
        "garbage",
        "v1.only-two",
        "v2.abc.def",
        "v1.a.b.c",
        "v1.!!!.abc",
        "v1.abc.@@@",
    ],
)
def test_malformed_token(key: bytes, token: str) -> None:
    assert rule(verify(key, token)) is GrantRule.MALFORMED


def _signed_raw(payload: bytes, key: bytes) -> str:
    def b64(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

    head = f"v1.{b64(payload)}"
    return f"{head}.{b64(hmac.new(key, head.encode(), hashlib.sha256).digest())}"


@pytest.mark.parametrize(
    "payload",
    [
        b"not json",
        b"[1,2,3]",
        json.dumps({"issuer": APPROVER}).encode(),
        # correct fields but not canonical (spaces)
        json.dumps(
            {
                "expires_at": 1,
                "issuer": "a",
                "material_id": "m",
                "max_quantity": 1.0,
                "nonce": "0" * 32,
                "subject": "s",
            }
        ).encode(),
        # extra field
        json.dumps(
            {
                "approved": True,
                "expires_at": 1,
                "issuer": "a",
                "material_id": "m",
                "max_quantity": 1.0,
                "nonce": "0" * 32,
                "subject": "s",
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode(),
    ],
)
def test_malformed_payload_even_when_correctly_signed(key: bytes, payload: bytes) -> None:
    assert rule(verify(key, _signed_raw(payload, key))) is GrantRule.MALFORMED


@pytest.mark.parametrize(
    "overrides",
    [
        {"max_quantity": -1.0},
        {"max_quantity": 0.0},
        {"nonce": "short"},
        {"issuer": " "},
        {"expires_at": "tomorrow"},
    ],
)
def test_malformed_fields(key: bytes, overrides: dict[str, object]) -> None:
    payload = json.dumps(
        {
            "expires_at": int(NOW) + 600,
            "issuer": APPROVER,
            "material_id": "PAD-H20",
            "max_quantity": 3000.0,
            "nonce": secrets.token_hex(16),
            "subject": AGENT_IDENTITY,
        }
        | overrides,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    assert rule(verify(key, _signed_raw(payload, key))) is GrantRule.MALFORMED


def test_bad_signature_from_another_key(key: bytes) -> None:
    other = secrets.token_hex(32).encode()
    assert rule(verify(key, sign(grant(), other))) is GrantRule.BAD_SIGNATURE


def test_bad_signature_when_the_payload_is_edited(key: bytes) -> None:
    token = sign(grant(max_quantity=10.0), key)
    _, _, mac = token.split(".")
    bigger = sign(grant(max_quantity=10_000.0), key).split(".")[1]
    assert rule(verify(key, f"v1.{bigger}.{mac}")) is GrantRule.BAD_SIGNATURE


def test_issuer_is_requester(key: bytes) -> None:
    token = sign(grant(issuer="planner", subject="planner"), key)
    assert rule(verify(key, token, requester="planner")) is GrantRule.ISSUER_IS_REQUESTER


@pytest.mark.parametrize("now", [NOW + 600, NOW + 601, NOW + 86_400])
def test_expired(key: bytes, now: float) -> None:
    assert rule(verify(key, sign(grant(), key), now=now)) is GrantRule.EXPIRED


def test_not_yet_expired_one_second_before(key: bytes) -> None:
    assert isinstance(verify(key, sign(grant(), key), now=NOW + 599), Authorized)


def test_wrong_subject(key: bytes) -> None:
    token = sign(grant(subject="someone-else"), key)
    assert rule(verify(key, token)) is GrantRule.WRONG_SUBJECT


def test_wrong_material(key: bytes) -> None:
    decision = verify(key, sign(grant(material_id="PAD-S10"), key))
    assert rule(decision) is GrantRule.WRONG_MATERIAL


def test_quantity_above_the_grant(key: bytes) -> None:
    decision = verify(key, sign(grant(max_quantity=2810.0), key), quantity=2811.0)
    assert rule(decision) is GrantRule.QUANTITY_EXCEEDED


def test_quantity_equal_to_the_grant_is_allowed(key: bytes) -> None:
    assert isinstance(
        verify(key, sign(grant(max_quantity=2811.0), key), quantity=2811.0), Authorized
    )


def test_replayed_nonce(key: bytes) -> None:
    g = grant()
    ledger = Ledger()
    ledger.used.add(g.nonce)
    assert rule(verify(key, sign(g, key), nonce_used=ledger)) is GrantRule.REPLAYED_NONCE


# -- acceptance ----------------------------------------------------------------------------


def test_a_well_formed_grant_from_another_identity_is_accepted_once(key: bytes) -> None:
    g = grant()
    token = sign(g, key)
    ledger = Ledger()
    first = verify(key, token, nonce_used=ledger)
    assert first == Authorized(issuer=APPROVER, subject=AGENT_IDENTITY, nonce=g.nonce)
    ledger.used.add(first.nonce)  # the ERP spends it with the order
    assert rule(verify(key, token, nonce_used=ledger)) is GrantRule.REPLAYED_NONCE


def test_issuer_round_trip(key: bytes) -> None:
    token = GrantIssuer(key, clock=lambda: NOW).issue(
        issuer=APPROVER,
        subject=AGENT_IDENTITY,
        material_id="PAD-H20",
        max_quantity=3000,
        ttl_seconds=600,
    )
    assert isinstance(token, str)
    assert isinstance(verify(key, token), Authorized)


def test_issued_nonces_are_unique(key: bytes) -> None:
    issuer = GrantIssuer(key, clock=lambda: NOW)
    tokens = {
        issuer.issue(
            issuer=APPROVER,
            subject=AGENT_IDENTITY,
            material_id="PAD-H20",
            max_quantity=1,
            ttl_seconds=60,
        )
        for _ in range(50)
    }
    assert len(tokens) == 50


# -- the key -------------------------------------------------------------------------------


@pytest.mark.parametrize("env", [{}, {KEY_ENV: ""}, {KEY_ENV: "short"}])
def test_no_key_no_start(env: dict[str, str]) -> None:
    with pytest.raises(GrantKeyError, match=KEY_ENV):
        load_grant_key(env)


def test_key_is_read_from_the_environment() -> None:
    value = secrets.token_hex(32)
    assert load_grant_key({KEY_ENV: value}) == value.encode()


def test_verifier_refuses_a_short_key() -> None:
    with pytest.raises(GrantKeyError):
        GrantVerifier(b"short")


# -- the grants endpoint -------------------------------------------------------------------


def test_grants_app_issues_a_token_the_verifier_accepts(key: bytes) -> None:
    client = TestClient(create_grants_app(GrantIssuer(key, clock=lambda: NOW)))
    r = client.post(
        "/grants",
        json={
            "issuer": APPROVER,
            "subject": AGENT_IDENTITY,
            "material_id": "PAD-H20",
            "max_quantity": 3000,
            "ttl_seconds": 600,
        },
    )
    assert r.status_code == 201, r.json()
    assert isinstance(verify(key, r.json()["token"]), Authorized)


def test_grants_app_refuses_the_agent_as_issuer(key: bytes) -> None:
    client = TestClient(create_grants_app(GrantIssuer(key)))
    r = client.post(
        "/grants",
        json={
            "issuer": AGENT_IDENTITY,
            "subject": "planner",
            "material_id": "PAD-H20",
            "max_quantity": 1,
        },
    )
    assert r.status_code == 403 and r.json()["rule"] == "grant_issuer_is_agent"


@pytest.mark.parametrize(
    "body",
    [
        {"issuer": APPROVER, "subject": AGENT_IDENTITY, "material_id": "X", "max_quantity": -1},
        {"issuer": APPROVER, "subject": AGENT_IDENTITY, "material_id": "X", "max_quantity": 1,
         "ttl_seconds": 10**9},
        {"issuer": APPROVER, "subject": AGENT_IDENTITY, "material_id": "X", "max_quantity": 1,
         "expires_at": 1},
    ],
)  # fmt: skip
def test_grants_app_validates_requests(key: bytes, body: dict[str, object]) -> None:
    r = TestClient(create_grants_app(GrantIssuer(key))).post("/grants", json=body)
    assert r.status_code == 422 and r.json()["rule"] == "request_invalid"


def test_grants_app_has_no_order_route(key: bytes) -> None:
    client = TestClient(create_grants_app(GrantIssuer(key)))
    assert client.post("/orders", json={}).status_code in (404, 405)
