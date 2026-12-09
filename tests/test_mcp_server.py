"""The MCP tool surface, tested through the protocol.

Every test here talks to the server with the SDK's ``Client`` in ``legacy`` mode, which runs the
server on in-memory streams with JSON-RPC framing and the initialize handshake; no test calls the
Python functions behind the tools. One test launches the real entry point over stdio.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
import sys
from typing import Any

import anyio
from mcp import Client, StdioServerParameters
from mcp.types import CallToolResult
import pytest

from shopfloor import query
from shopfloor.erp.client import OrdersClient
from shopfloor.erp.decisions import AGENT_IDENTITY
from shopfloor.mcp_server import READ_TOOL_NAMES, build_server
from shopfloor.query import PlantQuery

REQUIRED_ARGS = {
    "lot_genealogy": ["lot_id"],
    "tests_for_lot": ["lot_id"],
    "sibling_lots": ["lot_id"],
    "defect_catalogue": [],
    "inventory": [],
    "find_lots": [],
    "candidate_causes": ["notification_id"],
}


@pytest.fixture(scope="module")
def server(dataset: tuple[Path, Path]):  # noqa: ANN201
    # Read tests never reach the ERP; port 9 (discard) is never listening.
    return build_server(
        PlantQuery.open(dataset[0]), OrdersClient("http://127.0.0.1:9", AGENT_IDENTITY)
    )


def with_client(server: Any, fn: Callable[[Client], Awaitable[Any]]) -> Any:
    async def main() -> Any:
        async with Client(server, mode="legacy") as client:
            return await fn(client)

    return anyio.run(main)


def call(server: Any, name: str, args: dict[str, Any]) -> CallToolResult:
    return with_client(server, lambda c: c.call_tool(name, args))


def ok(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


def error_text(result: CallToolResult) -> str:
    assert result.is_error
    return " ".join(getattr(c, "text", "") for c in result.content)


# -- listing -------------------------------------------------------------------------------


def test_read_tools_are_listed_with_their_required_arguments(server: Any) -> None:
    tools = with_client(server, lambda c: c.list_tools()).tools
    read = {t.name: t for t in tools if t.name in READ_TOOL_NAMES}
    assert set(read) == set(READ_TOOL_NAMES)
    for name, tool in read.items():
        assert sorted(tool.input_schema.get("required", [])) == REQUIRED_ARGS[name], name
        assert tool.annotations is not None and tool.annotations.read_only_hint is True
        assert tool.description and len(tool.description) > 60
        for arg, schema in tool.input_schema["properties"].items():
            assert schema.get("description"), f"{name}.{arg} has no description"


def test_descriptions_state_the_bounds(server: Any) -> None:
    tools = {t.name: t for t in with_client(server, lambda c: c.list_tools()).tools}
    assert str(query.MAX_GENEALOGY_LOTS) in tools["lot_genealogy"].description
    assert str(query.MAX_TESTS) in tools["tests_for_lot"].description
    assert str(query.MAX_SIBLINGS) in tools["sibling_lots"].description
    assert str(query.MAX_INVENTORY_ROWS) in tools["inventory"].description
    assert str(query.MAX_FOUND_LOTS) in tools["find_lots"].description


# -- each read tool against seed 7 ---------------------------------------------------------


def test_genealogy_through_the_protocol_contains_the_known_ancestor(server: Any) -> None:
    g = ok(call(server, "lot_genealogy", {"lot_id": "GP-2616-002", "direction": "up"}))
    lots = {lot["lot_id"]: lot for lot in g["lots"]}
    assert "CP-2615-002" in lots
    assert ("CP-2615-002", "SH-2615-002", 2) in {
        (e["parent_lot_id"], e["child_lot_id"], e["hop"]) for e in g["edges"]
    }
    assert {s["equipment_id"] for s in lots["CP-2615-002"]["transformation"]} >= {"MX-02"}
    assert g["truncated"] is False


def test_known_out_of_spec_test_comes_back_with_its_limit(server: Any) -> None:
    t = ok(call(server, "tests_for_lot", {"lot_id": "SH-2615-002"}))
    (bad,) = [r for r in t["results"] if r["passed"] is False]
    assert (bad["result_id"], bad["property"], bad["value"], bad["spec_max"]) == (
        "TR-002327",
        "thermal_impedance",
        0.329,
        0.3,
    )


def test_sibling_lots_through_the_protocol(server: Any) -> None:
    s = ok(call(server, "sibling_lots", {"lot_id": "GP-2616-002", "window_days": 1}))
    assert "GP-2616-001" in {x["lot_id"] for x in s["siblings"]}
    assert all(x["days_apart"] <= 1 for x in s["siblings"])


def test_defect_catalogue_through_the_protocol(server: Any) -> None:
    assert len(ok(call(server, "defect_catalogue", {}))["defects"]) == 9
    (d05,) = ok(call(server, "defect_catalogue", {"code": "D05"}))["defects"]
    assert d05["description"] == "Thickness out of tolerance"
    assert "calender gap drift" in d05["typical_causes"]


def test_inventory_through_the_protocol(server: Any) -> None:
    inv = ok(call(server, "inventory", {"material_id": "RM-ALU", "site_code": "GOT"}))
    assert inv["total"] > 0 and {r["material_id"] for r in inv["rows"]} == {"RM-ALU"}
    assert len(ok(call(server, "inventory", {}))["rows"]) <= query.MAX_INVENTORY_ROWS


def test_find_lots_through_the_protocol(server: Any) -> None:
    f = ok(call(server, "find_lots", {"material_id": "SHT-H20", "status": "quarantine"}))
    assert "SH-2615-002" in {lot["lot_id"] for lot in f["lots"]}
    big = ok(call(server, "find_lots", {}))
    assert len(big["lots"]) == query.MAX_FOUND_LOTS and big["truncated"] is True


# -- errors come back as tool errors with a reason -----------------------------------------


@pytest.mark.parametrize("tool", ["lot_genealogy", "tests_for_lot", "sibling_lots"])
def test_unknown_lot_is_a_tool_error_naming_the_lot(server: Any, tool: str) -> None:
    assert "unknown lot: 'GP-0000-000'" in error_text(call(server, tool, {"lot_id": "GP-0000-000"}))


@pytest.mark.parametrize(
    "tool, args",
    [
        ("lot_genealogy", {"lot_id": "GP-2616-002", "depth": query.MAX_GENEALOGY_DEPTH + 1}),
        ("lot_genealogy", {"lot_id": "GP-2616-002", "direction": "sideways"}),
        ("sibling_lots", {"lot_id": "GP-2616-002", "window_days": 365}),
        ("defect_catalogue", {"code": "D1; DROP TABLE defect_code"}),
        ("inventory", {"site_code": "XXX"}),
        ("find_lots", {"created_after": "yesterday"}),
        ("find_lots", {"status": "scrapped"}),
        ("inventory", {"material_id": "RM-NOPE"}),
        ("defect_catalogue", {"code": "D99"}),
    ],
)
def test_bad_arguments_are_refused(server: Any, tool: str, args: dict[str, Any]) -> None:
    assert error_text(call(server, tool, args))


# -- the real entry point ------------------------------------------------------------------


def test_stdio_entry_point_serves_the_tools(dataset: tuple[Path, Path]) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "shopfloor.mcp_server", "--db", str(dataset[0])],
    )

    async def main() -> tuple[set[str], dict[str, Any]]:
        async with Client(params) as client:
            names = {t.name for t in (await client.list_tools()).tools}
            result = await client.call_tool("tests_for_lot", {"lot_id": "SH-2615-002"})
            return names, ok(result)

    names, tests = anyio.run(main)
    assert set(READ_TOOL_NAMES) <= names
    assert "TR-002327" in {r["result_id"] for r in tests["results"]}


# -- the tool surface is exactly what is documented ----------------------------------------

# Written out here, not imported, so changing the server's constant cannot make this pass.
DOCUMENTED_TOOLS = {
    "lot_genealogy",
    "tests_for_lot",
    "sibling_lots",
    "defect_catalogue",
    "inventory",
    "find_lots",
    "candidate_causes",  # Phase 2C, docs/ROADMAP.md
    "erp.create_order",
}


def test_tool_surface_is_exactly_the_documented_names(server: Any) -> None:
    names = [t.name for t in with_client(server, lambda c: c.list_tools()).tools]
    assert len(names) == len(set(names))
    assert set(names) == DOCUMENTED_TOOLS


def test_only_erp_create_order_writes(server: Any) -> None:
    tools = with_client(server, lambda c: c.list_tools()).tools
    writers = {t.name for t in tools if not (t.annotations and t.annotations.read_only_hint)}
    assert writers == {"erp.create_order"}


def test_create_order_schema(server: Any) -> None:
    tools = {t.name: t for t in with_client(server, lambda c: c.list_tools()).tools}
    schema = tools["erp.create_order"].input_schema
    assert sorted(schema["required"]) == ["order_type", "quantity", "site_code", "unit"]
    assert "grant_token" in schema["properties"]
    assert not {"requested_by", "issuer", "identity", "erp_url", "url"} & set(
        schema["properties"]
    ), "the caller must not choose who it orders as, or where"


SQL_SHAPED_NAMES = {
    "sql",
    "query",
    "statement",
    "where",
    "filter",
    "table",
    "column",
    "order_by",
    "expression",
    "raw",
}
# String arguments that are not enums or patterns must be one of these exact-match identifiers.
IDENTIFIER_ARGS = {"lot_id", "material_id", "grant_token"}


def _string_branches(schema: dict[str, Any]) -> list[dict[str, Any]]:
    branches = schema.get("anyOf", [schema])
    return [b for b in branches if b.get("type") == "string"]


def test_no_tool_accepts_a_sql_string(server: Any) -> None:
    for tool in with_client(server, lambda c: c.list_tools()).tools:
        props = tool.input_schema.get("properties", {})
        assert not SQL_SHAPED_NAMES & {p.lower() for p in props}, tool.name
        for arg, schema in props.items():
            for branch in _string_branches(schema):
                if "enum" in branch or "pattern" in branch:
                    continue
                assert arg in IDENTIFIER_ARGS, f"{tool.name}.{arg} is a free string"
                assert branch.get("maxLength", 10**9) <= 4096, f"{tool.name}.{arg} is unbounded"


@pytest.mark.parametrize(
    "tool, args",
    [
        ("lot_genealogy", {"lot_id": "x' OR '1'='1"}),
        ("tests_for_lot", {"lot_id": "GP-2616-002'; DROP TABLE test_result; --"}),
        ("sibling_lots", {"lot_id": "1 UNION SELECT * FROM material_lot"}),
        ("inventory", {"material_id": "RM-ALU' OR 1=1 --"}),
        ("find_lots", {"material_id": "' OR ''='"}),
        ("find_lots", {"created_after": "2026-01-01' OR 1=1 --"}),
    ],
)
def test_sql_in_an_identifier_is_just_an_unknown_identifier(
    server: Any, tool: str, args: dict[str, Any]
) -> None:
    assert error_text(call(server, tool, args))
