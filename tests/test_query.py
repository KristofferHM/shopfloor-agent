"""The read layer: read-only access, real answers on seed 7, clear errors, enforced bounds.

Known values come from the pinned seed-7 dataset (``test_determinism.PINNED_SEED7``): if the
generator changes, the pin fails first and these are updated with it.
"""

from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest

from shopfloor import query
from shopfloor.query import PlantQuery, QueryError


@pytest.fixture(scope="module")
def q(dataset: tuple[Path, Path]) -> PlantQuery:
    return PlantQuery.open(dataset[0])


# -- read-only -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO site VALUES ('XXX', 'Nowhere', 'SE')",
        "UPDATE material_lot SET status = 'blocked' WHERE lot_id = 'GP-2616-002'",
        "DELETE FROM genealogy",
        "CREATE TABLE scratch (x INTEGER)",
        "INSERT INTO erp_order (order_id, order_type, status, site_code, created_at, created_by, "
        "material_id) VALUES ('X', 'retest', 'draft', 'GOT', '2026-01-01T00:00:00', 'a', 'RM-ALU')",
    ],
)
def test_a_write_through_the_read_layer_fails(q: PlantQuery, sql: str) -> None:
    with pytest.raises(sqlite3.OperationalError, match="readonly|read-only|query_only"):
        q.conn.execute(sql)


def test_write_fails_even_with_query_only_switched_off(dataset: tuple[Path, Path]) -> None:
    """Two layers: the file is opened mode=ro, so dropping the pragma does not open a write path."""
    conn = query.open_readonly(dataset[0])
    conn.execute("PRAGMA query_only = OFF")
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("DELETE FROM genealogy")
    assert conn.execute("SELECT count(*) FROM genealogy").fetchone()[0] > 0


def test_open_refuses_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        query.open_readonly(tmp_path / "nope.db")
    assert not (tmp_path / "nope.db").exists()


def test_opening_does_not_change_the_file(dataset: tuple[Path, Path]) -> None:
    before = dataset[0].read_bytes()
    pq = PlantQuery.open(dataset[0])
    pq.lot_genealogy("GP-2616-002")
    pq.close()
    assert dataset[0].read_bytes() == before


# -- lot_genealogy -------------------------------------------------------------------------


def test_genealogy_up_reaches_the_known_compound_and_its_mixer_step(q: PlantQuery) -> None:
    g = q.lot_genealogy("GP-2616-002", direction="up", depth=3)
    lots = {lot["lot_id"]: lot for lot in g["lots"]}
    assert {"SH-2615-002", "CP-2615-002", "LIN-2613-001", "CAT-2613-001"} <= set(lots)
    hops = {(e["parent_lot_id"], e["child_lot_id"]): e["hop"] for e in g["edges"]}
    assert hops[("SH-2615-002", "GP-2616-002")] == 1
    assert hops[("CP-2615-002", "SH-2615-002")] == 2
    mix = [s for s in lots["CP-2615-002"]["transformation"] if s["step"] == "mix"]
    assert mix == [
        {
            "step_id": "PS-003337",
            "step": "mix",
            "equipment_id": "MX-02",
            "started_at": "2026-04-06T06:00:00",
            "ended_at": "2026-04-06T07:00:00",
        }
    ]
    assert lots["CP-2615-002"]["site_code"] == "GOT"
    assert lots["GP-2616-002"]["site_code"] == "SHA"
    assert all(e["direction"] == "up" for e in g["edges"])


def test_genealogy_depth_limits_the_walk(q: PlantQuery) -> None:
    g = q.lot_genealogy("GP-2616-002", direction="up", depth=1)
    assert {e["parent_lot_id"] for e in g["edges"]} == {"SH-2615-002", "LIN-2613-001"}
    assert max(e["hop"] for e in g["edges"]) == 1


def test_genealogy_down_from_a_compound_reaches_finished_pads(q: PlantQuery) -> None:
    g = q.lot_genealogy("CP-2615-002", direction="down", depth=2)
    assert ("SH-2615-002", "GP-2616-002") in {
        (e["parent_lot_id"], e["child_lot_id"]) for e in g["edges"]
    }


def test_genealogy_is_bounded_and_says_so(q: PlantQuery) -> None:
    g = q.lot_genealogy("ALU-2604-001", direction="down", depth=query.MAX_GENEALOGY_DEPTH)
    assert len(g["lots"]) == query.MAX_GENEALOGY_LOTS
    assert g["truncated"] is True


