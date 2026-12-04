from __future__ import annotations

from pathlib import Path
import re
import sqlite3

import pytest

from shopfloor.db import connect


@pytest.fixture(scope="module")
def plant(dataset: tuple[Path, Path]) -> sqlite3.Connection:
    return connect(dataset[0])


@pytest.fixture(scope="module")
def gt(dataset: tuple[Path, Path]) -> sqlite3.Connection:
    return connect(dataset[1])


def test_every_notification_has_exactly_one_label(
    plant: sqlite3.Connection, gt: sqlite3.Connection
) -> None:
    notes = {r[0] for r in plant.execute("SELECT notification_id FROM notification")}
    labels = [r[0] for r in gt.execute("SELECT notification_id FROM notification_label")]
    assert len(labels) == len(set(labels))
    assert set(labels) == notes


def test_volumes_and_sources(plant: sqlite3.Connection, gt: sqlite3.Connection) -> None:
    by_label = dict(gt.execute("SELECT label, count(*) FROM notification_label GROUP BY 1"))
    assert 280 <= by_label["fault"] <= 320
    assert 45 <= by_label["no_findable_cause"] <= 55
    sources = {r[0] for r in plant.execute("SELECT DISTINCT source FROM notification")}
    assert sources == {"production", "qc", "customer"}
    per_fault = dict(
        gt.execute(
            "SELECT fault_id, count(*) FROM notification_label "
            "WHERE fault_id IS NOT NULL GROUP BY 1"
        )
    )
    assert set(per_fault) == {r[0] for r in gt.execute("SELECT fault_id FROM fault")}


def test_notification_ids_do_not_reveal_label(
    plant: sqlite3.Connection, gt: sqlite3.Connection
) -> None:
    """IDs follow report time, so unexplained ones are interleaved with the rest."""
    order = [
        r[0]
        for r in plant.execute(
            "SELECT notification_id FROM notification ORDER BY reported_at, lot_id"
        )
    ]
    assert order == sorted(order)
    unexplained = [
        r[0]
        for r in gt.execute("SELECT notification_id FROM notification_label WHERE fault_id IS NULL")
    ]
    positions = sorted(order.index(n) for n in unexplained)
    assert positions[0] < len(order) // 4 and positions[-1] > 3 * len(order) // 4


def test_qc_notifications_quote_a_real_test_value(plant: sqlite3.Connection) -> None:
    rows = plant.execute("SELECT lot_id, text FROM notification WHERE source = 'qc'").fetchall()
    quoted = 0
    for lot, text in rows:
        m = re.search(r": (\w[\w ]*?) (\d+\.\d+) ", text)
        if not m:
            continue  # visual-only QC flags carry no number
        quoted += 1
        values = [
            v for (v,) in plant.execute("SELECT value FROM test_result WHERE lot_id = ?", (lot,))
        ]
        assert any(abs(v - float(m.group(2))) < 1e-9 for v in values), text
    assert quoted >= 80


def test_notifications_follow_the_lot(plant: sqlite3.Connection) -> None:
    bad = plant.execute(
        "SELECT n.notification_id FROM notification n JOIN material_lot l USING (lot_id) "
        "WHERE n.reported_at < l.created_at OR instr(n.text, l.lot_id) = 0"
    ).fetchall()
    assert bad == []
