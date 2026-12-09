"""``candidate_causes``: bounded, deterministic, real IDs only, and blind to the ground truth."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

import pytest

from shopfloor import candidates as cand
from shopfloor.candidates import (
    MAX_CANDIDATES,
    MAX_RECORDS_PER_CANDIDATE,
    NEAR_LIMIT_SHARE,
    PLANT_TABLES,
    candidate_causes,
)
from shopfloor.evaluate import record_ids
from shopfloor.query import PlantQuery, QueryError
from shopfloor.schema import GROUND_TRUTH_SCHEMA, MECHANISMS, PLANT_SCHEMA

MODULE = Path(cand.__file__)
_TABLE_RE = re.compile(r"CREATE TABLE (\w+)")
PLANT_SCHEMA_TABLES = set(_TABLE_RE.findall(PLANT_SCHEMA))
GROUND_TRUTH_TABLES = set(_TABLE_RE.findall(GROUND_TRUTH_SCHEMA)) - {"dataset_info"}


@pytest.fixture(scope="module")
def plant(dataset: tuple[Path, Path]) -> Iterator[PlantQuery]:
    q = PlantQuery.open(dataset[0])
    yield q
    q.close()


@pytest.fixture(scope="module")
def notifications(plant: PlantQuery) -> list[str]:
    return [r[0] for r in plant.conn.execute("SELECT notification_id FROM notification ORDER BY 1")]


@pytest.fixture(scope="module")
def every(plant: PlantQuery, notifications: list[str]) -> dict[str, dict[str, Any]]:
    return {n: candidate_causes(plant, n) for n in notifications}


# -- the ground truth is out of reach -------------------------------------------------------------


def test_module_imports_nothing_but_the_plant_read_layer() -> None:
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert {m for m in imported if m.startswith("shopfloor")} == {"shopfloor.query"}
    assert imported <= {"__future__", "datetime", "typing", "shopfloor.query"}


def test_importing_it_loads_no_ground_truth_side_module() -> None:
    code = (
        "import sys, shopfloor.candidates; "
        "print(sorted(m for m in sys.modules if m.startswith('shopfloor')))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    loaded = set(ast.literal_eval(out.strip()))
    assert not loaded & {
        "shopfloor.evaluate",
        "shopfloor.faults",
        "shopfloor.generate",
        "shopfloor.db",
        "shopfloor.arms",
    }


def test_its_sql_reads_plant_tables_only() -> None:
    source = MODULE.read_text(encoding="utf-8")
    sql = " ".join(
        v
        for k, v in vars(cand).items()
        if k.startswith("_") and k.endswith("_SQL") and isinstance(v, str)
    )
    read = set(re.findall(r"\b(?:FROM|JOIN)\s+(\w+)", sql))
    assert read == set(PLANT_TABLES)
    assert set(PLANT_TABLES) <= PLANT_SCHEMA_TABLES
    assert not set(PLANT_TABLES) & GROUND_TRUTH_TABLES
    # Every identifier and every non-docstring string in the code; prose in docstrings is not code.
    tree = ast.parse(source)
    docstrings = {
        id(n.body[0].value)
        for n in ast.walk(tree)
        if isinstance(n, ast.Module | ast.FunctionDef | ast.ClassDef)
        and n.body
        and isinstance(n.body[0], ast.Expr)
        and isinstance(n.body[0].value, ast.Constant)
    }
    words = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            words.append(n.id)
        elif isinstance(n, ast.Attribute):
            words.append(n.attr)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings:
            words.append(n.value)
    code = "\n".join(words)
    for name in [*GROUND_TRUTH_TABLES, "ground_truth", "GROUND_TRUTH_FILENAME", "label"]:
        assert not re.search(rf"\b{name}\b", code, re.IGNORECASE), name
    for call in ("open", "connect", "Path", "sqlite3", "Truth", "evaluate"):
        assert call not in words, call


def test_it_works_with_no_ground_truth_file_beside_the_plant(
    dataset: tuple[Path, Path], tmp_path: Path, every: dict[str, dict[str, Any]]
) -> None:
    alone = tmp_path / "plant.db"
    shutil.copyfile(dataset[0], alone)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["plant.db"]
    q = PlantQuery.open(alone)
    try:
        for n, expected in every.items():
            assert candidate_causes(q, n) == expected
    finally:
        q.close()


# -- bounded, deterministic, real IDs ------------------------------------------------------------


def test_bounded(every: dict[str, dict[str, Any]]) -> None:
    for out in every.values():
        assert len(out["candidates"]) <= MAX_CANDIDATES
        assert out["truncated"] == (out["total"] > MAX_CANDIDATES)
        assert [c["rank"] for c in out["candidates"]] == list(range(1, len(out["candidates"]) + 1))
        for c in out["candidates"]:
            assert 1 <= len(c["records"]) <= MAX_RECORDS_PER_CANDIDATE
            assert c["anomalous_records"] >= len(c["records"])


def test_deterministic(plant: PlantQuery, dataset: tuple[Path, Path], every: dict) -> None:
    other = PlantQuery.open(dataset[0])
    try:
        for n in list(every)[:: max(1, len(every) // 40)]:
            assert candidate_causes(plant, n) == candidate_causes(other, n) == every[n]
    finally:
        other.close()


def test_every_id_is_a_real_record(
    dataset: tuple[Path, Path], every: dict[str, dict[str, Any]]
) -> None:
    known = record_ids(dataset[0])
    for out in every.values():
        for c in out["candidates"]:
            assert c["entity_kind"] in ("material_lot", "equipment")
            assert c["entity_id"] in known
            for r in c["records"]:
                assert r["cite"] in known
                if r.get("spec_id") is not None:
                    assert r["spec_id"] in known


def test_it_states_data_never_a_cause(every: dict[str, dict[str, Any]]) -> None:
    fault_id = re.compile(r"\bF0\d\b")
    allowed = {
        "tier", "record_table", "cite", "lot_id", "property", "value", "unit", "spec_id",
        "spec_min", "spec_max", "relation", "at", "kind", "measurement", "limit_max",
    }  # fmt: skip
    for out in every.values():
        text = repr(out)
        assert not fault_id.search(text)
        assert not any(m in text for m in MECHANISMS)
        for c in out["candidates"]:
            assert set(c) == {"rank", "entity_kind", "entity_id", "anomalous_records", "records"}
            for r in c["records"]:
                assert set(r) <= allowed


def test_each_record_is_the_anomaly_it_claims(
    plant: PlantQuery, every: dict[str, dict[str, Any]]
) -> None:
    for out in every.values():
        for c in out["candidates"]:
            for r in c["records"]:
                v, lo, hi = r["value"], r.get("spec_min"), r.get("spec_max")
                if r["relation"] == "below_min":
                    assert v < lo
                elif r["relation"] == "above_max":
                    assert v > hi
                elif r["relation"] == "above_limit":
                    assert v > r["limit_max"]
                elif r["relation"].startswith("within_10pct"):
                    assert r["record_table"] == "test_result"
                    assert (lo is None or v >= lo) and (hi is None or v <= hi)
                    if r["relation"].endswith("min"):
                        band = NEAR_LIMIT_SHARE * (hi - lo if hi is not None else abs(lo))
                        assert v - lo <= band
                    else:
                        band = NEAR_LIMIT_SHARE * (hi - lo if lo is not None else abs(hi))
                        assert hi - v <= band
                else:
                    assert r["relation"] == "entry_in_window"
                    assert r["record_table"] == "maintenance_log"
                if r["record_table"] in ("test_result", "maintenance_log"):
                    assert r["at"] <= out["reported_at"]


def test_maintenance_is_on_a_machine_that_processed_the_chain(
    plant: PlantQuery, every: dict[str, dict[str, Any]]
) -> None:
    for n, out in list(every.items())[:60]:
        chain = plant.lot_genealogy(out["lot_id"], "up", 5)["lots"]
        machines = {s["equipment_id"] for lot in chain for s in lot["transformation"]}
        for c in out["candidates"]:
            if c["entity_kind"] == "equipment":
                assert c["entity_id"] in machines, n
            else:
                assert c["entity_id"] in {lot["lot_id"] for lot in chain}, n


def test_ranked_by_tier_then_earliest(every: dict[str, dict[str, Any]]) -> None:
    for out in every.values():
        keys = [
            (c["records"][0]["tier"], c["records"][0]["at"], c["entity_id"])
            for c in out["candidates"]
        ]
        assert keys == sorted(keys)


def test_unknown_notification_is_refused(plant: PlantQuery) -> None:
    with pytest.raises(QueryError, match="unknown notification: 'QN-99999'"):
        candidate_causes(plant, "QN-99999")
