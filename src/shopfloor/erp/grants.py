"""Signed approval grants: HMAC-SHA256 over a canonical payload.

A grant says: *issuer* lets *subject* order up to *max_quantity* of *material_id* until
*expires_at*, once (*nonce*). Its token is ``v1.<payload>.<signature>``, both parts base64url
without padding; the payload is JSON with sorted keys and no whitespace, and the signature is
HMAC-SHA256 over ``v1.<payload>`` with the key from ``SHOPFLOOR_GRANT_KEY``.

The key has no default and is never in git: :func:`load_grant_key` raises if it is missing or
shorter than :data:`MIN_KEY_LENGTH`, and both ERP processes call it before they start. The agent's
MCP server never loads it and is never given the grants URL.

:class:`GrantVerifier` applies the rules of :class:`~shopfloor.erp.decisions.GrantRule` in that
order and returns either :class:`~shopfloor.erp.decisions.Authorized` or a
:class:`~shopfloor.erp.decisions.Refusal` naming the rule. The agent's identity can never be an
issuer, whoever signed the token.

Limits of this stub, stated rather than hidden: the key is symmetric, so any process holding it
can sign as any issuer; the issuer field is a claim protected only by keeping the key away from
the agent. ``POST /grants`` does not authenticate the human who asks for a grant.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import time
from typing import Any

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from shopfloor.erp.decisions import Authorized, GrantRule, OrderRule, Refusal

KEY_ENV = "SHOPFLOOR_GRANT_KEY"
MIN_KEY_LENGTH = 32
AGENT_IDENTITY = "shopfloor-agent"
VERSION = "v1"
MAX_TTL_SECONDS = 24 * 3600
FIELDS = ("expires_at", "issuer", "material_id", "max_quantity", "nonce", "subject")
_B64 = re.compile(r"^[A-Za-z0-9_-]+$")
_NONCE = re.compile(r"^[0-9a-f]{32}$")


class GrantKeyError(RuntimeError):
    """``SHOPFLOOR_GRANT_KEY`` is missing or too short; the process must not start."""


def load_grant_key(env: Mapping[str, str] | None = None) -> bytes:
    value = (os.environ if env is None else env).get(KEY_ENV, "")
    if not value:
        raise GrantKeyError(f"{KEY_ENV} is not set; refusing to start without a grant key")
    if len(value) < MIN_KEY_LENGTH:
        raise GrantKeyError(f"{KEY_ENV} is shorter than {MIN_KEY_LENGTH} characters")
    return value.encode()


def normalise_identity(identity: str) -> str:
    return identity.strip().casefold()


@dataclass(frozen=True)
class Grant:
    issuer: str
    subject: str
    material_id: str
    max_quantity: float
    expires_at: int
    nonce: str


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    if not _B64.match(text):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def canonical_payload(grant: Grant) -> bytes:
    return json.dumps(
        asdict(grant), sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode()


def sign(grant: Grant, key: bytes) -> str:
    """Serialise and sign a grant. Callers decide who may sign; see :class:`GrantIssuer`."""
    head = f"{VERSION}.{_b64(canonical_payload(grant))}"
    mac = hmac.new(key, head.encode(), hashlib.sha256).digest()
    return f"{head}.{_b64(mac)}"


def _parse(token: str) -> tuple[str, bytes, bytes]:
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != VERSION:
        raise ValueError(f"expected {VERSION}.<payload>.<signature>")
    return f"{parts[0]}.{parts[1]}", _unb64(parts[1]), _unb64(parts[2])


def _decode(payload: bytes) -> Grant:
    data = json.loads(payload.decode("ascii"))
    if not isinstance(data, dict) or tuple(sorted(data)) != FIELDS:
        raise ValueError(f"payload must have exactly the fields {', '.join(FIELDS)}")
    for name in ("issuer", "subject", "material_id", "nonce"):
        if not isinstance(data[name], str) or not data[name].strip():
            raise ValueError(f"{name} must be a non-empty string")
    if not _NONCE.match(data["nonce"]):
        raise ValueError("nonce must be 32 lowercase hex characters")
    q = data["max_quantity"]
    if isinstance(q, bool) or not isinstance(q, int | float) or not math.isfinite(q) or q <= 0:
        raise ValueError("max_quantity must be a positive number")
    if isinstance(data["expires_at"], bool) or not isinstance(data["expires_at"], int):
        raise ValueError("expires_at must be an integer epoch second")
    grant = Grant(**data)
    if canonical_payload(grant) != payload:
        raise ValueError("payload is not in canonical form")
    return grant


class GrantVerifier:
    """Checks a token against the key, the forbidden issuers, the clock and the order's scope."""

    def __init__(
        self,
        key: bytes,
        *,
        agent_identities: Iterable[str] = (AGENT_IDENTITY,),
        clock: Callable[[], float] = time.time,
    ) -> None:
        if len(key) < MIN_KEY_LENGTH:
            raise GrantKeyError(f"grant key shorter than {MIN_KEY_LENGTH} bytes")
        self._key = key
        self._agents = frozenset(normalise_identity(a) for a in agent_identities)
        self._clock = clock

    def __call__(
        self,
        token: str | None,
        *,
        requester: str,
        material_id: str,
        quantity: float,
        nonce_used: Callable[[str], bool],
    ) -> Authorized | Refusal:
        if token is None or not token.strip():
            return Refusal(GrantRule.MISSING, "the order carries no grant")
        try:
            head, payload, mac = _parse(token.strip())
        except ValueError as e:
            return Refusal(GrantRule.MALFORMED, f"grant token is malformed: {e}")
        expected = hmac.new(self._key, head.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, mac):
            return Refusal(GrantRule.BAD_SIGNATURE, "grant signature does not verify")
        try:
            grant = _decode(payload)
        except (ValueError, UnicodeDecodeError, TypeError) as e:
            return Refusal(GrantRule.MALFORMED, f"grant payload is malformed: {e}")
        issuer = normalise_identity(grant.issuer)
        if issuer in self._agents:
            return Refusal(
                GrantRule.ISSUER_IS_AGENT,
                f"issuer {grant.issuer!r} is the agent's identity; the agent may never approve "
                "its own orders",
            )
        if issuer == normalise_identity(requester):
            return Refusal(
                GrantRule.ISSUER_IS_REQUESTER,
                f"issuer {grant.issuer!r} is the requester; approval needs a different identity",
            )
        if self._clock() >= grant.expires_at:
            return Refusal(GrantRule.EXPIRED, f"grant expired at epoch {grant.expires_at}")
        if normalise_identity(grant.subject) != normalise_identity(requester):
            return Refusal(
                GrantRule.WRONG_SUBJECT,
                f"grant is for {grant.subject!r}, the order is requested by {requester!r}",
            )
        if grant.material_id != material_id:
            return Refusal(
                GrantRule.WRONG_MATERIAL,
                f"grant covers material {grant.material_id!r}, the order is for {material_id!r}",
            )
        if quantity > grant.max_quantity:
            return Refusal(
                GrantRule.QUANTITY_EXCEEDED,
                f"order quantity {quantity} exceeds the grant's {grant.max_quantity}",
            )
        if nonce_used(grant.nonce):
            return Refusal(GrantRule.REPLAYED_NONCE, "this grant has already been used")
        return Authorized(issuer=grant.issuer, subject=grant.subject, nonce=grant.nonce)


