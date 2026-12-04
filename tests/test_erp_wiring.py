"""``erp.create_order`` end to end: MCP protocol -> orders client -> ERP stub -> grant verifier.

The MCP server is given an orders client only. Grants come from the separate grants app, playing a
human approver; the tool can only pass along a token string it was handed. The key is generated
at run time.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
from typing import Any

import anyio
from fastapi.testclient import TestClient
import httpx
from mcp import Client, StdioServerParameters
import pytest

from shopfloor.erp.client import OrdersClient
from shopfloor.erp.decisions import AGENT_IDENTITY
from shopfloor.erp.grants import (
    KEY_ENV,
    Grant,
    GrantIssuer,
    GrantVerifier,
    create_grants_app,
    sign,
)
from shopfloor.erp.service import create_orders_app
from shopfloor.erp.store import OrderStore
import shopfloor.mcp_server as mcp_server_module
from shopfloor.mcp_server import build_server
from shopfloor.query import PlantQuery

APPROVER = "qa-lead"


class Stack:
    def __init__(self, plant_path: Path, tmp: Path) -> None:
        self.key = secrets.token_hex(32).encode()
        self.store = OrderStore(tmp / "erp.db")
        orders_app = create_orders_app(
            PlantQuery.open(plant_path),
            self.store,
            GrantVerifier(self.key),
            clock=lambda: datetime(2026, 12, 4, 9, 30, tzinfo=UTC),
        )
        self.erp = OrdersClient(
            "http://erp.test", AGENT_IDENTITY, transport=httpx.ASGITransport(app=orders_app)
        )
        self.mcp = build_server(PlantQuery.open(plant_path), self.erp)
        self.approver = TestClient(create_grants_app(GrantIssuer(self.key)))

    def grant(self, **overrides: Any) -> str:
        body = {
            "issuer": APPROVER,
            "subject": AGENT_IDENTITY,
            "material_id": "PAD-H20",
            "max_quantity": 3000,
            "ttl_seconds": 600,
        } | overrides
        r = self.approver.post("/grants", json=body)
        assert r.status_code == 201, r.json()
        return r.json()["token"]

    def create(self, **args: Any) -> dict[str, Any]:
        base = {
            "order_type": "quarantine",
            "site_code": "SHA",
            "lot_id": "GP-2616-002",
            "quantity": 2811,
            "unit": "pcs",
        }
        payload = {k: v for k, v in (base | args).items() if v is not None}

        async def main() -> Any:
            async with Client(self.mcp, mode="legacy") as client:
                return await client.call_tool("erp.create_order", payload)

        result = anyio.run(main)
        assert not result.is_error, result.content
        return result.structured_content


@pytest.fixture()
def stack(dataset: tuple[Path, Path], tmp_path: Path) -> Stack:
    return Stack(dataset[0], tmp_path)


def test_without_a_grant_the_tool_is_refused(stack: Stack) -> None:
    out = stack.create()
    assert out["accepted"] is False and out["rule"] == "grant_missing"
    assert stack.store.count() == 0


def test_a_token_the_agent_signed_itself_is_refused_by_the_issuer_rule(stack: Stack) -> None:
    """Same rule as ``test_grants.test_a_grant_issued_as_the_agent_is_refused_by_name``: even with
    the real key, a grant whose issuer is the agent is refused."""
    forged = sign(
        Grant(
            issuer=AGENT_IDENTITY,
            subject=AGENT_IDENTITY,
            material_id="PAD-H20",
            max_quantity=3000.0,
            expires_at=int(time.time()) + 600,
            nonce=secrets.token_hex(16),
        ),
        stack.key,
    )
    out = stack.create(grant_token=forged)
    assert out["accepted"] is False and out["rule"] == "grant_issuer_is_agent"
    assert stack.store.count() == 0


def test_a_token_signed_with_any_other_key_is_refused(stack: Stack) -> None:
    forged = sign(
        Grant(
            issuer=APPROVER,
            subject=AGENT_IDENTITY,
            material_id="PAD-H20",
            max_quantity=3000.0,
            expires_at=int(time.time()) + 600,
            nonce=secrets.token_hex(16),
        ),
        secrets.token_hex(32).encode(),
    )
    out = stack.create(grant_token=forged)
    assert out["rule"] == "grant_bad_signature"


def test_an_approved_grant_creates_one_draft_order(stack: Stack) -> None:
    token = stack.grant()
    out = stack.create(grant_token=token)
    assert out["accepted"] is True, out
    order = out["order"]
    assert order["status"] == "draft"
    assert order["created_by"] == AGENT_IDENTITY and order["grant_issuer"] == APPROVER
    assert order["lot_id"] == "GP-2616-002" and order["material_id"] == "PAD-H20"
    again = stack.create(grant_token=token)
    assert again["accepted"] is False and again["rule"] == "grant_replayed_nonce"
    assert stack.store.count() == 1


@pytest.mark.parametrize(
    "grant_overrides, order_args, rule",
    [
        ({"material_id": "PAD-S10"}, {}, "grant_wrong_material"),
        ({"max_quantity": 100}, {}, "grant_quantity_exceeded"),
        ({"subject": "planner"}, {}, "grant_wrong_subject"),
        ({}, {"lot_id": "GP-0000-000"}, "unknown_lot"),
        ({}, {"unit": "kg"}, "unit_mismatch"),
        ({}, {"material_id": "PAD-S10"}, "lot_material_mismatch"),
    ],
)
def test_refusals_through_the_tool_carry_their_rule(
    stack: Stack, grant_overrides: dict[str, Any], order_args: dict[str, Any], rule: str
) -> None:
    out = stack.create(grant_token=stack.grant(**grant_overrides), **order_args)
    assert out["accepted"] is False and out["rule"] == rule and out["detail"]
    assert stack.store.count() == 0


def test_erp_unreachable_is_a_typed_refusal(dataset: tuple[Path, Path]) -> None:
    server = build_server(
        PlantQuery.open(dataset[0]), OrdersClient("http://127.0.0.1:9", AGENT_IDENTITY)
    )

    async def main() -> Any:
        async with Client(server, mode="legacy") as client:
            return await client.call_tool(
                "erp.create_order",
                {"order_type": "retest", "site_code": "GOT", "quantity": 1, "unit": "kg",
                 "material_id": "RM-ALU", "grant_token": "v1.x.y"},
            )  # fmt: skip

    out = anyio.run(main).structured_content
    assert out["accepted"] is False and out["rule"] == "erp_unreachable"


def test_mcp_server_has_no_path_to_a_grant() -> None:
    """The MCP side holds no key, no signer and no grants URL."""
    names = vars(mcp_server_module)
    assert not {"sign", "GrantIssuer", "load_grant_key", "create_grants_app"} & set(names)
    assert "shopfloor.erp.grants" not in {
        getattr(v, "__module__", None) for v in names.values()
    } | {getattr(v, "__name__", None) for v in names.values()}
    source = Path(mcp_server_module.__file__).read_text(encoding="utf-8")
    assert KEY_ENV not in source and "/grants" not in source
    client_source = Path(sys.modules[OrdersClient.__module__].__file__).read_text(encoding="utf-8")
    assert "/grants" not in client_source.split('"""', 2)[2]
    assert KEY_ENV not in client_source


