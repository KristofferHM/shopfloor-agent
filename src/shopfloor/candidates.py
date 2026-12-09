"""``candidate_causes``: the lots and machines whose plant records show an anomaly.

Computed from the **plant tables only**: ``notification``, ``material_lot``, ``genealogy``,
``process_step``, ``certificate_value``, ``specification``, ``test_result`` and
``maintenance_log``, every one read through the read-only connection of a
:class:`~shopfloor.query.PlantQuery`. This module imports nothing but :mod:`shopfloor.query`, never
opens a file and never names a ground-truth table; ``tests/test_candidates.py`` fails if either
changes, and runs the tool against a plant database whose directory holds no ground-truth file.

What it does, in order, all deterministic:

1. **Scope.** The notified lot and every ancestor up to :data:`~shopfloor.query.MAX_GENEALOGY_DEPTH`
   genealogy hops (its chain), and every machine that ran a process step on a chain lot.
2. **Window.** For a lot, its own records. For a machine, maintenance logged from
   :data:`MAINTENANCE_LOOKBACK_DAYS` before its first step on the chain up to the notification's
   ``reported_at``. Test results count only if tested on or before ``reported_at``.
3. **Anomalies**, each a record checked against a limit the plant data states:

   - tier 1: a certificate value outside its material's incoming specification; a test result
     outside its specification; a maintenance measurement above its ``limit_max``;
   - tier 2: a test result inside its specification but within :data:`NEAR_LIMIT_SHARE` of a limit
     (of the spec range when both limits exist, else of the one limit's magnitude);
   - tier 3: any other maintenance entry on a chain machine inside the window.

4. **Rank** candidates by their best tier, then by the time of their earliest record in that tier
   (a cause precedes its effects, so the earlier anomaly first), then by ID. At most
   :data:`MAX_CANDIDATES` candidates, each with one to :data:`MAX_RECORDS_PER_CANDIDATE` records.

A candidate states *what was measured against which limit*. It never states a cause, a fault or a
hypothesis: it narrows, it does not decide. A notification with no findable cause usually still
gets candidates, because records near a limit are common.

Citable IDs: a test result's ``result_id``, a maintenance entry's ``log_id``. A certificate value
has no ID of its own, so its citable ID is the ``spec_id`` it breaks, with ``lot_id`` and
``property`` given alongside.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from shopfloor.query import MAX_GENEALOGY_DEPTH, PlantQuery, QueryError

MAX_CANDIDATES = 8
MAX_RECORDS_PER_CANDIDATE = 3
NEAR_LIMIT_SHARE = 0.10
MAINTENANCE_LOOKBACK_DAYS = 31

PLANT_TABLES: tuple[str, ...] = (
    "notification",
    "material_lot",
    "genealogy",
    "process_step",
    "certificate_value",
    "specification",
    "test_result",
    "maintenance_log",
)
"""Every table this module reads. All of them are plant tables."""

_NOTIFICATION_SQL = "SELECT lot_id, reported_at FROM notification WHERE notification_id = ?"
_PARENTS_SQL = "SELECT parent_lot_id FROM genealogy WHERE child_lot_id = ? ORDER BY parent_lot_id"
_LOT_SQL = "SELECT lot_id, material_id, created_at FROM material_lot WHERE lot_id = ?"
_CERT_SQL = (
    "SELECT c.property, c.value, c.unit, s.spec_id, s.min_value, s.max_value "
    "FROM certificate_value c JOIN material_lot l USING (lot_id) "
    "JOIN specification s ON s.material_id = l.material_id AND s.property = c.property "
    "WHERE c.lot_id = ? ORDER BY c.property"
)
_TEST_SQL = (
    "SELECT t.result_id, t.property, t.value, t.unit, t.tested_at, s.spec_id, s.min_value, "
    "s.max_value FROM test_result t JOIN material_lot l USING (lot_id) "
    "JOIN specification s ON s.material_id = l.material_id AND s.property = t.property "
    "WHERE t.lot_id = ? AND t.tested_at <= ? ORDER BY t.tested_at, t.result_id"
)
_STEPS_SQL = (
    "SELECT equipment_id, MIN(started_at) AS first_use FROM process_step "
    "WHERE lot_id = ? GROUP BY equipment_id ORDER BY equipment_id"
)
_MAINTENANCE_SQL = (
    "SELECT log_id, logged_at, kind, measurement, value, unit, limit_max FROM maintenance_log "
    "WHERE equipment_id = ? AND logged_at >= ? AND logged_at <= ? ORDER BY logged_at, log_id"
)


def _spec_relation(
    value: float, lo: float | None, hi: float | None, *, near: bool
) -> tuple[int, str] | None:
    """Tier and relation of a value to its specification, or ``None`` if unremarkable."""
    if lo is not None and value < lo:
        return 1, "below_min"
    if hi is not None and value > hi:
        return 1, "above_max"
    if not near:
        return None
    if lo is not None and hi is not None:
        span = NEAR_LIMIT_SHARE * (hi - lo)
        if value - lo <= span:
            return 2, "within_10pct_of_min"
        if hi - value <= span:
            return 2, "within_10pct_of_max"
        return None
    if lo is not None and value - lo <= NEAR_LIMIT_SHARE * abs(lo):
        return 2, "within_10pct_of_min"
    if hi is not None and hi - value <= NEAR_LIMIT_SHARE * abs(hi):
        return 2, "within_10pct_of_max"
    return None


def _chain(plant: PlantQuery, lot_id: str) -> list[str]:
    """The lot and its ancestors, breadth-first, up to MAX_GENEALOGY_DEPTH hops."""
    seen = [lot_id]
    frontier = [lot_id]
    for _ in range(MAX_GENEALOGY_DEPTH):
        nxt = []
        for lot in frontier:
            for (parent,) in plant.conn.execute(_PARENTS_SQL, (lot,)).fetchall():
                if parent not in seen:
                    seen.append(parent)
                    nxt.append(parent)
        frontier = nxt
    return seen


def candidate_causes(plant: PlantQuery, notification_id: str) -> dict[str, Any]:
    """Rank the chain's lots and machines by the anomalies in their records. See the module doc."""
    row = plant.conn.execute(_NOTIFICATION_SQL, (notification_id,)).fetchone()
    if row is None:
        raise QueryError(f"unknown notification: {notification_id!r}")
    notified_lot, reported_at = row["lot_id"], row["reported_at"]
    chain = _chain(plant, notified_lot)

    found: dict[tuple[str, str], list[dict[str, Any]]] = {}
    first_use: dict[str, str] = {}
    for lot_id in chain:
        lot = plant.conn.execute(_LOT_SQL, (lot_id,)).fetchone()
        for c in plant.conn.execute(_CERT_SQL, (lot_id,)).fetchall():
            rel = _spec_relation(c["value"], c["min_value"], c["max_value"], near=False)
            if rel is not None:
                found.setdefault(("material_lot", lot_id), []).append(
                    {
                        "tier": rel[0],
                        "record_table": "certificate_value",
                        "cite": c["spec_id"],
                        "lot_id": lot_id,
                        "property": c["property"],
                        "value": c["value"],
                        "unit": c["unit"],
                        "spec_id": c["spec_id"],
                        "spec_min": c["min_value"],
                        "spec_max": c["max_value"],
                        "relation": rel[1],
                        "at": lot["created_at"],
                    }
                )
        for t in plant.conn.execute(_TEST_SQL, (lot_id, reported_at)).fetchall():
            rel = _spec_relation(t["value"], t["min_value"], t["max_value"], near=True)
            if rel is not None:
                found.setdefault(("material_lot", lot_id), []).append(
                    {
                        "tier": rel[0],
                        "record_table": "test_result",
                        "cite": t["result_id"],
                        "property": t["property"],
                        "value": t["value"],
                        "unit": t["unit"],
                        "spec_id": t["spec_id"],
                        "spec_min": t["min_value"],
                        "spec_max": t["max_value"],
                        "relation": rel[1],
                        "at": t["tested_at"],
                    }
                )
        for s in plant.conn.execute(_STEPS_SQL, (lot_id,)).fetchall():
            eq = s["equipment_id"]
            if eq not in first_use or s["first_use"] < first_use[eq]:
                first_use[eq] = s["first_use"]

    for eq in sorted(first_use):
        since = (
            datetime.fromisoformat(first_use[eq]) - timedelta(days=MAINTENANCE_LOOKBACK_DAYS)
        ).isoformat()
        for m in plant.conn.execute(_MAINTENANCE_SQL, (eq, since, reported_at)).fetchall():
            over = m["limit_max"] is not None and m["value"] > m["limit_max"]
            found.setdefault(("equipment", eq), []).append(
                {
                    "tier": 1 if over else 3,
                    "record_table": "maintenance_log",
                    "cite": m["log_id"],
                    "kind": m["kind"],
                    "measurement": m["measurement"],
                    "value": m["value"],
                    "unit": m["unit"],
                    "limit_max": m["limit_max"],
                    "relation": "above_limit" if over else "entry_in_window",
                    "at": m["logged_at"],
                }
            )

    ranked = []
    for (kind, entity_id), records in found.items():
        records.sort(key=lambda r: (r["tier"], r["at"], r["cite"]))
        best = records[0]
        ranked.append(((best["tier"], best["at"], entity_id), kind, entity_id, records))
    ranked.sort(key=lambda x: x[0])
    candidates = [
        {
            "rank": i + 1,
            "entity_kind": kind,
            "entity_id": entity_id,
            "anomalous_records": len(records),
            "records": records[:MAX_RECORDS_PER_CANDIDATE],
        }
        for i, (_, kind, entity_id, records) in enumerate(ranked[:MAX_CANDIDATES])
    ]
    return {
        "notification_id": notification_id,
        "lot_id": notified_lot,
        "reported_at": reported_at,
        "chain_lots": len(chain),
        "candidates": candidates,
        "total": len(ranked),
        "truncated": len(ranked) > MAX_CANDIDATES,
        "max_candidates": MAX_CANDIDATES,
        "note": "Record anomalies only. A candidate is not a cause until a record supports it.",
    }