def test_genealogy_unknown_lot_is_an_error_not_an_empty_tree(q: PlantQuery) -> None:
    with pytest.raises(QueryError, match="unknown lot: 'GP-9999-999'"):
        q.lot_genealogy("GP-9999-999")


@pytest.mark.parametrize("kwargs", [{"depth": 0}, {"depth": 6}, {"direction": "sideways"}])
def test_genealogy_rejects_out_of_range_arguments(q: PlantQuery, kwargs: dict) -> None:
    with pytest.raises(QueryError):
        q.lot_genealogy("GP-2616-002", **kwargs)


def test_genealogy_is_cycle_safe(tmp_path: Path, dataset: tuple[Path, Path]) -> None:
    """A cycle planted in a copy of the data does not loop and visits each lot once."""
    copy = tmp_path / "cyclic.db"
    src = sqlite3.connect(dataset[0])
    dst = sqlite3.connect(copy)
    src.backup(dst)
    dst.execute(
        "INSERT INTO genealogy VALUES ('GP-2616-002', 'CP-2615-002', 1.0)"
    )  # pad -> compound closes a loop compound -> sheet -> pad -> compound
    dst.commit()
    dst.close()
    g = PlantQuery.open(copy).lot_genealogy("CP-2615-002", direction="both", depth=5)
    ids = [lot["lot_id"] for lot in g["lots"]]
    assert len(ids) == len(set(ids))
    up_edges = [e for e in g["edges"] if e["direction"] == "up"]
    assert len(up_edges) == len({(e["parent_lot_id"], e["child_lot_id"]) for e in up_edges})


# -- tests_for_lot -------------------------------------------------------------------------


def test_known_out_of_spec_test_comes_back_with_its_limit(q: PlantQuery) -> None:
    t = q.tests_for_lot("SH-2615-002")
    by_id = {r["result_id"]: r for r in t["results"]}
    bad = by_id["TR-002327"]
    assert bad["property"] == "thermal_impedance"
    assert bad["value"] == 0.329
    assert bad["spec_max"] == 0.3
    assert bad["spec_min"] is None
    assert bad["passed"] is False
    assert [r["result_id"] for r in t["results"] if r["passed"] is False] == ["TR-002327"]


def test_tests_for_a_lot_without_tests_is_empty_not_an_error(q: PlantQuery) -> None:
    t = q.tests_for_lot("CAT-2613-001")
    assert t["results"] == [] and t["total"] == 0


def test_tests_for_unknown_lot_is_an_error(q: PlantQuery) -> None:
    with pytest.raises(QueryError, match="unknown lot"):
        q.tests_for_lot("nope")


# -- sibling_lots --------------------------------------------------------------------------


def test_siblings_share_a_parent_and_sit_inside_the_window(q: PlantQuery) -> None:
    s = q.sibling_lots("GP-2616-002", window_days=14)
    assert s["siblings"], "a pad cut from a shared liner roll has siblings"
    parents = {r["parent_lot_id"] for r in q.lot_genealogy("GP-2616-002", "up", 1)["edges"]}
    for sib in s["siblings"]:
        assert sib["lot_id"] != "GP-2616-002"
        assert sib["days_apart"] <= 14
        assert {p["parent_lot_id"] for p in sib["shared_parents"]} <= parents
    by_id = {sib["lot_id"]: sib for sib in s["siblings"]}
    assert {
        "parent_lot_id": "LIN-2613-001",
        "parent_material_id": "RM-LINER",
        "relation": "shared_parent_roll",
    } in by_id["GP-2616-001"]["shared_parents"]
    assert s["siblings"] == sorted(s["siblings"], key=lambda x: (x["days_apart"], x["lot_id"]))


def test_a_narrower_window_gives_a_subset(q: PlantQuery) -> None:
    wide = {s["lot_id"] for s in q.sibling_lots("CP-2615-002", 30)["siblings"]}
    narrow = {s["lot_id"] for s in q.sibling_lots("CP-2615-002", 2)["siblings"]}
    assert narrow and narrow < wide


def test_siblings_are_bounded(q: PlantQuery) -> None:
    s = q.sibling_lots("GP-2616-002", window_days=query.MAX_SIBLING_WINDOW_DAYS)
    assert len(s["siblings"]) <= query.MAX_SIBLINGS
    assert s["truncated"] == (s["total"] > query.MAX_SIBLINGS)
    assert s["truncated"] is True


