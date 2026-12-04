"""Independent walk over the plant database, used by the tests to check the generator's claims.

Nothing here reads the ground truth or imports the generator: it applies plain plant-data rules
(certificate value outside the incoming spec, process actual outside setpoint +/- tolerance,
equipment measurement over its limit at the last reading before a step) to a lot's upstream chain.
"""

from __future__ import annotations

from dataclasses import dataclass
import sqlite3

RECORD_KEYS: dict[str, tuple[str, ...]] = {
    "material_lot": ("lot_id",),
    "genealogy": ("parent_lot_id", "child_lot_id"),
    "process_step": ("step_id",),
    "process_parameter": ("step_id", "parameter"),
    "certificate_value": ("lot_id", "property"),
    "maintenance_log": ("log_id",),
    "test_result": ("result_id",),
    "notification": ("notification_id",),
    "equipment": ("equipment_id",),
}


def resolve(conn: sqlite3.Connection, table: str, key: str) -> tuple | None:
    cols = RECORD_KEYS[table]
    parts = key.split("|")
    if len(parts) != len(cols):
        return None
    where = " AND ".join(f"{c} = ?" for c in cols)
    return conn.execute(f"SELECT * FROM {table} WHERE {where}", parts).fetchone()


@dataclass(frozen=True)
class Finding:
    entity_table: str
    entity_id: str
    records: tuple[tuple[str, str], ...]


def upstream(conn: sqlite3.Connection, lot_id: str) -> list[str]:
    """The lot itself and every ancestor, breadth first."""
    out = [lot_id]
    seen = {lot_id}
    i = 0
    while i < len(out):
        for (parent,) in conn.execute(
            "SELECT parent_lot_id FROM genealogy WHERE child_lot_id = ? ORDER BY parent_lot_id",
            (out[i],),
        ):
            if parent not in seen:
                seen.add(parent)
                out.append(parent)
        i += 1
    return out


def reachable_records(conn: sqlite3.Connection, lot_id: str) -> set[tuple[str, str]]:
    """Every record a diagnosis can reach by walking up from ``lot_id``."""
    recs: set[tuple[str, str]] = set()
    for lot in upstream(conn, lot_id):
        recs.add(("material_lot", lot))
        for (p,) in conn.execute(
            "SELECT parent_lot_id FROM genealogy WHERE child_lot_id = ?", (lot,)
        ):
            recs.add(("genealogy", f"{p}|{lot}"))
        for (prop,) in conn.execute(
            "SELECT property FROM certificate_value WHERE lot_id = ?", (lot,)
        ):
            recs.add(("certificate_value", f"{lot}|{prop}"))
        for (rid,) in conn.execute("SELECT result_id FROM test_result WHERE lot_id = ?", (lot,)):
            recs.add(("test_result", rid))
        for step_id, eq in conn.execute(
            "SELECT step_id, equipment_id FROM process_step WHERE lot_id = ?", (lot,)
        ):
            recs.add(("process_step", step_id))
            recs.add(("equipment", eq))
            for (param,) in conn.execute(
                "SELECT parameter FROM process_parameter WHERE step_id = ?", (step_id,)
            ):
                recs.add(("process_parameter", f"{step_id}|{param}"))
            for (log_id,) in conn.execute(
                "SELECT log_id FROM maintenance_log WHERE equipment_id = ?", (eq,)
            ):
                recs.add(("maintenance_log", log_id))
    return recs


def anomalies(
    conn: sqlite3.Connection, lot_id: str, cache: dict[str, list[Finding]] | None = None
) -> list[Finding]:
    """Candidate causes on the upstream chain of ``lot_id``, from plant data alone.

    ``cache`` memoises the per-lot part, which many lots share through common ancestors.
    """
    found: list[Finding] = []
    for lot in upstream(conn, lot_id):
        if cache is not None and lot not in cache:
            cache[lot] = _lot_anomalies(conn, lot)
        found.extend(cache[lot] if cache is not None else _lot_anomalies(conn, lot))
    return found


def _lot_anomalies(conn: sqlite3.Connection, lot: str) -> list[Finding]:
    found: list[Finding] = []
    for prop, value, lo, hi in conn.execute(
        "SELECT c.property, c.value, s.min_value, s.max_value FROM certificate_value c "
        "JOIN material_lot l USING (lot_id) "
        "JOIN specification s ON s.material_id = l.material_id AND s.property = c.property "
        "WHERE c.lot_id = ?",
        (lot,),
    ):
        if (lo is not None and value < lo) or (hi is not None and value > hi):
            found.append(Finding("material_lot", lot, (("certificate_value", f"{lot}|{prop}"),)))
    for step_id, eq, started in conn.execute(
        "SELECT step_id, equipment_id, started_at FROM process_step WHERE lot_id = ?", (lot,)
    ):
        for param, sp, actual, tol in conn.execute(
            "SELECT parameter, setpoint, actual, tolerance FROM process_parameter "
            "WHERE step_id = ?",
            (step_id,),
        ):
            if abs(actual - sp) > tol:
                found.append(
                    Finding(
                        "equipment",
                        eq,
                        (
                            ("process_step", step_id),
                            ("process_parameter", f"{step_id}|{param}"),
                        ),
                    )
                )
        last = conn.execute(
            "SELECT log_id, value, limit_max FROM maintenance_log "
            "WHERE equipment_id = ? AND value IS NOT NULL AND logged_at <= ? "
            "ORDER BY logged_at DESC, log_id DESC LIMIT 1",
            (eq, started),
        ).fetchone()
        if last and last[2] is not None and last[1] > last[2]:
            found.append(
                Finding(
                    "equipment",
                    eq,
                    (("process_step", step_id), ("maintenance_log", last[0])),
                )
            )
    return found


def out_of_spec_tests(conn: sqlite3.Connection, lot_ids: list[str]) -> list[tuple[str, str]]:
    out = []
    for lot in lot_ids:
        for rid, prop, value, lo, hi in conn.execute(
            "SELECT t.result_id, t.property, t.value, s.min_value, s.max_value "
            "FROM test_result t JOIN material_lot l USING (lot_id) "
            "JOIN specification s ON s.material_id = l.material_id AND s.property = t.property "
            "WHERE t.lot_id = ?",
            (lot,),
        ):
            if (lo is not None and value < lo) or (hi is not None and value > hi):
                out.append((rid, prop))
    return out
