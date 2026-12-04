"""Genealogy integrity: no cycles, no orphan parents, consumption never exceeds production."""

from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest

from shopfloor.db import connect

EPS = 1e-6


@pytest.fixture(scope="module")
def plant(dataset: tuple[Path, Path]) -> sqlite3.Connection:
    return connect(dataset[0])


def test_genealogy_is_acyclic(plant: sqlite3.Connection) -> None:
    edges = plant.execute("SELECT parent_lot_id, child_lot_id FROM genealogy").fetchall()
    assert edges
    indegree: dict[str, int] = {}
    children: dict[str, list[str]] = {}
    for parent, child in edges:
        indegree.setdefault(parent, 0)
        indegree[child] = indegree.get(child, 0) + 1
        children.setdefault(parent, []).append(child)
    queue = [n for n, d in indegree.items() if d == 0]
    visited = 0
    while queue:
        node = queue.pop()
        visited += 1
        for c in children.get(node, []):
            indegree[c] -= 1
            if indegree[c] == 0:
                queue.append(c)
    assert visited == len(indegree), "genealogy contains a cycle"


def test_no_orphan_parents_or_children(plant: sqlite3.Connection) -> None:
    dangling = plant.execute(
        "SELECT g.parent_lot_id, g.child_lot_id FROM genealogy g "
        "LEFT JOIN material_lot p ON p.lot_id = g.parent_lot_id "
        "LEFT JOIN material_lot c ON c.lot_id = g.child_lot_id "
        "WHERE p.lot_id IS NULL OR c.lot_id IS NULL"
    ).fetchall()
    assert dangling == []


def test_every_produced_lot_has_parents_and_raw_lots_have_none(plant: sqlite3.Connection) -> None:
    produced_without_parent = plant.execute(
        "SELECT lot_id FROM material_lot l WHERE production_order_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM genealogy g WHERE g.child_lot_id = l.lot_id)"
    ).fetchall()
    assert produced_without_parent == []
    raw_with_parent = plant.execute(
        "SELECT lot_id FROM material_lot l WHERE supplier_id IS NOT NULL "
        "AND EXISTS (SELECT 1 FROM genealogy g WHERE g.child_lot_id = l.lot_id)"
    ).fetchall()
    assert raw_with_parent == []


def test_consumption_never_exceeds_production(plant: sqlite3.Connection) -> None:
    over = plant.execute(
        "SELECT l.lot_id, l.quantity, sum(g.quantity_consumed) FROM material_lot l "
        "JOIN genealogy g ON g.parent_lot_id = l.lot_id GROUP BY l.lot_id "
        f"HAVING sum(g.quantity_consumed) > l.quantity + {EPS}"
    ).fetchall()
    assert over == []


def test_inventory_never_exceeds_what_is_left(plant: sqlite3.Connection) -> None:
    over = plant.execute(
        "SELECT l.lot_id FROM material_lot l "
        "JOIN (SELECT lot_id, sum(quantity) AS q FROM inventory GROUP BY lot_id) i USING (lot_id) "
        "LEFT JOIN (SELECT parent_lot_id AS lot_id, sum(quantity_consumed) AS c FROM genealogy "
        "GROUP BY parent_lot_id) g USING (lot_id) "
        f"WHERE i.q > l.quantity - coalesce(g.c, 0) + {EPS}"
    ).fetchall()
    assert over == []


def test_parents_exist_before_children(plant: sqlite3.Connection) -> None:
    late = plant.execute(
        "SELECT g.parent_lot_id, g.child_lot_id FROM genealogy g "
        "JOIN material_lot p ON p.lot_id = g.parent_lot_id "
        "JOIN process_step s ON s.lot_id = g.child_lot_id "
        "GROUP BY g.parent_lot_id, g.child_lot_id "
        "HAVING max(p.created_at) > min(s.started_at)"
    ).fetchall()
    assert late == []