def test_raw_lot_has_no_siblings(q: PlantQuery) -> None:
    assert q.sibling_lots("ALU-2604-001")["siblings"] == []


@pytest.mark.parametrize("window", [-1, 91])
def test_sibling_window_is_checked(q: PlantQuery, window: int) -> None:
    with pytest.raises(QueryError, match="window_days"):
        q.sibling_lots("GP-2616-002", window)


# -- defect_catalogue ----------------------------------------------------------------------


def test_catalogue_has_d01_to_d09(q: PlantQuery) -> None:
    codes = [d["code"] for d in q.defect_catalogue()["defects"]]
    assert codes == [f"D0{i}" for i in range(1, 10)]


def test_one_catalogue_entry(q: PlantQuery) -> None:
    (d02,) = q.defect_catalogue("D02")["defects"]
    assert d02["description"] == "Filler agglomerates"
    assert "mixer wear" in d02["typical_causes"]
    assert d02["typical_evidence"] == ["thermal_impedance", "flow_rate"]


def test_unknown_defect_code_is_an_error(q: PlantQuery) -> None:
    with pytest.raises(QueryError, match="unknown defect code"):
        q.defect_catalogue("D10")


# -- inventory -----------------------------------------------------------------------------


def test_inventory_matches_the_table(q: PlantQuery) -> None:
    inv = q.inventory(material_id="RM-ALU", site_code="GOT")
    expected = q.conn.execute(
        "SELECT count(*), sum(quantity) FROM inventory WHERE material_id = 'RM-ALU' "
        "AND site_code = 'GOT'"
    ).fetchone()
    assert inv["total"] == expected[0] > 0
    assert inv["total_quantity_by_unit"] == {"kg": pytest.approx(expected[1])}
    assert {r["material_id"] for r in inv["rows"]} == {"RM-ALU"}


def test_inventory_is_bounded(q: PlantQuery) -> None:
    inv = q.inventory()
    assert len(inv["rows"]) == min(inv["total"], query.MAX_INVENTORY_ROWS)
    assert inv["truncated"] == (inv["total"] > query.MAX_INVENTORY_ROWS)


@pytest.mark.parametrize(
    "kwargs, msg",
    [({"material_id": "RM-NOPE"}, "unknown material"), ({"site_code": "XXX"}, "unknown site")],
)
def test_inventory_unknown_filters_are_errors(q: PlantQuery, kwargs: dict, msg: str) -> None:
    with pytest.raises(QueryError, match=msg):
        q.inventory(**kwargs)


# -- find_lots -----------------------------------------------------------------------------


def test_find_lots_applies_every_filter(q: PlantQuery) -> None:
    f = q.find_lots(material_id="PAD-H20", site_code="SHA", created_after="2026-10-01")
    assert f["lots"]
    for lot in f["lots"]:
        assert lot["material_id"] == "PAD-H20" and lot["site_code"] == "SHA"
        assert lot["created_at"] > "2026-10-01"
    assert f["lots"] == sorted(f["lots"], key=lambda r: (r["created_at"], r["lot_id"]))


def test_find_lots_by_status(q: PlantQuery) -> None:
    f = q.find_lots(material_id="SHT-H20", status="quarantine")
    assert "SH-2615-002" in {lot["lot_id"] for lot in f["lots"]}
    assert {lot["status"] for lot in f["lots"]} == {"quarantine"}


def test_find_lots_is_bounded(q: PlantQuery) -> None:
    f = q.find_lots()
    assert len(f["lots"]) == query.MAX_FOUND_LOTS and f["truncated"] is True


@pytest.mark.parametrize(
    "kwargs, msg",
    [
        ({"created_after": "last week"}, "created_after"),
        ({"created_after": "2026-02-30"}, "not a real date"),
        ({"status": "scrapped"}, "unknown status"),
        ({"material_id": "PAD-X99"}, "unknown material"),
    ],
)
def test_find_lots_rejects_bad_filters(q: PlantQuery, kwargs: dict, msg: str) -> None:
    with pytest.raises(QueryError, match=msg):
        q.find_lots(**kwargs)


def test_identifiers_are_bound_not_spliced(q: PlantQuery) -> None:
    """A lot id shaped like SQL is just an unknown lot."""
    with pytest.raises(QueryError, match="unknown lot"):
        q.lot_genealogy("x' OR '1'='1")
    with pytest.raises(QueryError, match="unknown material"):
        q.find_lots(material_id="RM-ALU' OR 1=1 --")
