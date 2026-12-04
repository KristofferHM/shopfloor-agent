"""Read layer over the plant database: plain functions, no MCP types.

The MCP server, the ERP stub, the tests and the future agent all call these, so there is one
implementation of every read. The database is opened **read-only** twice over: the SQLite URI
carries ``mode=ro`` and the connection sets ``PRAGMA query_only = ON``; a write raises
``sqlite3.OperationalError`` (``tests/test_query.py`` proves it).

Every function takes typed arguments and builds its SQL from fixed text with bound parameters; no
caller-supplied string is ever spliced into SQL. Unknown identifiers raise :class:`QueryError`
with a message that names what was not found, rather than returning an empty result that could be
mistaken for "nothing there".

Every result that could grow with the data is bounded; the bound is a module constant, it is
enforced here, and a result that hit it says so with ``truncated: true`` and the full count.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
import re
import sqlite3
from typing import Any, Literal

from shopfloor.schema import LOT_STATUSES, SITES

MAX_GENEALOGY_DEPTH = 5
MAX_GENEALOGY_LOTS = 100
MAX_TESTS = 50
MAX_SIBLINGS = 50
MAX_SIBLING_WINDOW_DAYS = 90
MAX_INVENTORY_ROWS = 100
MAX_FOUND_LOTS = 100

Direction = Literal["up", "down", "both"]
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}:\d{2})?$")


class QueryError(ValueError):
    """A request the read layer cannot answer: unknown identifier or an argument out of range."""


def open_readonly(path: str | Path) -> sqlite3.Connection:
    """Open the plant database read-only. Refuses a path that does not exist."""
    p = Path(path).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"plant database not found: {p}")
    conn = sqlite3.connect(f"{p.as_uri()}?mode=ro", uri=True, check_same_thread=False)
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.row_factory = sqlite3.Row
    return conn


class PlantQuery:
    """The read functions, bound to one read-only connection."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    @classmethod
    def open(cls, path: str | Path) -> PlantQuery:
        return cls(open_readonly(path))

    def close(self) -> None:
        self.conn.close()

    # -- helpers ---------------------------------------------------------------------------

    def _one(self, sql: str, params: tuple[Any, ...]) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()

    def _all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    def _lot(self, lot_id: str) -> sqlite3.Row:
        row = self._one(
            "SELECT l.lot_id, l.material_id, m.name AS material_name, m.material_type, "
            "l.site_code, l.quantity, l.unit, l.status, l.created_at, l.supplier_id, "
            "l.production_order_id "
            "FROM material_lot l JOIN material m USING (material_id) WHERE l.lot_id = ?",
            (lot_id,),
        )
        if row is None:
            raise QueryError(f"unknown lot: {lot_id!r} does not exist in the plant database")
        return row

    def _check_material(self, material_id: str) -> None:
        if self._one("SELECT 1 FROM material WHERE material_id = ?", (material_id,)) is None:
            raise QueryError(f"unknown material: {material_id!r}")

    @staticmethod
    def _check_site(site_code: str) -> None:
        if site_code not in SITES:
            raise QueryError(f"unknown site: {site_code!r}; sites are {', '.join(SITES)}")

    def _steps(self, lot_id: str) -> list[dict[str, Any]]:
        return [
            {
                "step_id": r["step_id"],
                "step": r["step"],
                "equipment_id": r["equipment_id"],
                "started_at": r["started_at"],
                "ended_at": r["ended_at"],
            }
            for r in self._all(
                "SELECT step_id, step, equipment_id, started_at, ended_at FROM process_step "
                "WHERE lot_id = ? ORDER BY started_at",
                (lot_id,),
            )
        ]

    def _node(self, lot_id: str) -> dict[str, Any]:
        r = self._lot(lot_id)
        return {
            "lot_id": r["lot_id"],
            "material_id": r["material_id"],
            "material_name": r["material_name"],
            "material_type": r["material_type"],
            "site_code": r["site_code"],
            "quantity": r["quantity"],
            "unit": r["unit"],
            "status": r["status"],
            "created_at": r["created_at"],
            "supplier_id": r["supplier_id"],
            "transformation": self._steps(lot_id),
        }

    # -- the six reads ---------------------------------------------------------------------

    def lot_genealogy(
        self, lot_id: str, direction: Direction = "both", depth: int = 3
    ) -> dict[str, Any]:
        """Ancestors (``up``), descendants (``down``) or both of a lot, breadth-first.

        Each lot in ``lots`` carries its material, site, quantity, status and the process steps
        that made it (``transformation``); each edge carries the quantity consumed and its hop
        distance from the root. Cycle-safe: a lot is visited once. Bounded by ``depth`` (1 to
        :data:`MAX_GENEALOGY_DEPTH`) and by :data:`MAX_GENEALOGY_LOTS` lots; a walk that hits the
        lot bound stops and reports ``truncated: true``.
        """
        if direction not in ("up", "down", "both"):
            raise QueryError(f"direction must be 'up', 'down' or 'both', not {direction!r}")
        if not 1 <= depth <= MAX_GENEALOGY_DEPTH:
            raise QueryError(f"depth must be between 1 and {MAX_GENEALOGY_DEPTH}, not {depth}")
        lots: dict[str, dict[str, Any]] = {lot_id: self._node(lot_id)}
        edges: list[dict[str, Any]] = []
        truncated = False
        walks = [d for d in ("up", "down") if direction in (d, "both")]
        for walk in walks:
            sql = (
                "SELECT parent_lot_id AS other, parent_lot_id, child_lot_id, quantity_consumed "
                "FROM genealogy WHERE child_lot_id = ? ORDER BY parent_lot_id"
                if walk == "up"
                else "SELECT child_lot_id AS other, parent_lot_id, child_lot_id, quantity_consumed "
                "FROM genealogy WHERE parent_lot_id = ? ORDER BY child_lot_id"
            )
            seen = {lot_id}
            queue: deque[tuple[str, int]] = deque([(lot_id, 0)])
            while queue and not truncated:
                node, hop = queue.popleft()
                if hop == depth:
                    continue
                for r in self._all(sql, (node,)):
                    other = r["other"]
                    if other in seen:
                        continue
                    if other not in lots and len(lots) >= MAX_GENEALOGY_LOTS:
                        truncated = True
                        break
                    seen.add(other)
                    lots.setdefault(other, self._node(other))
                    edges.append(
                        {
                            "direction": walk,
                            "hop": hop + 1,
                            "parent_lot_id": r["parent_lot_id"],
                            "child_lot_id": r["child_lot_id"],
                            "quantity_consumed": r["quantity_consumed"],
                        }
                    )
                    queue.append((other, hop + 1))
        return {
            "root": lot_id,
            "direction": direction,
            "depth": depth,
            "lots": list(lots.values()),
            "edges": edges,
            "truncated": truncated,
            "max_lots": MAX_GENEALOGY_LOTS,
        }

    def tests_for_lot(self, lot_id: str) -> dict[str, Any]:
        """Every test result on the lot, with the specification limits for its material.

        ``passed`` is ``True``/``False`` against the limits, or ``None`` when the material has no
        specification for that property (reported, never guessed). Bounded by :data:`MAX_TESTS`.
        """
        lot = self._lot(lot_id)
        rows = self._all(
            "SELECT t.result_id, t.property, t.value, t.unit, t.test_method, t.instrument_id, "
            "t.tested_at, s.spec_id, s.min_value, s.max_value "
            "FROM test_result t JOIN material_lot l USING (lot_id) "
            "LEFT JOIN specification s "
            "ON s.material_id = l.material_id AND s.property = t.property "
            "WHERE t.lot_id = ? ORDER BY t.tested_at, t.property",
            (lot_id,),
        )
        results = []
        for r in rows[:MAX_TESTS]:
            if r["spec_id"] is None:
                passed = None
            else:
                passed = (r["min_value"] is None or r["value"] >= r["min_value"]) and (
                    r["max_value"] is None or r["value"] <= r["max_value"]
                )
            results.append(
                {
                    "result_id": r["result_id"],
                    "property": r["property"],
                    "value": r["value"],
                    "unit": r["unit"],
                    "test_method": r["test_method"],
                    "instrument_id": r["instrument_id"],
                    "tested_at": r["tested_at"],
                    "spec_id": r["spec_id"],
                    "spec_min": r["min_value"],
                    "spec_max": r["max_value"],
                    "passed": passed,
                }
            )
        return {
            "lot_id": lot_id,
            "material_id": lot["material_id"],
            "results": results,
            "total": len(rows),
            "truncated": len(rows) > MAX_TESTS,
        }

    def sibling_lots(self, lot_id: str, window_days: int = 14) -> dict[str, Any]:
        """Lots that share a parent lot with this one, made within ``window_days`` of it.

        This is "other batches from the same material": two pad lots cut from the same release-liner
        roll, two compounds mixed from the same catalyst lot. A parent measured in m² (a liner or
        sheet roll) is reported as ``shared_parent_roll``, anything else as ``shared_parent_lot``.
        A sibling reached through several parents is listed once with all of them. Ordered by time
        distance from the lot; bounded by :data:`MAX_SIBLINGS`; ``window_days`` is 0 to
        :data:`MAX_SIBLING_WINDOW_DAYS`.
        """
        if not 0 <= window_days <= MAX_SIBLING_WINDOW_DAYS:
            raise QueryError(
                f"window_days must be between 0 and {MAX_SIBLING_WINDOW_DAYS}, not {window_days}"
            )
        lot = self._lot(lot_id)
        created = datetime.fromisoformat(lot["created_at"])
        lo = (created - timedelta(days=window_days)).isoformat()
        hi = (created + timedelta(days=window_days)).isoformat()
        rows = self._all(
            "SELECT g2.child_lot_id AS sibling, g1.parent_lot_id AS parent, p.material_id AS "
            "parent_material, p.unit AS parent_unit, s.material_id, s.site_code, s.status, "
            "s.created_at FROM genealogy g1 "
            "JOIN genealogy g2 ON g2.parent_lot_id = g1.parent_lot_id "
            "AND g2.child_lot_id <> g1.child_lot_id "
            "JOIN material_lot p ON p.lot_id = g1.parent_lot_id "
            "JOIN material_lot s ON s.lot_id = g2.child_lot_id "
            "WHERE g1.child_lot_id = ? AND s.created_at BETWEEN ? AND ? "
            "ORDER BY s.created_at, g2.child_lot_id, g1.parent_lot_id",
            (lot_id, lo, hi),
        )
        by_sibling: dict[str, dict[str, Any]] = {}
        for r in rows:
            entry = by_sibling.setdefault(
                r["sibling"],
                {
                    "lot_id": r["sibling"],
                    "material_id": r["material_id"],
                    "site_code": r["site_code"],
                    "status": r["status"],
                    "created_at": r["created_at"],
                    "days_apart": round(
                        abs((datetime.fromisoformat(r["created_at"]) - created).total_seconds())
                        / 86400,
                        2,
                    ),
                    "shared_parents": [],
                },
            )
            entry["shared_parents"].append(
                {
                    "parent_lot_id": r["parent"],
                    "parent_material_id": r["parent_material"],
                    "relation": "shared_parent_roll"
                    if r["parent_unit"] == "m2"
                    else "shared_parent_lot",
                }
            )
        siblings = sorted(by_sibling.values(), key=lambda s: (s["days_apart"], s["lot_id"]))
        return {
            "lot_id": lot_id,
            "window_days": window_days,
            "siblings": siblings[:MAX_SIBLINGS],
            "total": len(siblings),
            "truncated": len(siblings) > MAX_SIBLINGS,
        }

    def defect_catalogue(self, code: str | None = None) -> dict[str, Any]:
        """The defect catalogue (D01-D09), or one entry.

        ``typical_evidence`` lists the test properties that show the defect (from
        ``defect_code.related_properties``); ``typical_causes`` lists the causes the plant model
        knows for it. At most nine entries, so no further bound is needed.
        """
        if code is None:
            rows = self._all("SELECT * FROM defect_code ORDER BY code")
        else:
            rows = self._all("SELECT * FROM defect_code WHERE code = ?", (code,))
            if not rows:
                raise QueryError(f"unknown defect code: {code!r}; codes are D01 to D09")
        return {
            "defects": [
                {
                    "code": r["code"],
                    "description": r["description"],
                    "typical_evidence": r["related_properties"].split("; "),
                    "typical_causes": r["typical_causes"].split("; "),
                }
                for r in rows
            ]
        }

    def inventory(
        self, material_id: str | None = None, site_code: str | None = None
    ) -> dict[str, Any]:
        """On-hand stock by material, lot and site, with lot status.

        Filters are optional and combine with AND. Ordered by material, site and lot; bounded by
        :data:`MAX_INVENTORY_ROWS` rows, with ``total`` and ``total_quantity`` over all matches.
        """
        if material_id is not None:
            self._check_material(material_id)
        if site_code is not None:
            self._check_site(site_code)
        rows = self._all(
            "SELECT i.material_id, i.site_code, i.lot_id, i.quantity, l.unit, i.status "
            "FROM inventory i JOIN material_lot l USING (lot_id) "
            "WHERE (?1 IS NULL OR i.material_id = ?1) AND (?2 IS NULL OR i.site_code = ?2) "
            "ORDER BY i.material_id, i.site_code, i.lot_id",
            (material_id, site_code),
        )
        return {
            "filters": {"material_id": material_id, "site_code": site_code},
            "rows": [dict(r) for r in rows[:MAX_INVENTORY_ROWS]],
            "total": len(rows),
            "total_quantity_by_unit": _sum_by_unit(rows),
            "truncated": len(rows) > MAX_INVENTORY_ROWS,
        }

    def find_lots(
        self,
        material_id: str | None = None,
        site_code: str | None = None,
        created_after: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        """Lots matching every filter given, oldest first.

        The entry point when a notification names a lot only loosely. ``created_after`` is a date
        ``YYYY-MM-DD`` or timestamp ``YYYY-MM-DDTHH:MM:SS``; ``status`` is released, quarantine or
        blocked. Bounded by :data:`MAX_FOUND_LOTS`; narrow the filters if ``truncated`` is true.
        """
        if material_id is not None:
            self._check_material(material_id)
        if site_code is not None:
            self._check_site(site_code)
        if status is not None and status not in LOT_STATUSES:
            raise QueryError(f"unknown status: {status!r}; statuses are {', '.join(LOT_STATUSES)}")
        if created_after is not None:
            if not _DATE_RE.match(created_after):
                raise QueryError(
                    "created_after must be YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS, "
                    f"not {created_after!r}"
                )
            try:
                datetime.fromisoformat(created_after)
            except ValueError as e:
                raise QueryError(f"created_after is not a real date: {created_after!r}") from e
        rows = self._all(
            "SELECT l.lot_id, l.material_id, l.site_code, l.quantity, l.unit, l.status, "
            "l.created_at, l.supplier_id, l.production_order_id FROM material_lot l "
            "WHERE (?1 IS NULL OR l.material_id = ?1) AND (?2 IS NULL OR l.site_code = ?2) "
            "AND (?3 IS NULL OR l.created_at > ?3) AND (?4 IS NULL OR l.status = ?4) "
            "ORDER BY l.created_at, l.lot_id",
            (material_id, site_code, created_after, status),
        )
        return {
            "filters": {
                "material_id": material_id,
                "site_code": site_code,
                "created_after": created_after,
                "status": status,
            },
            "lots": [dict(r) for r in rows[:MAX_FOUND_LOTS]],
            "total": len(rows),
            "truncated": len(rows) > MAX_FOUND_LOTS,
        }

    # -- used by the ERP stub --------------------------------------------------------------

    def lot_material(self, lot_id: str) -> str | None:
        row = self._one("SELECT material_id FROM material_lot WHERE lot_id = ?", (lot_id,))
        return None if row is None else row["material_id"]

    def material_unit(self, material_id: str) -> str | None:
        row = self._one("SELECT unit FROM material WHERE material_id = ?", (material_id,))
        return None if row is None else row["unit"]


def _sum_by_unit(rows: list[sqlite3.Row]) -> dict[str, float]:
    totals: dict[str, float] = {}
    for r in rows:
        totals[r["unit"]] = round(totals.get(r["unit"], 0.0) + r["quantity"], 6)
    return totals
