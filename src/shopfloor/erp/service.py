"""The ERP orders API: ``POST /orders`` and ``GET /orders/{order_id}``.

There is deliberately no grant-issuing route here. Grants are issued by a different application
(:func:`shopfloor.erp.grants.create_grants_app`) on a different port; the agent's MCP server is
configured with this service's URL only.

Every order is checked in this order, and the first failure is returned as a typed refusal:

1. the request is well-formed (HTTP 422, ``request_invalid``);
2. it names a real lot and/or material, consistent with each other, with a positive quantity in
   the material's unit (HTTP 422, an :class:`~shopfloor.erp.decisions.OrderRule`);
3. its grant passes the authoriser (HTTP 403, the authoriser's rule).

Only then is it stored, always as ``draft``, and the grant's nonce spent in the same transaction.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import math
from typing import Any, Protocol

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from shopfloor.erp.decisions import Authorized, GrantRule, OrderRule, Refusal
from shopfloor.erp.store import NonceAlreadyUsed, OrderStore
from shopfloor.query import PlantQuery
from shopfloor.schema import ERP_ORDER_TYPES, SITES


class Authorizer(Protocol):
    def __call__(
        self,
        token: str | None,
        *,
        requester: str,
        material_id: str,
        quantity: float,
        nonce_used: Callable[[str], bool],
    ) -> Authorized | Refusal: ...


class OrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_type: str = Field(description="quarantine, retest, rework, ... (see schema)")
    site_code: str
    quantity: float
    unit: str
    requested_by: str = Field(min_length=1, max_length=64)
    lot_id: str | None = Field(default=None, max_length=64)
    material_id: str | None = Field(default=None, max_length=64)
    grant: str | None = Field(default=None, max_length=4096)


def utc_now() -> datetime:
    return datetime.now(UTC)


def _refuse(status: int, refusal: Refusal) -> JSONResponse:
    return JSONResponse(status_code=status, content=refusal.to_dict())


def validate_order(plant: PlantQuery, req: OrderRequest) -> tuple[str, Refusal | None]:
    """Check the order against the plant schema; return the material it is for, or a refusal."""
    if req.order_type not in ERP_ORDER_TYPES:
        return "", Refusal(OrderRule.REQUEST_INVALID, f"unknown order_type {req.order_type!r}")
    if req.site_code not in SITES:
        return "", Refusal(OrderRule.REQUEST_INVALID, f"unknown site_code {req.site_code!r}")
    if req.lot_id is None and req.material_id is None:
        return "", Refusal(OrderRule.NO_TARGET, "an order must name a lot_id or a material_id")
    material_id = req.material_id
    if req.lot_id is not None:
        lot_material = plant.lot_material(req.lot_id)
        if lot_material is None:
            return "", Refusal(OrderRule.UNKNOWN_LOT, f"lot {req.lot_id!r} does not exist")
        if material_id is not None and material_id != lot_material:
            return "", Refusal(
                OrderRule.LOT_MATERIAL_MISMATCH,
                f"lot {req.lot_id!r} is material {lot_material!r}, not {material_id!r}",
            )
        material_id = lot_material
    assert material_id is not None
    unit = plant.material_unit(material_id)
    if unit is None:
        return "", Refusal(OrderRule.UNKNOWN_MATERIAL, f"material {material_id!r} does not exist")
    if not math.isfinite(req.quantity) or req.quantity <= 0:
        return "", Refusal(
            OrderRule.QUANTITY_NOT_POSITIVE, f"quantity must be > 0, not {req.quantity}"
        )
    if req.unit != unit:
        return "", Refusal(
            OrderRule.UNIT_MISMATCH,
            f"material {material_id!r} is counted in {unit}, not {req.unit}",
        )
    return material_id, None


def create_orders_app(
    plant: PlantQuery,
    store: OrderStore,
    authorize: Authorizer,
    clock: Callable[[], datetime] = utc_now,
) -> FastAPI:
    app = FastAPI(title="shopfloor ERP stub: orders", docs_url=None, redoc_url=None)

    @app.exception_handler(RequestValidationError)
    async def invalid(_request: Any, exc: RequestValidationError) -> JSONResponse:
        fields = sorted({".".join(str(p) for p in e["loc"][1:]) for e in exc.errors()})
        return _refuse(
            422, Refusal(OrderRule.REQUEST_INVALID, f"malformed request: {', '.join(fields)}")
        )

    @app.post("/orders", status_code=201)
    def create_order(req: OrderRequest) -> Any:
        material_id, refusal = validate_order(plant, req)
        if refusal is not None:
            return _refuse(422, refusal)
        decision = authorize(
            req.grant,
            requester=req.requested_by,
            material_id=material_id,
            quantity=req.quantity,
            nonce_used=store.nonce_used,
        )
        if isinstance(decision, Refusal):
            return _refuse(403, decision)
        try:
            order = store.create_draft(
                order_type=req.order_type,
                lot_id=req.lot_id,
                material_id=material_id,
                site_code=req.site_code,
                quantity=req.quantity,
                unit=req.unit,
                created_at=clock().strftime("%Y-%m-%dT%H:%M:%S"),
                created_by=req.requested_by,
                grant_issuer=decision.issuer,
                grant_nonce=decision.nonce,
            )
        except NonceAlreadyUsed:
            return _refuse(
                403, Refusal(GrantRule.REPLAYED_NONCE, "this grant has already been used")
            )
        return {"accepted": True, "order": order.to_dict()}

    @app.get("/orders/{order_id}")
    def get_order(order_id: str) -> Any:
        order = store.get(order_id)
        if order is None:
            return JSONResponse(
                status_code=404, content={"error": "unknown_order", "order_id": order_id}
            )
        return order.to_dict()

    return app
