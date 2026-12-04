"""MCP server: the agent's whole view of the plant.

Run it over stdio::

    uv run python -m shopfloor.mcp_server --db data/seed7/plant.db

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

from shopfloor import query
from shopfloor.query import PlantQuery, QueryError

READ_TOOL_NAMES: tuple[str, ...] = (
    "lot_genealogy",
    "tests_for_lot",
    "sibling_lots",
    "defect_catalogue",
    "inventory",
    "find_lots",
)
TOOL_NAMES: tuple[str, ...] = READ_TOOL_NAMES

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False, idempotent_hint=True)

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
    Field(description="Exact material ID, e.g. PAD-H20 or RM-ALU. Omit for all materials."),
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


def build_server(plant: PlantQuery) -> MCPServer:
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

    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", required=True, help="path to plant.db (opened read-only)")
    args = parser.parse_args(argv)
    build_server(PlantQuery.open(args.db)).run("stdio")


if __name__ == "__main__":
    main()
