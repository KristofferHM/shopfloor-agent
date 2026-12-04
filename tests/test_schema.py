"""Schema constraints: every named CHECK, every foreign key, every UNIQUE and every NOT NULL column
is proven to reject a bad write. Coverage is checked against the live schema, so a constraint added
later without a test case fails ``test_every_check_has_a_case`` / ``test_every_unique_has_a_case``.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

import pytest

from shopfloor.db import connect, create_plant_db
from shopfloor.schema import GROUND_TRUTH_SCHEMA, PLANT_SCHEMA

TS = "2026-01-05T08:00:00"
TS2 = "2026-01-05T09:00:00"

# Minimal valid rows, in foreign-key order. Row 0 of each table is the one the cases mutate.
BASE: dict[str, list[dict[str, Any]]] = {
    "dataset_info": [{"key": "seed", "value": "7"}],
    "site": [{"site_code": "GOT", "name": "Gothenburg", "country": "SE"}],
    "area": [{"area_id": "A0", "site_code": "GOT", "name": "QC lab"}],
    "supplier": [{"supplier_id": "S0", "name": "Supplier Zero", "country": "SE"}],
    "equipment": [
        {
            "equipment_id": "E0",
            "area_id": "A0",
            "name": "thermal tester",
            "equipment_type": "thermal_tester",
            "status": "in_service",
        }
    ],
    "maintenance_log": [
        {
            "log_id": "ML0",
            "equipment_id": "E0",
            "logged_at": TS,
            "kind": "inspection",
            "measurement": "clearance",
            "value": 1.0,
            "unit": "mm",
            "limit_max": 2.0,
            "note": "ok",
        }
    ],
    "material": [
        {
            "material_id": "M0",
            "name": "raw thing",
            "material_type": "raw",
            "family": None,
            "unit": "kg",
        },
        {
            "material_id": "M1",
            "name": "finished thing",
            "material_type": "finished",
            "family": "gap_pad",
            "unit": "pcs",
        },
    ],
    "production_order": [
        {
            "order_id": "PO0",
            "material_id": "M1",
            "site_code": "GOT",
            "route": "pad_cast",
            "planned_qty": 10.0,
            "unit": "pcs",
            "planned_start": TS,
            "planned_end": TS2,
            "status": "completed",
        }
    ],
    "material_lot": [
        {
            "lot_id": "L0",
            "material_id": "M0",
            "site_code": "GOT",
            "supplier_id": "S0",
            "production_order_id": None,
            "quantity": 100.0,
            "unit": "kg",
            "status": "released",
            "created_at": TS,
        },
        {
            "lot_id": "L1",
            "material_id": "M1",
            "site_code": "GOT",
            "supplier_id": None,
            "production_order_id": "PO0",
            "quantity": 10.0,
            "unit": "pcs",
            "status": "released",
            "created_at": TS2,
        },
    ],
    "certificate_value": [{"lot_id": "L0", "property": "moisture", "value": 0.1, "unit": "%"}],
    "process_step": [
        {
            "step_id": "PS0",
            "lot_id": "L1",
            "step": "mix",
            "equipment_id": "E0",
            "started_at": TS,
            "ended_at": TS2,
            "operator_shift": "A",
        }
    ],
    "process_parameter": [
        {
            "step_id": "PS0",
            "parameter": "speed",
            "setpoint": 60.0,
            "actual": 61.0,
            "tolerance": 5.0,
            "unit": "rpm",
        }
    ],
    "genealogy": [{"parent_lot_id": "L0", "child_lot_id": "L1", "quantity_consumed": 1.0}],
    "specification": [
        {
            "spec_id": "SP0",
            "material_id": "M1",
            "property": "hardness",
            "test_method": "ASTM D2240",
            "min_value": 30.0,
            "max_value": 50.0,
            "unit": "Shore OO",
        }
    ],
    "test_result": [
        {
            "result_id": "TR0",
            "lot_id": "L1",
            "property": "hardness",
            "value": 40.0,
            "unit": "Shore OO",
            "test_method": "ASTM D2240",
            "instrument_id": "E0",
            "tested_at": TS,
        }
    ],
    "defect_code": [
        {
            "code": "D01",
            "description": "voids",
            "typical_causes": "moisture",
            "related_properties": "thermal_impedance",
        }
    ],
    "notification": [
        {
            "notification_id": "N0",
            "source": "qc",
            "lot_id": "L1",
            "reported_at": TS,
            "text": "Lot L1: voids on cut edge",
        }
    ],
    "inventory": [
        {
            "site_code": "GOT",
            "lot_id": "L1",
            "material_id": "M1",
            "quantity": 5.0,
            "status": "released",
        }
    ],
    "erp_order": [
        {
            "order_id": "EO0",
            "order_type": "quarantine",
            "status": "draft",
            "lot_id": "L1",
            "material_id": None,
            "site_code": "GOT",
            "quantity": None,
            "unit": None,
            "created_at": TS,
            "created_by": "agent",
            "approved_by": None,
            "approval_grant": None,
        }
    ],
}
ORDER = list(BASE)

# name -> (table, row index, overrides)
CHECK_CASES: dict[str, tuple[str, int, dict[str, Any]]] = {
    "ck_site_code": ("site", 0, {"site_code": "OSL"}),
    "ck_site_country": ("site", 0, {"country": "Sweden"}),
    "ck_supplier_country": ("supplier", 0, {"country": "se"}),
    "ck_equipment_type": ("equipment", 0, {"equipment_type": "robot"}),
    "ck_equipment_status": ("equipment", 0, {"status": "broken"}),
    "ck_maintenance_kind": ("maintenance_log", 0, {"kind": "repair"}),
    "ck_maintenance_measurement": ("maintenance_log", 0, {"value": None}),
    "ck_material_type": ("material", 0, {"material_type": "scrap"}),
    "ck_material_family": ("material", 0, {"family": "grease"}),
    "ck_material_family_required": ("material", 1, {"family": None}),
    "ck_order_route": ("production_order", 0, {"route": "pad_extrude"}),
    "ck_order_qty": ("production_order", 0, {"planned_qty": 0.0}),
    "ck_order_status": ("production_order", 0, {"status": "done"}),
    "ck_order_dates": ("production_order", 0, {"planned_end": "2026-01-04T08:00:00"}),
    "ck_lot_quantity": ("material_lot", 0, {"quantity": -1.0}),
    "ck_lot_status": ("material_lot", 0, {"status": "ok"}),
    "ck_lot_origin": ("material_lot", 0, {"supplier_id": None}),
    "ck_step_name": ("process_step", 0, {"step": "extrude"}),
    "ck_step_shift": ("process_step", 0, {"operator_shift": "D"}),
    "ck_step_times": ("process_step", 0, {"ended_at": TS}),
    "ck_param_tolerance": ("process_parameter", 0, {"tolerance": 0.0}),
    "ck_genealogy_qty": ("genealogy", 0, {"quantity_consumed": 0.0}),
    "ck_genealogy_self": ("genealogy", 0, {"parent_lot_id": "L1"}),
    "ck_spec_limits": ("specification", 0, {"min_value": 60.0}),
    "ck_defect_code": ("defect_code", 0, {"code": "X1"}),
    "ck_notification_source": ("notification", 0, {"source": "email"}),
    "ck_notification_text": ("notification", 0, {"text": "   "}),
    "ck_inventory_qty": ("inventory", 0, {"quantity": 0.0}),
    "ck_inventory_status": ("inventory", 0, {"status": "shipped"}),
    "ck_erp_type": ("erp_order", 0, {"order_type": "scrap"}),
    "ck_erp_status": ("erp_order", 0, {"status": "done"}),
    "ck_erp_qty": ("erp_order", 0, {"quantity": -5.0}),
    "ck_erp_approval": (
        "erp_order",
        0,
        {"status": "approved", "approved_by": "agent", "approval_grant": "grant-1"},
    ),
    "ck_erp_target": ("erp_order", 0, {"lot_id": None}),
}

# (table, columns) -> (row index, overrides that make the copy differ outside those columns)
UNIQUE_CASES: dict[tuple[str, tuple[str, ...]], tuple[int, dict[str, Any]]] = {
    ("dataset_info", ("key",)): (0, {"value": "8"}),
    ("site", ("site_code",)): (0, {"name": "Elsewhere"}),
    ("site", ("name",)): (0, {"site_code": "SHA"}),
    ("area", ("area_id",)): (0, {"name": "Forming"}),
    ("area", ("site_code", "name")): (0, {"area_id": "A9"}),
    ("supplier", ("supplier_id",)): (0, {"name": "Supplier Nine"}),
    ("supplier", ("name",)): (0, {"supplier_id": "S9"}),
    ("equipment", ("equipment_id",)): (0, {"name": "other"}),
    ("maintenance_log", ("log_id",)): (0, {"note": "again"}),
    ("material", ("material_id",)): (0, {"name": "other raw"}),
    ("material", ("name",)): (0, {"material_id": "M9"}),
    ("production_order", ("order_id",)): (0, {"planned_qty": 20.0}),
    ("material_lot", ("lot_id",)): (0, {"material_id": "M1"}),
    ("material_lot", ("lot_id", "material_id")): (0, {"quantity": 50.0}),
    ("certificate_value", ("lot_id", "property")): (0, {"value": 0.2}),
    ("process_step", ("step_id",)): (0, {"step": "degas"}),
    ("process_step", ("lot_id", "step")): (0, {"step_id": "PS9"}),
    ("process_parameter", ("step_id", "parameter")): (0, {"actual": 62.0}),
    ("genealogy", ("parent_lot_id", "child_lot_id")): (0, {"quantity_consumed": 2.0}),
    ("specification", ("spec_id",)): (0, {"property": "thickness"}),
    ("specification", ("material_id", "property")): (0, {"spec_id": "SP9"}),
    ("test_result", ("result_id",)): (0, {"tested_at": TS2}),
    ("test_result", ("lot_id", "property", "tested_at")): (0, {"result_id": "TR9"}),
    ("defect_code", ("code",)): (0, {"description": "other"}),
    ("notification", ("notification_id",)): (0, {"text": "other"}),
    ("inventory", ("site_code", "lot_id")): (0, {"quantity": 1.0}),
    ("erp_order", ("order_id",)): (0, {"order_type": "retest"}),
}


def _insert(conn: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values()))


def _db_up_to(
    table: str, *, include_table: bool, skip_row: int | None = None
) -> sqlite3.Connection:
    """In-memory plant DB holding the base rows of every table before ``table`` (and of ``table``
    itself if asked, optionally without one row)."""
    conn = create_plant_db(":memory:")
    for name in ORDER:
        if name == table and not include_table:
            break
        for i, row in enumerate(BASE[name]):
            if name == table and i == skip_row:
                continue
            _insert(conn, name, row)
        if name == table:
            break
    return conn


def _schema_names(pattern: str) -> set[str]:
    return set(re.findall(pattern, PLANT_SCHEMA))


def _all_checks() -> set[str]:
    return _schema_names(r"CONSTRAINT (ck_\w+)")


def _generated_check_case(name: str) -> tuple[str, int, dict[str, Any]]:
    kind, table, col = name.split("__")
    bad = {"ck_ts": "04/01/2026 08:00", "ck_unit": "furlong"}[kind]
    idx = next((i for i, r in enumerate(BASE[table]) if r.get(col) is not None), 0)
    return table, idx, {col: bad}


def _check_case(name: str) -> tuple[str, int, dict[str, Any]]:
    if name.startswith(("ck_ts__", "ck_unit__")):
        return _generated_check_case(name)
    return CHECK_CASES[name]


def test_base_rows_are_valid() -> None:
    conn = _db_up_to(ORDER[-1], include_table=True)
    for table in ORDER:
        n = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        assert n == len(BASE[table]), table


def test_every_table_in_data_model_exists() -> None:
    conn = create_plant_db(":memory:")
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    required = {
        "site",
        "area",
        "equipment",
        "material",
        "material_lot",
        "production_order",
        "process_step",
        "genealogy",
        "specification",
        "test_result",
        "defect_code",
        "notification",
        "inventory",
        "erp_order",
    }
    assert required <= tables
    assert tables == set(ORDER), "BASE must have a row set for every table"


def test_every_check_has_a_case() -> None:
    handwritten = {n for n in _all_checks() if not n.startswith(("ck_ts__", "ck_unit__"))}
    assert handwritten == set(CHECK_CASES)


@pytest.mark.parametrize("name", sorted(_all_checks()))
def test_check_rejects_bad_write(name: str) -> None:
    table, idx, overrides = _check_case(name)
    conn = _db_up_to(table, include_table=True, skip_row=idx)
    row = {**BASE[table][idx], **overrides}
    with pytest.raises(sqlite3.IntegrityError, match=rf"CHECK constraint failed: {name}$"):
        _insert(conn, table, row)
    # The unmodified row goes in, so it was the override that was rejected.
    _insert(conn, table, BASE[table][idx])


def _foreign_keys() -> list[tuple[str, tuple[str, ...], str]]:
    conn = create_plant_db(":memory:")
    out = []
    for table in ORDER:
        groups: dict[int, list[sqlite3.Row]] = {}
        for fk in conn.execute(f"PRAGMA foreign_key_list({table})").fetchall():
            groups.setdefault(fk[0], []).append(fk)
        for rows in groups.values():
            out.append((table, tuple(r[3] for r in rows), rows[0][2]))
    return out


FOREIGN_KEYS = _foreign_keys()


def test_schema_has_foreign_keys() -> None:
    assert len(FOREIGN_KEYS) >= 20


@pytest.mark.parametrize(
    ("table", "cols", "parent"),
    FOREIGN_KEYS,
    ids=[f"{t}.{'+'.join(c)}" for t, c, _ in FOREIGN_KEYS],
)
def test_foreign_key_rejects_dangling_reference(
    table: str, cols: tuple[str, ...], parent: str
) -> None:
    idx = next((i for i, r in enumerate(BASE[table]) if all(r.get(c) is not None for c in cols)), 0)
    conn = _db_up_to(table, include_table=True, skip_row=idx)
    row = {**BASE[table][idx], **{c: "NOPE" for c in cols}}
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        _insert(conn, table, row)


def test_inventory_lot_material_pair_must_match() -> None:
    conn = _db_up_to("inventory", include_table=False)
    row = {**BASE["inventory"][0], "material_id": "M0"}  # L1 is an M1 lot
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        _insert(conn, "inventory", row)


def test_foreign_keys_are_on_for_every_connection(tmp_path) -> None:
    path = tmp_path / "p.db"
    create_plant_db(path).close()
    for _ in range(2):
        conn = connect(path)
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        conn.close()


def test_without_the_pragma_sqlite_would_accept_the_bad_write(tmp_path) -> None:
    """Shows the pragma is what makes the FK tests bite (SQLite's default is off)."""
    path = tmp_path / "p.db"
    create_plant_db(path).close()
    raw = sqlite3.connect(path)
    raw.execute(
        "INSERT INTO area (area_id, site_code, name) VALUES ('A9', 'NOPE', 'x')"
    )  # accepted: no enforcement
    raw.rollback()
    raw.close()
    conn = connect(path)
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        conn.execute("INSERT INTO area (area_id, site_code, name) VALUES ('A9', 'NOPE', 'x')")


def _unique_indexes() -> list[tuple[str, tuple[str, ...]]]:
    conn = create_plant_db(":memory:")
    out = []
    for table in ORDER:
        for _, idx_name, unique, origin, _ in conn.execute(f"PRAGMA index_list({table})"):
            if unique and origin in ("u", "pk"):
                cols = tuple(r[2] for r in conn.execute(f"PRAGMA index_info({idx_name})"))
                out.append((table, cols))
    return out


UNIQUES = _unique_indexes()


def test_every_unique_has_a_case() -> None:
    assert set(UNIQUES) == set(UNIQUE_CASES)


@pytest.mark.parametrize(
    ("table", "cols"),
    sorted(UNIQUE_CASES),
    ids=[f"{t}.{'+'.join(c)}" for t, c in sorted(UNIQUE_CASES)],
)
def test_unique_rejects_duplicate(table: str, cols: tuple[str, ...]) -> None:
    idx, overrides = UNIQUE_CASES[(table, cols)]
    conn = _db_up_to(table, include_table=True)
    row = {**BASE[table][idx], **overrides}
    expected = ", ".join(f"{table}.{c}" for c in cols)
    with pytest.raises(sqlite3.IntegrityError, match=rf"UNIQUE constraint failed: {expected}$"):
        _insert(conn, table, row)


def _not_null_columns() -> list[tuple[str, str]]:
    conn = create_plant_db(":memory:")
    out = []
    for table in ORDER:
        for _, col, _, notnull, _, pk in conn.execute(f"PRAGMA table_info({table})"):
            if notnull or pk:
                out.append((table, col))
    return out


NOT_NULLS = _not_null_columns()


@pytest.mark.parametrize(("table", "col"), NOT_NULLS, ids=[f"{t}.{c}" for t, c in NOT_NULLS])
def test_not_null_rejects_null(table: str, col: str) -> None:
    conn = _db_up_to(table, include_table=True, skip_row=0)
    row = {**BASE[table][0], col: None}
    with pytest.raises(
        sqlite3.IntegrityError, match=rf"NOT NULL constraint failed: {table}.{col}$"
    ):
        _insert(conn, table, row)


def test_strict_tables_reject_wrong_types() -> None:
    conn = _db_up_to("material_lot", include_table=False)
    row = {**BASE["material_lot"][0], "quantity": "lots"}
    with pytest.raises(sqlite3.IntegrityError, match="cannot store TEXT value in REAL column"):
        _insert(conn, "material_lot", row)


def test_ground_truth_schema_is_not_in_plant_schema() -> None:
    gt_tables = set(re.findall(r"CREATE TABLE (\w+)", GROUND_TRUTH_SCHEMA)) - {"dataset_info"}
    plant_tables = set(re.findall(r"CREATE TABLE (\w+)", PLANT_SCHEMA))
    assert gt_tables
    assert not gt_tables & plant_tables
