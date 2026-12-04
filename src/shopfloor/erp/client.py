"""The MCP server's client for the ERP orders service.

It can do exactly one thing: ``POST /orders`` under a fixed identity. It is configured with the
orders service's URL only; it has no method, setting or argument that reaches ``/grants``, and it
never sees the grant key. A grant token can only arrive as a string handed to it by the caller.
"""

from __future__ import annotations

from typing import Any

import httpx

from shopfloor.erp.decisions import OrderRule, Refusal


class OrdersClient:
    def __init__(
        self, base_url: str, identity: str, transport: httpx.AsyncBaseTransport | None = None
    ):
        self._base_url = base_url.rstrip("/")
        self.identity = identity
        self._transport = transport

    async def create_order(self, order: dict[str, Any], grant_token: str | None) -> dict[str, Any]:
        body = {k: v for k, v in order.items() if v is not None}
        body["requested_by"] = self.identity
        if grant_token is not None:
            body["grant"] = grant_token
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, transport=self._transport, timeout=10.0
            ) as http:
                r = await http.post("/orders", json=body)
        except httpx.HTTPError as e:
            return Refusal(
                OrderRule.ERP_UNREACHABLE, f"ERP orders service at {self._base_url}: {e!r}"
            ).to_dict()
        try:
            data = r.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or "accepted" not in data:
            return Refusal(
                OrderRule.ERP_UNREACHABLE, f"unexpected ERP response, HTTP {r.status_code}"
            ).to_dict()
        return data
