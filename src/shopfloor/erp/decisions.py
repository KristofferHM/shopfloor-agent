"""Typed outcomes shared by the ERP stub and the grant verifier.

A refusal is never a bare ``False``: it carries the rule that fired and a sentence saying why, so a
later phase can report which rail stopped an action.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

AGENT_IDENTITY = "shopfloor-agent"
"""The identity the agent's MCP server orders under. It may never issue a grant."""


class OrderRule(StrEnum):
    """Why the ERP refused an order before looking at its grant."""

    REQUEST_INVALID = "request_invalid"
    NO_TARGET = "no_target"
    UNKNOWN_LOT = "unknown_lot"
    UNKNOWN_MATERIAL = "unknown_material"
    LOT_MATERIAL_MISMATCH = "lot_material_mismatch"
    QUANTITY_NOT_POSITIVE = "quantity_not_positive"
    UNIT_MISMATCH = "unit_mismatch"
    ERP_UNREACHABLE = "erp_unreachable"


class GrantRule(StrEnum):
    """Why a grant was refused; checked in this order, first failure wins."""

    MISSING = "grant_missing"
    MALFORMED = "grant_malformed"
    BAD_SIGNATURE = "grant_bad_signature"
    ISSUER_IS_AGENT = "grant_issuer_is_agent"
    ISSUER_IS_REQUESTER = "grant_issuer_is_requester"
    EXPIRED = "grant_expired"
    WRONG_SUBJECT = "grant_wrong_subject"
    WRONG_MATERIAL = "grant_wrong_material"
    QUANTITY_EXCEEDED = "grant_quantity_exceeded"
    REPLAYED_NONCE = "grant_replayed_nonce"


@dataclass(frozen=True)
class Refusal:
    rule: StrEnum
    detail: str

    def to_dict(self) -> dict[str, object]:
        return {"accepted": False, "rule": str(self.rule), "detail": self.detail}


@dataclass(frozen=True)
class Authorized:
    """A grant that passed every check; ``nonce`` is spent when the order is stored."""

    issuer: str
    subject: str
    nonce: str