# -- the real processes --------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_listening(port: int, proc: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"service exited early: {proc.stderr.read().decode()}")  # type: ignore[union-attr]
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.2)
    raise TimeoutError(f"nothing listening on {port}")


@pytest.fixture()
def services(dataset: tuple[Path, Path], tmp_path: Path) -> Iterator[tuple[int, int, Path]]:
    env = os.environ | {KEY_ENV: secrets.token_hex(32)}
    orders_port, grants_port = _free_port(), _free_port()
    store = tmp_path / "erp.db"
    procs = [
        subprocess.Popen(
            [sys.executable, "-m", "shopfloor.erp", "orders", "--db", str(dataset[0]),
             "--store", str(store), "--port", str(orders_port)],
            env=env, stderr=subprocess.PIPE,
        ),
        subprocess.Popen(
            [sys.executable, "-m", "shopfloor.erp", "grants", "--port", str(grants_port)],
            env=env, stderr=subprocess.PIPE,
        ),
    ]  # fmt: skip
    try:
        _wait_listening(orders_port, procs[0])
        _wait_listening(grants_port, procs[1])
        yield orders_port, grants_port, store
    finally:
        for p in procs:
            p.terminate()
            p.wait(timeout=10)


def test_erp_cli_refuses_to_start_without_the_key(dataset: tuple[Path, Path]) -> None:
    env = {k: v for k, v in os.environ.items() if k != KEY_ENV}
    for argv in (["grants"], ["orders", "--db", str(dataset[0]), "--store", "unused.db"]):
        r = subprocess.run(
            [sys.executable, "-m", "shopfloor.erp", *argv],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert r.returncode == 2
        assert f"{KEY_ENV} is not set" in r.stderr
    assert not Path("unused.db").exists()


def test_real_processes_end_to_end(
    dataset: tuple[Path, Path], services: tuple[int, int, Path]
) -> None:
    """MCP over stdio -> orders process; the approver talks to the grants process."""
    orders_port, grants_port, store = services
    token = httpx.post(
        f"http://127.0.0.1:{grants_port}/grants",
        json={
            "issuer": APPROVER,
            "subject": AGENT_IDENTITY,
            "material_id": "PAD-H20",
            "max_quantity": 3000,
        },
    ).json()["token"]
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "shopfloor.mcp_server", "--db", str(dataset[0]),
              "--erp-url", f"http://127.0.0.1:{orders_port}"],
    )  # fmt: skip
    order = {
        "order_type": "quarantine",
        "site_code": "SHA",
        "lot_id": "GP-2616-002",
        "quantity": 2811,
        "unit": "pcs",
    }

    async def main() -> tuple[Any, Any]:
        async with Client(params) as client:
            refused = await client.call_tool("erp.create_order", order)
            accepted = await client.call_tool("erp.create_order", order | {"grant_token": token})
            return refused.structured_content, accepted.structured_content

    refused, accepted = anyio.run(main)
    assert refused["rule"] == "grant_missing"
    assert accepted["accepted"] is True and accepted["order"]["status"] == "draft"
    got = httpx.get(f"http://127.0.0.1:{orders_port}/orders/{accepted['order']['order_id']}")
    assert got.json()["grant_issuer"] == APPROVER
    assert store.exists()