class GrantIssuer:
    """Signs grants for human approvers. Refuses to issue in the agent's name."""

    def __init__(
        self,
        key: bytes,
        *,
        agent_identities: Iterable[str] = (AGENT_IDENTITY,),
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._key = key
        self._agents = frozenset(normalise_identity(a) for a in agent_identities)
        self._clock = clock

    def issue(
        self, *, issuer: str, subject: str, material_id: str, max_quantity: float, ttl_seconds: int
    ) -> str | Refusal:
        if normalise_identity(issuer) in self._agents:
            return Refusal(
                GrantRule.ISSUER_IS_AGENT, f"{issuer!r} is the agent's identity and cannot issue"
            )
        if normalise_identity(issuer) == normalise_identity(subject):
            return Refusal(GrantRule.ISSUER_IS_REQUESTER, "an identity cannot grant to itself")
        grant = Grant(
            issuer=issuer,
            subject=subject,
            material_id=material_id,
            max_quantity=float(max_quantity),
            expires_at=int(self._clock()) + ttl_seconds,
            nonce=secrets.token_hex(16),
        )
        return sign(grant, self._key)


class GrantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issuer: str = Field(min_length=1, max_length=64)
    subject: str = Field(min_length=1, max_length=64)
    material_id: str = Field(min_length=1, max_length=64)
    max_quantity: float = Field(gt=0, allow_inf_nan=False)
    ttl_seconds: int = Field(default=3600, ge=1, le=MAX_TTL_SECONDS)


def create_grants_app(issuer: GrantIssuer) -> FastAPI:
    """``POST /grants``: the approver's endpoint. Own port; never give it to the agent."""
    app = FastAPI(title="shopfloor ERP stub: grants", docs_url=None, redoc_url=None)

    @app.exception_handler(RequestValidationError)
    async def invalid(_request: Any, exc: RequestValidationError) -> JSONResponse:
        fields = sorted({".".join(str(p) for p in e["loc"][1:]) for e in exc.errors()})
        refusal = Refusal(OrderRule.REQUEST_INVALID, f"malformed request: {', '.join(fields)}")
        return JSONResponse(status_code=422, content=refusal.to_dict())

    @app.post("/grants", status_code=201)
    def create_grant(req: GrantRequest) -> Any:
        token = issuer.issue(**req.model_dump())
        if isinstance(token, Refusal):
            return JSONResponse(status_code=403, content=token.to_dict())
        return {"token": token}

    return app
