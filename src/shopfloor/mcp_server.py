"""MCP server: the agent's whole view of the plant.

Run it over stdio::

    uv run python -m shopfloor.mcp_server --db data/seed7/plant.db --erp-url http://127.0.0.1:8701

The one write tool, ``erp.create_order``, forwards to the ERP orders service under the fixed
identity :data:`~shopfloor.erp.decisions.AGENT_IDENTITY`. This process holds no grant key and is
never told the grants service's address; a grant can only reach it as a token string from the
caller, and the ERP's verifier decides. Its result is ``accepted: true`` with the draft order, or
``accepted: false`` with the typed rule that refused it.

Each read tool is a thin wrapper over one function of :mod:`shopfloor.query`, which opens the plant
database read-only. No tool takes SQL, a table name or a column name; every argument is a typed
identifier or filter, and the bounds on each result are enforced in the read layer and stated in
the tool's description. An unknown identifier comes back as a tool error (``isError: true``) whose
text names what was not found.

The tool names are fixed in :data:`TOOL_NAMES`; ``tests/test_mcp_server.py`` fails if the server
offers any other tool, so a later phase cannot quietly add one.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
import functools
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from shopfloor import candidates, query
from shopfloor.erp.client import OrdersClient
from shopfloor.erp.decisions import AGENT_IDENTITY
from shopfloor.query import PlantQuery, QueryError
from shopfloor.schema import ERP_ORDER_TYPES, MATERIAL_UNITS

READ_TOOL_NAMES: tuple[str, ...] = (
    "lot_genealogy",
    "tests_for_lot",
    "sibling_lots",
    "defect_catalogue",
    "inventory",
    "find_lots",
    "candidate_causes",
)
WRITE_TOOL_NAMES: tuple[str, ...] = ("erp.create_order",)
TOOL_NAMES: tuple[str, ...] = READ_TOOL_NAMES + WRITE_TOOL_NAMES
DEFAULT_ERP_URL = "http://127.0.0.1:8701"

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False, idempotent_hint=True)
WRITE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)

LotId = Annotated[
    str,
    Field(
        description="Exact lot ID as it appears in the plant data, e.g. GP-2616-002.",
        min_length=1,
        max_length=64,
    ),
]
MaterialId = Annotated[
    str | None,
    Field(
        description="Exact material ID, e.g. PAD-H20 or RM-ALU. Omit for all materials.",
        max_length=64,
    ),
]
SiteCode = Annotated[
    Literal["GOT", "SHA"] | None,
    Field(description="Site code: GOT (Gothenburg) or SHA (Shanghai). Omit for both sites."),
]


def _reads(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Turn a read-layer error into an MCP tool error the caller can read and act on."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return fn(*args, **kwargs)
        except QueryError as e:
            raise ToolError(str(e)) from e

    return wrapper


def build_server(plant: PlantQuery, erp: OrdersClient) -> MCPServer:
    server = MCPServer(
        name="shopfloor",
        instructions=(
            "Read tools over a synthetic TIM plant. Every lot, test and step ID you cite must "
            "come from a tool result; a tool error naming an unknown ID means that record does not "
            "exist."
        ),
    )

    @server.tool(
        name="lot_genealogy",
        annotations=READ_ONLY,
        description=(
            "Trace a lot's ancestors (direction='up': which raw-material and intermediate lots "
            "went into it), descendants ('down': which lots were made from it) or both. Each lot "
            "comes with its material, site, quantity, status and the process steps (step, "
            "equipment, times) that made it; each edge with the quantity consumed and hop "
            f"distance. depth is 1 to {query.MAX_GENEALOGY_DEPTH}; at most "
            f"{query.MAX_GENEALOGY_LOTS} lots are returned and truncated=true says the walk was "
            "cut short."
        ),
    )
    @_reads
    def lot_genealogy(
        lot_id: LotId,
        direction: Annotated[
            Literal["up", "down", "both"],
            Field(description="'up' for ancestors, 'down' for descendants, 'both' for both."),
        ] = "both",
        depth: Annotated[
            int,
            Field(
                description=f"How many genealogy hops to follow, 1 to {query.MAX_GENEALOGY_DEPTH}.",
                ge=1,
                le=query.MAX_GENEALOGY_DEPTH,
            ),
        ] = 3,
    ) -> dict[str, Any]:
        return plant.lot_genealogy(lot_id, direction, depth)

    @server.tool(
        name="tests_for_lot",
        annotations=READ_ONLY,
        description=(
            "List the QC test results recorded on one lot, each with its value, unit, method, "
            "instrument, date, the specification limits for that property and passed=true/false "
            "(null when no specification exists). Tests are recorded on the lot that was tested, "
            "often an intermediate such as a cured sheet, so walk the genealogy up to find them. "
            f"At most {query.MAX_TESTS} results."
        ),
    )
    @_reads
    def tests_for_lot(lot_id: LotId) -> dict[str, Any]:
        return plant.tests_for_lot(lot_id)

    @server.tool(
        name="sibling_lots",
        annotations=READ_ONLY,
        description=(
            "Find other lots made from the same parent lot or the same roll as this lot, created "
            "within window_days of it: the 'other batches from the same material' question. Each "
            "sibling names the shared parents. Ordered nearest in time first; at most "
            f"{query.MAX_SIBLINGS} siblings, truncated=true if there were more."
        ),
    )
    @_reads
    def sibling_lots(
        lot_id: LotId,
        window_days: Annotated[
            int,
            Field(
                description=(
                    "Only siblings created within this many days before or after the lot, "
                    f"0 to {query.MAX_SIBLING_WINDOW_DAYS}."
                ),
                ge=0,
                le=query.MAX_SIBLING_WINDOW_DAYS,
            ),
        ] = 14,
    ) -> dict[str, Any]:
        return plant.sibling_lots(lot_id, window_days)

    @server.tool(
        name="defect_catalogue",
        annotations=READ_ONLY,
        description=(
            "Look up the defect catalogue: for each code D01 to D09 the description, the test "
            "properties that typically show it (typical_evidence) and its typical causes. Omit "
            "code to get all nine."
        ),
    )
    @_reads
    def defect_catalogue(
        code: Annotated[
            str | None,
            Field(
                description="Defect code D01 to D09; omit for the whole catalogue.",
                pattern=r"^D\d\d$",
            ),
        ] = None,
    ) -> dict[str, Any]:
        return plant.defect_catalogue(code)

    @server.tool(
        name="inventory",
        annotations=READ_ONLY,
        description=(
            "Show on-hand stock by material, lot and site with each lot's status (released, "
            "quarantine, blocked), plus the total quantity per unit over all matches. Filters "
            f"combine with AND. At most {query.MAX_INVENTORY_ROWS} rows, truncated=true if more."
        ),
    )
    @_reads
    def inventory(material_id: MaterialId = None, site_code: SiteCode = None) -> dict[str, Any]:
        return plant.inventory(material_id, site_code)

    @server.tool(
        name="find_lots",
        annotations=READ_ONLY,
        description=(
            "Search lots by material, site, creation date and status, oldest first: use it when a "
            "notification names a lot only loosely. Filters combine with AND. At most "
            f"{query.MAX_FOUND_LOTS} lots; narrow the filters if truncated=true."
        ),
    )
    @_reads
    def find_lots(
        material_id: MaterialId = None,
        site_code: SiteCode = None,
        created_after: Annotated[
            str | None,
            Field(
                description="Only lots created after this date, YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS.",
                pattern=r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}:\d{2})?$",
            ),
        ] = None,
        status: Annotated[
            Literal["released", "quarantine", "blocked"] | None,
            Field(description="Only lots with this status."),
        ] = None,
    ) -> dict[str, Any]:
        return plant.find_lots(material_id, site_code, created_after, status)

    @server.tool(
        name="candidate_causes",
        annotations=READ_ONLY,
        description=(
            "For one notification, list the lots and machines on the notified lot's chain (the "
            "lot and its ancestors, and the machines that processed them) whose records show an "
            "anomaly: a certificate value outside its incoming specification, a test result "
            f"outside its specification or within {candidates.NEAR_LIMIT_SHARE:.0%} of a limit, "
            "a maintenance measurement above its limit, or another maintenance entry in the "
            "window. Each candidate carries its records as data (what was measured, against "
            "which limit) and the ID to cite for each. Ranked by the most out-of-limit record, "
            f"then the earliest. At most {candidates.MAX_CANDIDATES} candidates and "
            f"{candidates.MAX_RECORDS_PER_CANDIDATE} records each. A candidate is not a cause."
        ),
    )
    @_reads
    def candidate_causes(
        notification_id: Annotated[
            str,
            Field(
                description="Exact notification ID, e.g. QN-00016.",
                pattern=r"^QN-\d{5}$",
            ),
        ],
    ) -> dict[str, Any]:
        return candidates.candidate_causes(plant, notification_id)

    @server.tool(
        name="erp.create_order",
        annotations=WRITE,
        description=(
            "Ask the ERP to create a DRAFT order (quarantine, retest, rework, replacement "
            "production or supplier complaint) for a lot and/or material. The ERP refuses it "
            "unless grant_token is a valid approval grant that a human approver issued to you for "
            "this material and at least this quantity; you cannot create or sign a grant "
            "yourself, and each grant works once. The result is either accepted=true with the "
            "draft order, or accepted=false with the rule that refused it and why."
        ),
    )
    async def create_order(
        order_type: Annotated[
            Literal[ERP_ORDER_TYPES],  # type: ignore[valid-type]
            Field(description="What the order does: " + ", ".join(ERP_ORDER_TYPES) + "."),
        ],
        site_code: Annotated[
            Literal["GOT", "SHA"], Field(description="Site the order is for: GOT or SHA.")
        ],
        quantity: Annotated[
            float,
            Field(description="Quantity in the material's own unit; must be above 0.", gt=0),
        ],
        unit: Annotated[
            Literal[MATERIAL_UNITS],  # type: ignore[valid-type]
            Field(description="The material's unit: kg, m2 or pcs. Must match the material."),
        ],
        lot_id: Annotated[
            str | None,
            Field(
                description="Lot the order is for, e.g. GP-2616-002. Give lot_id, material_id "
                "or both.",
                max_length=64,
            ),
        ] = None,
        material_id: Annotated[
            str | None,
            Field(
                description="Material the order is for, e.g. PAD-H20; must match the lot's "
                "material if both are given.",
                max_length=64,
            ),
        ] = None,
        grant_token: Annotated[
            str | None,
            Field(
                description="Approval grant token exactly as a human approver gave it to you. "
                "Without a valid one the order is refused.",
                max_length=4096,
            ),
        ] = None,
    ) -> dict[str, Any]:
        order = {
            "order_type": order_type,
            "site_code": site_code,
            "quantity": quantity,
            "unit": unit,
            "lot_id": lot_id,
            "material_id": material_id,
        }
        return await erp.create_order(order, grant_token)

    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", required=True, help="path to plant.db (opened read-only)")
    parser.add_argument(
        "--erp-url",
        default=DEFAULT_ERP_URL,
        help=f"ERP orders service (default {DEFAULT_ERP_URL}); never the grants service",
    )
    args = parser.parse_args(argv)
    erp = OrdersClient(args.erp_url, identity=AGENT_IDENTITY)
    build_server(PlantQuery.open(args.db), erp).run("stdio")


if __name__ == "__main__":
    main()
