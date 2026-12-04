"""Defect notifications written from the plant data, with their ground-truth labels and chains.

Labelled notifications are written only on lots exposed to exactly one fault and only about a
symptom the data shows: a QC notification quotes an out-of-spec test result and its limit; a
production or customer notification on a lot whose (upstream) test is out of spec describes that
symptom in words. Liner-lot faults have no test, so their notifications come from converting and
from customers.

Unexplained notifications sit on lots with no fault anywhere on their chain and all tests in spec;
they describe things the plant model does not record (handling, packaging, appearance), so a
correct diagnosis is "no cause findable in the data".

Each labelled notification gets a chain in the ground truth: the notification, the genealogy edges
up to the lot where the evidence sits, the evidence records, and the out-of-spec test if any.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import random
from typing import TYPE_CHECKING

from shopfloor import catalog as cat
from shopfloor.generate import SNAPSHOT, Lot, Maintenance, Plant, Step, TestResult

if TYPE_CHECKING:
    from shopfloor.faults import InjectedFaults

TARGET_PER_FAULT = 43
UNEXPLAINED = 50

# fault -> symptom property on tested lots
SYMPTOM = {
    "F01": ("thermal_impedance",),
    "F07": ("thermal_impedance",),
    "F03": ("thermal_impedance", "flow_rate"),
    "F02": ("hardness",),
    "F04": ("hardness", "cure_time"),
    "F05": ("thickness",),
    "F06": (),
}
DEFECT = {
    ("F01", "thermal_impedance"): "D01",
    ("F07", "thermal_impedance"): "D01",
    ("F03", "thermal_impedance"): "D02",
    ("F03", "flow_rate"): "D02",
    ("F02", "hardness"): "D03",
    ("F04", "hardness"): "D03",
    ("F04", "cure_time"): "D03",
    ("F05", "thickness"): "D05",
    ("F06", None): "D08",
}
CUSTOMER_DEFECT = {"F02": "D07", "F04": "D07"}  # customers see oil bleed from soft pads


@dataclass
class Draft:
    lot: Lot
    source: str
    text: str
    reported_at: datetime
    fault_id: str | None
    defect_code: str | None
    symptom_test: TestResult | None = None
    notification_id: str = ""
    chain: list[tuple[str, str, str]] = field(default_factory=list)


def _fmt(value: float, decimals: int) -> str:
    return f"{value:.{decimals}f}"


def _limit(prop: cat.TestProperty, value: float) -> str:
    """The limit a value breaks, as a QC technician would quote it."""
    if prop.name == "thickness" and prop.lo is not None and prop.hi is not None:
        nom = (prop.lo + prop.hi) / 2
        return f"{_fmt(nom, prop.decimals)} ±{_fmt(prop.hi - nom, prop.decimals)} mm"
    if prop.hi is not None and value > prop.hi:
        return f"a {_fmt(prop.hi, prop.decimals)} max"
    assert prop.lo is not None and value < prop.lo
    return f"a {_fmt(prop.lo, prop.decimals)} min"


def _oos(t: TestResult) -> bool:
    p = t.prop
    return (p.lo is not None and t.value < p.lo) or (p.hi is not None and t.value > p.hi)


def _qc_text(fid: str, lot: Lot, t: TestResult) -> str:
    v = f"{_fmt(t.value, t.prop.decimals)} {t.prop.unit}"
    lim = _limit(t.prop, t.value)
    name = t.prop.name
    if name == "thermal_impedance":
        tail = {
            ("F01", "sheet"): "at 50 psi; voids on cut edge",
            ("F07", "sheet"): "at 50 psi; voids on cut edge",
            ("F03", "sheet"): "at 50 psi; specks/lumps in cross-section",
            ("F01", "kit"): "after cure; bubbles in cured bead",
            ("F07", "kit"): "after cure; bubbles in cured bead",
            ("F03", "kit"): "after cure; bead looks grainy",
        }[(fid, lot.kind)]
        head, _, rest = tail.partition(";")
        return f"Lot {lot.lot_id}: impedance {v} {head} against {lim};{rest}"
    if name == "flow_rate":
        return f"Lot {lot.lot_id}: flow rate {v} against {lim}; lumps at nozzle"
    if name == "hardness":
        return f"Lot {lot.lot_id}: hardness {v} against {lim}; surface tacky"
    if name == "cure_time":
        return f"Lot {lot.lot_id}: cure time {v} against {lim}; bead still tacky next morning"
    if name == "thickness":
        return f"Lot {lot.lot_id}: thickness {v} against {lim}; thick across the web"
    raise ValueError(name)


def _production_text(fid: str, lot: Lot, rng: random.Random) -> str:
    lid = lot.lot_id
    if lot.kind == "sheet":
        return {
            "F01": f"Sheet lot {lid}: pinholes and blisters after cure, "
            f"{rng.randint(2, 9)} m² set aside",
            "F07": f"Sheet lot {lid}: pinholes and blisters after cure, "
            f"{rng.randint(2, 9)} m² set aside",
            "F03": f"Sheet lot {lid}: gritty surface, small lumps visible after forming",
            "F02": f"Sheet lot {lid}: tacky after cure, sticks to interleaf",
            "F04": f"Sheet lot {lid}: tacky after cure, sticks to interleaf",
            "F05": f"Sheet lot {lid}: sheets feel thick at edge check, gauge alarm",
        }[fid]
    if lot.kind == "kit":
        return {
            "F01": f"Lot {lid}: air pockets visible in cartridges after fill",
            "F07": f"Lot {lid}: air pockets visible in cartridges after fill",
            "F03": f"Lot {lid}: fill pressure spikes, lumps at static mixer",
            "F04": f"Lot {lid}: retain sample not cured after 24 h",
        }[fid]
    return {
        "F06": f"LM-01, lot {lid}: liner lifting at corners after lamination, "
        f"{rng.randint(20, 150)} pcs scrapped",
        "F05": f"Lot {lid}: die-cut parts over thickness at first-off check",
    }[fid]


def _customer_text(fid: str, lot: Lot, rng: random.Random) -> str:
    lid = lot.lot_id
    if lot.kind == "kit":
        return {
            "F01": f"Customer: lot {lid} dispensed bead shows bubbles, "
            f"{rng.randint(5, 40)} units reworked",
            "F07": f"Customer: lot {lid} dispensed bead shows bubbles, "
            f"{rng.randint(5, 40)} units reworked",
            "F03": f"Customer: lot {lid} clogging dispense needle, flow drops mid-shift",
            "F04": f"Customer: gap filler from lot {lid} not cured after 24 h at room temp",
        }[fid]
    m = rng.choice([20, 25, 50])
    return {
        "F01": f"Customer return, lot {lid}: voids in pads, poor contact on "
        f"{rng.randint(3, m // 2)} of {m} parts checked",
        "F07": f"Customer return, lot {lid}: voids in pads, poor contact on "
        f"{rng.randint(3, m // 2)} of {m} parts checked",
        "F03": f"Customer complaint, lot {lid}: white specks/lumps in pads, rejected at incoming",
        "F02": f"Customer: oily film on heatsink after assembly, lot {lid}; pads feel soft",
        "F04": f"Customer: oily film on heatsink after assembly, lot {lid}; pads feel soft",
        "F05": f"Customer: parts from lot {lid} measure thick, assembly gap won't close",
        "F06": f"Customer: lot {lid} liner falls off in tray, {rng.randint(30, 400)} pcs returned",
    }[fid]


UNEXPLAINED_TEXT = {
    ("customer", "pad"): [
        "Customer reports pads cracking when bent around heatsink edge, lot {lot}",
        "Customer: lot {lot} pads look darker than previous shipment, asks if anything changed",
        "Customer: odour noticed when opening bags from lot {lot}",
        "Customer: lot {lot} tray count short by a few parts per tray",
    ],
    ("customer", "kit"): [
        "Customer: lot {lot} cartridges arrived with dented nozzles",
        "Customer: lot {lot} label print smudged, asks for re-label",
        "Customer: lot {lot} outer carton crushed in transit, some caps loose",
    ],
    ("production", "sheet"): [
        "Sheet lot {lot}: scratches on two sheets, handling suspected",
        "Sheet lot {lot}: edge trim uneven on one side",
    ],
    ("production", "pad"): [
        "Lot {lot}: a few parts with burrs after die-cut",
        "Lot {lot}: parts mis-registered on liner on one reel",
    ],
    ("qc", "sheet"): [
        "Lot {lot}: faint streaks on surface at visual check, operator flag",
        "Lot {lot}: retained sample looks glossier than reference panel",
    ],
    ("qc", "kit"): [
        "Lot {lot}: slight colour difference between parts A and B noticed at filling",
    ],
}


def _tests_by_lot(plant: Plant) -> dict[str, list[TestResult]]:
    out: dict[str, list[TestResult]] = {}
    for t in plant.tests:
        out.setdefault(t.lot_id, []).append(t)
    return out


def _symptom_test(
    plant: Plant, tests: dict[str, list[TestResult]], lot: Lot, fid: str
) -> TestResult | None:
    """The out-of-spec symptom test on the lot or its nearest tested ancestor."""
    for lid in [lot.lot_id, *plant.ancestors(lot.lot_id)]:
        for t in tests.get(lid, []):
            if t.prop.name in SYMPTOM[fid] and _oos(t):
                return t
    return None


def compose(plant: Plant, plan: InjectedFaults) -> list[Draft]:
    rng = plant.rng("notifications")
    tests = _tests_by_lot(plant)
    drafts: list[Draft] = []
    used: set[str] = set()
    hours = timedelta(hours=1)

    for fid in plan.faults:
        pools: dict[str, list[Draft]] = {"qc": [], "production": [], "customer": []}
        for lot in plant.lots.values():
            if lot.kind == "raw" or plan.faults_of(lot.lot_id) != [fid]:
                continue
            t = _symptom_test(plant, tests, lot, fid)
            if fid != "F06" and t is None:
                continue
            code = DEFECT[(fid, t.prop.name if t else None)]
            if lot.kind in ("sheet", "kit") and t is not None and t.lot_id == lot.lot_id:
                pools["qc"].append(
                    Draft(lot, "qc", _qc_text(fid, lot, t), t.tested_at + 2 * hours, fid, code, t)
                )
            if lot.kind in ("sheet", "kit") or (lot.kind == "pad" and fid in ("F05", "F06")):
                pools["production"].append(
                    Draft(lot, "production", "", lot.created_at + hours, fid, code, t)
                )
            if lot.kind in ("pad", "kit"):
                pools["customer"].append(
                    Draft(
                        lot, "customer", "", lot.created_at, fid, CUSTOMER_DEFECT.get(fid, code), t
                    )
                )
        for pool in pools.values():
            rng.shuffle(pool)
        picked = 0
        while picked < TARGET_PER_FAULT and any(pools.values()):
            for source in ("qc", "production", "customer"):
                if picked >= TARGET_PER_FAULT or not pools[source]:
                    continue
                d = pools[source].pop()
                if d.lot.lot_id in used:
                    continue
                if source == "production":
                    d.text = _production_text(fid, d.lot, rng)
                    d.reported_at = d.lot.created_at + timedelta(minutes=rng.randint(20, 180))
                elif source == "customer":
                    d.text = _customer_text(fid, d.lot, rng)
                    d.reported_at = d.lot.created_at + timedelta(
                        days=rng.randint(14, 45), hours=rng.randint(0, 8)
                    )
                    if d.reported_at > SNAPSHOT:
                        continue
                used.add(d.lot.lot_id)
                drafts.append(d)
                picked += 1

    clean = [
        lot
        for lot in plant.lots.values()
        if lot.kind in ("sheet", "pad", "kit")
        and not plan.faults_of(lot.lot_id)
        and lot.lot_id not in used
    ]
    rng.shuffle(clean)
    plan_mix = [("customer", 25), ("production", 15), ("qc", 10)]
    for source, n in plan_mix:
        taken = 0
        for lot in clean:
            if taken == n:
                break
            options = UNEXPLAINED_TEXT.get((source, lot.kind))
            if not options or lot.lot_id in used:
                continue
            if source == "customer":
                reported = lot.created_at + timedelta(days=rng.randint(14, 45))
                if reported > SNAPSHOT:
                    continue
            elif source == "qc":
                reported = lot.meta["test_after"] + timedelta(hours=rng.randint(3, 30))
            else:
                reported = lot.created_at + timedelta(minutes=rng.randint(20, 180))
            text = rng.choice(options).format(lot=lot.lot_id)
            drafts.append(Draft(lot, source, text, reported, None, None))
            used.add(lot.lot_id)
            taken += 1

    drafts.sort(key=lambda d: (d.reported_at, d.lot.lot_id))
    for i, d in enumerate(drafts, start=1):
        d.notification_id = f"QN-{i:05d}"
        d.chain = _chain(plant, plan, d) if d.fault_id else []
    return drafts


def _path_up(plant: Plant, start: str, target: str) -> list[tuple[str, str]]:
    """Genealogy edges (parent, child) from ``start`` up to ``target`` (shortest path)."""
    prev: dict[str, str] = {}
    queue = [start]
    seen = {start}
    while queue:
        cur = queue.pop(0)
        if cur == target:
            break
        for p in plant.parents.get(cur, []):
            if p not in seen:
                seen.add(p)
                prev[p] = cur
                queue.append(p)
    assert target in seen, (start, target)
    edges = []
    node = target
    while node != start:
        child = prev[node]
        edges.append((node, child))
        node = child
    return list(reversed(edges))


def _chain(plant: Plant, plan: InjectedFaults, d: Draft) -> list[tuple[str, str, str]]:
    fault = plan.faults[d.fault_id or ""]
    lot_id = d.lot.lot_id
    chain = [("notification", d.notification_id, f"{d.source} notification on lot {lot_id}")]
    if d.symptom_test is not None:
        t = d.symptom_test
        chain.append(
            ("test_result", t.result_id, f"{t.prop.name} {t.value} {t.prop.unit} out of spec")
        )
    lineage = [lot_id, *plant.ancestors(lot_id)]
    if fault.entity_table == "material_lot":
        target = fault.entity_id
        evidence: list[tuple[str, str, str]] = [
            (table, key, note)
            for table, key, note in fault.evidence
            if table == "certificate_value"
        ]
    else:
        step = _evidence_step(plant, plan, fault.fault_id, lineage)
        target = step.lot_id
        evidence = [("process_step", step.step_id, f"{step.step} on {step.equipment_id}")]
        if fault.fault_id == "F03":
            log = _last_measurement(plant, step)
            evidence.append(("maintenance_log", log.log_id, f"clearance {log.value} mm > 3.0"))
        else:
            param = {"F02": "zone_temp", "F05": "roll_gap", "F07": "vacuum"}[fault.fault_id]
            p = next(p for p in plant.params_by_step[step.step_id] if p.parameter == param)
            evidence.append(
                (
                    "process_parameter",
                    f"{step.step_id}|{param}",
                    f"{param} actual {p.actual} vs setpoint {p.setpoint} ±{p.tolerance}",
                )
            )
    for parent, child in _path_up(plant, lot_id, target):
        chain.append(("genealogy", f"{parent}|{child}", f"{child} made from {parent}"))
    chain.extend(evidence)
    return chain


def _evidence_step(plant: Plant, plan: InjectedFaults, fid: str, lineage: list[str]) -> Step:
    eq = plan.faults[fid].entity_id
    for lid in lineage:
        for s in plant.steps_by_lot.get(lid, []):
            if s.equipment_id != eq:
                continue
            if fid == "F03":
                log = _last_measurement(plant, s)
                if log.value is not None and log.value > 3.0:
                    return s
                continue
            param = {"F02": "zone_temp", "F05": "roll_gap", "F07": "vacuum"}[fid]
            for p in plant.params_by_step[s.step_id]:
                if p.parameter == param and abs(p.actual - p.setpoint) > p.tolerance:
                    return s
    raise AssertionError(f"{fid}: no evidence step on {lineage[0]}")


def _last_measurement(plant: Plant, step: Step) -> Maintenance:
    logs = [
        m
        for m in plant.maintenance
        if m.equipment_id == step.equipment_id and m.value is not None and m.logged_at <= step.start
    ]
    assert logs, step.step_id
    return max(logs, key=lambda m: (m.logged_at, m.log_id))
