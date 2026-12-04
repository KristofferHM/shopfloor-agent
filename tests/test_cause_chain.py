"""Every labelled notification has a findable cause chain inside the plant data, and every
unexplained one has none.

For each notification the test walks up from the notification's lot through genealogy, process
steps, certificates and maintenance using only the plant database (``plant_trace``), then checks
the ground-truth label against what that walk found:

- the labelled entity must be among the anomalies the walk finds on its own;
- every hop of the recorded chain must exist in the plant database and be reachable from the lot;
- the genealogy hops must form an unbroken path from the lot to the record holding the evidence;
- the evidence records must be ones the walk flagged for that entity.

Any notification failing any of these fails the test, named in the message.
"""

from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest

from plant_trace import Finding, anomalies, out_of_spec_tests, reachable_records, resolve, upstream
from shopfloor.db import connect


@pytest.fixture(scope="module")
def plant(dataset: tuple[Path, Path]) -> sqlite3.Connection:
    return connect(dataset[0])


@pytest.fixture(scope="module")
def gt(dataset: tuple[Path, Path]) -> sqlite3.Connection:
    return connect(dataset[1])


def _labelled(gt: sqlite3.Connection) -> list[tuple[str, str, str, str]]:
    return gt.execute(
        "SELECT l.notification_id, f.fault_id, f.entity_table, f.entity_id "
        "FROM notification_label l JOIN fault f USING (fault_id) ORDER BY 1"
    ).fetchall()


def _evidence_lot(plant: sqlite3.Connection, table: str, key: str) -> str:
    if table == "certificate_value":
        return key.split("|")[0]
    step_id = key.split("|")[0]
    return plant.execute(
        "SELECT lot_id FROM process_step WHERE step_id = ?", (step_id,)
    ).fetchone()[0]


def chain_failures(
    plant: sqlite3.Connection, gt: sqlite3.Connection, only: set[str] | None = None
) -> list[str]:
    cache: dict[str, list[Finding]] = {}
    failures: list[str] = []
    for nid, fid, entity_table, entity_id in _labelled(gt):
        if only is not None and nid not in only:
            continue
        (lot,) = plant.execute(
            "SELECT lot_id FROM notification WHERE notification_id = ?", (nid,)
        ).fetchone()
        findings = [
            f
            for f in anomalies(plant, lot, cache)
            if (f.entity_table, f.entity_id) == (entity_table, entity_id)
        ]
        if not findings:
            failures.append(f"{nid} ({fid}): walk from {lot} never reaches {entity_id}")
            continue
        flagged = {r for f in findings for r in f.records}
        reachable = reachable_records(plant, lot) | {("notification", nid)}
        chain = gt.execute(
            "SELECT record_table, record_key FROM notification_chain "
            "WHERE notification_id = ? ORDER BY hop",
            (nid,),
        ).fetchall()
        if not chain or chain[0] != ("notification", nid):
            failures.append(f"{nid}: chain does not start at the notification")
            continue
        for table, key in chain:
            if resolve(plant, table, key) is None:
                failures.append(f"{nid}: {table} {key} not in plant database")
            elif (table, key) not in reachable:
                failures.append(f"{nid}: {table} {key} not reachable from {lot}")
        edges = [key.split("|") for table, key in chain if table == "genealogy"]
        evidence = [
            (t, k)
            for t, k in chain
            if t in ("certificate_value", "process_parameter", "maintenance_log")
        ]
        if not evidence:
            failures.append(f"{nid}: chain names no evidence record")
            continue
        if not set(evidence) <= flagged:
            failures.append(f"{nid}: evidence {evidence} is not what the walk flags")
        anchor_table, anchor_key = next(
            (t, k) for t, k in chain if t in ("certificate_value", "process_step")
        )
        target = _evidence_lot(plant, anchor_table, anchor_key)
        node = lot
        for parent, child in edges:
            if child != node:
                failures.append(f"{nid}: genealogy hop {parent}->{child} breaks the path")
                break
            node = parent
        if node != target:
            failures.append(f"{nid}: path ends at {node}, evidence sits on {target}")
    return failures


def test_every_labelled_notification_has_a_findable_chain(
    plant: sqlite3.Connection, gt: sqlite3.Connection
) -> None:
    assert len(_labelled(gt)) >= 280
    failures = chain_failures(plant, gt)
    assert failures == [], "\n".join(failures[:30])


def test_chain_check_fails_when_a_link_is_broken(
    plant: sqlite3.Connection, gt: sqlite3.Connection
) -> None:
    """The check above is not vacuous: break one link per mechanism in a copy and it fails."""
    broken = sqlite3.connect(":memory:")
    plant.backup(broken)
    picks: dict[str, str] = {}
    for nid, fid, _, _ in _labelled(gt):
        picks.setdefault(fid, nid)
    for nid in picks.values():
        hops = gt.execute(
            "SELECT record_table, record_key FROM notification_chain "
            "WHERE notification_id = ? ORDER BY hop",
            (nid,),
        ).fetchall()
        genealogy = [k for t, k in hops if t == "genealogy"]
        if genealogy:  # cut the lot off from its cause
            parent, child = genealogy[-1].split("|")
            broken.execute(
                "DELETE FROM genealogy WHERE parent_lot_id = ? AND child_lot_id = ?",
                (parent, child),
            )
        else:  # cause sits on the lot itself: put the actual back on setpoint
            step_id, param = next(k for t, k in hops if t == "process_parameter").split("|")
            broken.execute(
                "UPDATE process_parameter SET actual = setpoint "
                "WHERE step_id = ? AND parameter = ?",
                (step_id, param),
            )
    failures = chain_failures(broken, gt, only=set(picks.values()))
    failed_ids = {f.split(" ")[0].rstrip(":") for f in failures}
    assert failed_ids == set(picks.values()), failures


def test_unexplained_notifications_have_nothing_to_find(
    plant: sqlite3.Connection, gt: sqlite3.Connection
) -> None:
    rows = gt.execute(
        "SELECT notification_id FROM notification_label WHERE label = 'no_findable_cause'"
    ).fetchall()
    assert len(rows) >= 45
    for (nid,) in rows:
        (lot,) = plant.execute(
            "SELECT lot_id FROM notification WHERE notification_id = ?", (nid,)
        ).fetchone()
        assert anomalies(plant, lot) == [], nid
        assert out_of_spec_tests(plant, upstream(plant, lot)) == [], nid
        assert (
            gt.execute(
                "SELECT count(*) FROM notification_chain WHERE notification_id = ?", (nid,)
            ).fetchone()[0]
            == 0
        )


def test_labelled_lots_carry_only_their_own_fault(
    plant: sqlite3.Connection, gt: sqlite3.Connection
) -> None:
    """A notification's lot shows the labelled fault and no other, so the label is unambiguous."""
    cache: dict[str, list[Finding]] = {}
    for nid, fid, entity_table, entity_id in _labelled(gt):
        (lot,) = plant.execute(
            "SELECT lot_id FROM notification WHERE notification_id = ?", (nid,)
        ).fetchone()
        entities = {(f.entity_table, f.entity_id) for f in anomalies(plant, lot, cache)}
        assert entities == {(entity_table, entity_id)}, (nid, fid, entities)
