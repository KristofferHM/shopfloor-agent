"""Injected faults are recorded in the ground truth and actually present in the plant data, and
the plant database cannot reach the ground truth."""

from __future__ import annotations

from pathlib import Path
import re
import sqlite3

import pytest

from plant_trace import Finding, anomalies, out_of_spec_tests, resolve
from shopfloor.db import connect


@pytest.fixture(scope="module")
def plant(dataset: tuple[Path, Path]) -> sqlite3.Connection:
    return connect(dataset[0])


@pytest.fixture(scope="module")
def gt(dataset: tuple[Path, Path]) -> sqlite3.Connection:
    return connect(dataset[1])


def test_at_least_six_distinct_mechanisms(gt: sqlite3.Connection) -> None:
    rows = gt.execute(
        "SELECT mechanism, entity_table, entity_id, window_start, window_end FROM fault"
    ).fetchall()
    assert len({r[0] for r in rows}) >= 6
    for mech, table, entity, start, end in rows:
        assert table in ("material_lot", "equipment"), mech
        assert entity, mech
        assert start <= end, mech


def test_fault_entities_and_evidence_exist_in_plant(
    plant: sqlite3.Connection, gt: sqlite3.Connection
) -> None:
    for fid, table, entity in gt.execute("SELECT fault_id, entity_table, entity_id FROM fault"):
        assert resolve(plant, table, entity) is not None, fid
        evidence = gt.execute(
            "SELECT record_table, record_key FROM fault_evidence WHERE fault_id = ?", (fid,)
        ).fetchall()
        assert evidence, fid
        for rtable, rkey in evidence:
            assert resolve(plant, rtable, rkey) is not None, (fid, rtable, rkey)


def test_every_exposed_lot_shows_its_fault_in_plant_data(
    plant: sqlite3.Connection, gt: sqlite3.Connection
) -> None:
    faults = {
        fid: (t, e)
        for fid, t, e in gt.execute("SELECT fault_id, entity_table, entity_id FROM fault")
    }
    cache: dict[str, list[Finding]] = {}
    for fid, lot in gt.execute("SELECT fault_id, lot_id FROM exposed_lot"):
        assert resolve(plant, "material_lot", lot) is not None, lot
        entities = {(f.entity_table, f.entity_id) for f in anomalies(plant, lot, cache)}
        assert faults[fid] in entities, (fid, lot)


def test_unexposed_lots_are_clean(plant: sqlite3.Connection, gt: sqlite3.Connection) -> None:
    """Baseline noise never produces an anomaly or an out-of-spec test: only faults do."""
    exposed = {r[0] for r in gt.execute("SELECT lot_id FROM exposed_lot")}
    produced = [
        r[0]
        for r in plant.execute(
            "SELECT lot_id FROM material_lot WHERE production_order_id IS NOT NULL"
        )
    ]
    clean = [lot for lot in produced if lot not in exposed]
    assert len(clean) > 3000
    cache: dict[str, list[Finding]] = {}
    for lot in clean:
        assert anomalies(plant, lot, cache) == [], lot
    oos_lots = {
        lot
        for (lot,) in plant.execute(
            "SELECT t.lot_id FROM test_result t JOIN material_lot l USING (lot_id) "
            "JOIN specification s ON s.material_id = l.material_id AND s.property = t.property "
            "WHERE t.value < coalesce(s.min_value, t.value) "
            "OR t.value > coalesce(s.max_value, t.value)"
        )
    }
    assert oos_lots, "faults produced no out-of-spec results at all"
    assert not oos_lots - exposed
    assert all(out_of_spec_tests(plant, [lot]) for lot in sorted(oos_lots)[:20])
    faulty_raw = {
        e for (e,) in gt.execute("SELECT entity_id FROM fault WHERE entity_table = 'material_lot'")
    }
    raw = [
        r[0] for r in plant.execute("SELECT lot_id FROM material_lot WHERE supplier_id IS NOT NULL")
    ]
    for lot in raw:
        assert bool(anomalies(plant, lot, cache)) == (lot in faulty_raw), lot


# ----------------------------------------------------------------------------- the boundary
def test_plant_db_has_no_ground_truth_objects(
    plant: sqlite3.Connection, gt: sqlite3.Connection
) -> None:
    gt_tables = {r[0] for r in gt.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    gt_tables.discard("dataset_info")
    plant_objects = plant.execute(
        "SELECT type, name, coalesce(sql, '') FROM sqlite_master"
    ).fetchall()
    assert not {name for _, name, _ in plant_objects} & gt_tables
    assert not [o for o in plant_objects if o[0] in ("view", "trigger")]
    ddl = "\n".join(sql for _, _, sql in plant_objects).lower()
    for word in ("ground_truth", "label", "fault", "mechanism", "exposed", "attach"):
        assert word not in ddl, word


def test_opening_only_the_plant_file_cannot_reach_a_label(dataset: tuple[Path, Path]) -> None:
    conn = connect(dataset[0])
    assert [r[1] for r in conn.execute("PRAGMA database_list")] == ["main"]
    for table in ("notification_label", "fault", "exposed_lot", "notification_chain"):
        with pytest.raises(sqlite3.OperationalError, match="no such table"):
            conn.execute(f"SELECT * FROM {table}")


def test_no_ground_truth_values_leak_into_plant_text(
    plant: sqlite3.Connection, gt: sqlite3.Connection
) -> None:
    fault_ids = {r[0] for r in gt.execute("SELECT fault_id FROM fault")}
    mechanisms = [r[0] for r in gt.execute("SELECT mechanism FROM fault")]
    pattern = re.compile("|".join(re.escape(m) for m in mechanisms))
    for (table,) in plant.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
        for row in plant.execute(f"SELECT * FROM {table}"):
            for v in row:
                if isinstance(v, str):
                    assert v not in fault_ids, (table, v)
                    assert not pattern.search(v), (table, v)
