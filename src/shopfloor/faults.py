"""Injected faults with known root causes: the ground truth for later evaluation.

Seven mechanisms, each tied to one entity in the plant database and carried through the data the
way a real fault would be: in a certificate value, a process actual, or a maintenance measurement,
and then in the test results of every lot downstream of it.

| id  | mechanism               | entity            | evidence in the plant database             |
|-----|-------------------------|-------------------|--------------------------------------------|
| F01 | filler_moisture         | alumina raw lot   | certificate moisture above incoming spec   |
| F02 | oven_temperature_drift  | OV-02             | cure zone_temp actual below setpoint - tol |
| F03 | mixer_blade_wear        | MX-02             | blade clearance over limit at inspection   |
| F04 | catalyst_low_activity   | catalyst raw lot  | certificate pt_content below incoming spec |
| F05 | calender_gap_drift      | CA-01             | roll_gap actual above setpoint + tol       |
| F06 | liner_low_release_force | liner raw lot     | certificate release_force below spec       |
| F07 | degasser_vacuum_loss    | DG-01             | degas vacuum actual above setpoint + tol   |

A lot is *exposed* to a fault exactly when the rule in the last column holds for a record on its
upstream chain; that is the same rule the chain test applies to the plant database on its own.
Baseline noise is clipped inside every spec and tolerance, so nothing else produces such a record.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import sqlite3

from shopfloor import catalog as cat
from shopfloor.generate import FaultPlan, Lot, Maintenance, Plant, Step, ts


@dataclass
class Fault:
    fault_id: str
    mechanism: str
    entity_table: str
    entity_id: str
    defect_codes: str
    description: str
    window_start: datetime | None = None
    window_end: datetime | None = None
    evidence: list[tuple[str, str, str]] = field(default_factory=list)
    exposed: dict[str, None] = field(default_factory=dict)


# Raw-lot faults: the first lot of the material received on or after the date gets the bad value.
RAW_FAULTS = {
    "RM-ALU": ("F01", datetime(2026, 1, 5), "moisture", 0.46),
    "RM-CAT": ("F04", datetime(2026, 5, 11), "pt_content", 3100.0),
    "RM-LINER": ("F06", datetime(2026, 8, 3), "release_force", 0.06),
}

OVEN_WINDOW = (datetime(2026, 2, 16), datetime(2026, 3, 27, 12, 0))
CALENDER_WINDOW = (datetime(2026, 6, 15), datetime(2026, 7, 24, 12, 0))
DEGAS_WINDOW = (datetime(2026, 10, 5), datetime(2026, 10, 23, 12, 0))
BLADE_REPLACED = datetime(2026, 5, 1, 14, 0)
MX02_CLEARANCE = {  # (year, month) of the monthly inspection -> blade-to-wall clearance, mm
    (2025, 11): 1.20,
    (2025, 12): 1.45,
    (2026, 1): 1.75,
    (2026, 2): 2.05,
    (2026, 3): 2.45,
    (2026, 4): 3.30,
}
CLEARANCE_LIMIT = 3.0


def _frac(t: datetime, window: tuple[datetime, datetime]) -> float:
    return (t - window[0]) / (window[1] - window[0])


def _in(t: datetime, window: tuple[datetime, datetime]) -> bool:
    return window[0] <= t < window[1]


class InjectedFaults(FaultPlan):
    def __init__(self) -> None:
        self.faults: dict[str, Fault] = {
            "F01": Fault(
                "F01",
                "filler_moisture",
                "material_lot",
                "",
                "D01,D06",
                "Alumina filler lot delivered with high moisture; water flashes off during cure "
                "and leaves voids, raising thermal impedance in every compound made from it.",
            ),
            "F02": Fault(
                "F02",
                "oven_temperature_drift",
                "equipment",
                "OV-02",
                "D03,D07",
                "A failing heater element in tunnel oven OV-02 lets the cure zone run "
                "progressively below setpoint; sheets cured there are under-cured (soft, tacky, "
                "oil bleed) until the element is replaced.",
                *OVEN_WINDOW,
            ),
            "F03": Fault(
                "F03",
                "mixer_blade_wear",
                "equipment",
                "MX-02",
                "D02,D06",
                "Blade wear on planetary mixer MX-02 opens the blade-to-wall clearance beyond its "
                "limit; filler is no longer broken up and agglomerates raise thermal impedance "
                "and cut gap-filler flow until the blade set is replaced.",
            ),
            "F04": Fault(
                "F04",
                "catalyst_low_activity",
                "material_lot",
                "",
                "D03,D07",
                "Platinum catalyst lot with low platinum content; pads made with it under-cure "
                "(low hardness) and gap fillers cure far too slowly.",
            ),
            "F05": Fault(
                "F05",
                "calender_gap_drift",
                "equipment",
                "CA-01",
                "D05",
                "Bearing play on calender CA-01 lets the roll gap open progressively above "
                "setpoint; calendered sheets come out thick.",
                *CALENDER_WINDOW,
            ),
            "F06": Fault(
                "F06",
                "liner_low_release_force",
                "material_lot",
                "",
                "D08",
                "Release-liner lot with release force far below the incoming spec; the liner "
                "does not hold on converted pads and lifts or falls off.",
            ),
            "F07": Fault(
                "F07",
                "degasser_vacuum_loss",
                "equipment",
                "DG-01",
                "D01,D06",
                "A leaking shaft seal on the vacuum degasser DG-01 leaves compound at poor "
                "vacuum; entrapped air becomes voids and raises thermal impedance.",
                *DEGAS_WINDOW,
            ),
        }

    # ---------------------------------------------------------------- injection
    def on_raw_receipt(self, plant: Plant, lot: Lot, certs: dict[str, float]) -> None:
        spec = RAW_FAULTS.get(lot.material_id)
        if spec is None:
            return
        fid, after, prop, value = spec
        fault = self.faults[fid]
        if not fault.entity_id and lot.created_at >= after:
            certs[prop] = value
            fault.entity_id = lot.lot_id

    def param_actual(
        self, plant: Plant, step: Step, parameter: str, setpoint: float, actual: float
    ) -> float:
        eq, t = step.equipment_id, step.start
        if eq == "OV-02" and parameter == "zone_temp" and _in(t, OVEN_WINDOW):
            return actual - (2.0 + 14.0 * _frac(t, OVEN_WINDOW))
        if eq == "CA-01" and parameter == "roll_gap" and _in(t, CALENDER_WINDOW):
            return actual + 0.01 + 0.19 * _frac(t, CALENDER_WINDOW)
        if eq == "DG-01" and parameter == "vacuum" and _in(t, DEGAS_WINDOW):
            return actual + 30.0 + 80.0 * _frac(t, DEGAS_WINDOW)
        return actual

    def mixer_clearance(self, equipment_id: str, when: datetime, baseline: float) -> float:
        if equipment_id != "MX-02":
            return baseline
        if when < BLADE_REPLACED:
            return MX02_CLEARANCE[(when.year, when.month)]
        months = (when.year - BLADE_REPLACED.year) * 12 + when.month - BLADE_REPLACED.month
        return 1.0 + 0.03 * months

    def extra_maintenance(self) -> list[Maintenance]:
        return [
            Maintenance(
                "OV-02",
                datetime(2026, 3, 9, 10, 0),
                "inspection",
                "Operators report OV-02 slow to reach temperature after weekend start-up; "
                "door seals checked, no fault found.",
            ),
            Maintenance(
                "OV-02",
                OVEN_WINDOW[1],
                "corrective",
                "Zone 3 heater element found degraded and replaced; zone temperature back on "
                "setpoint.",
            ),
            Maintenance(
                "MX-02",
                BLADE_REPLACED,
                "corrective",
                "Blade set replaced after wear found at inspection; clearance re-measured.",
                "blade_wall_clearance",
                1.0,
                "mm",
                CLEARANCE_LIMIT,
            ),
            Maintenance(
                "CA-01",
                CALENDER_WINDOW[1],
                "corrective",
                "Bearing play found on drive-side roll; bearing replaced and roll gap re-zeroed.",
            ),
            Maintenance(
                "DG-01",
                DEGAS_WINDOW[1],
                "corrective",
                "Vacuum pump shaft seal leaking; seal replaced, base vacuum restored.",
            ),
        ]

    # ----------------------------------------------------------------- exposure
    def _expose(self, plant: Plant, fault: Fault, lot_id: str) -> None:
        for lid in [lot_id, *plant.descendants(lot_id)]:
            fault.exposed.setdefault(lid, None)

    def after_schedule(self, plant: Plant) -> None:
        for material, (fid, _, prop, value) in RAW_FAULTS.items():
            fault = self.faults[fid]
            assert fault.entity_id, f"{fid}: no {material} lot received after the trigger date"
            uses = plant.raw_use[fault.entity_id]
            fault.window_start, fault.window_end = min(uses), max(uses)
            for child in plant.children[fault.entity_id]:
                self._expose(plant, fault, child)
            rm = cat.RAW_BY_ID[material]
            cert = next(c for c in rm.certs if c.name == prop)
            limit = f"min {cert.lo}" if prop != "moisture" else f"max {cert.hi}"
            lot = plant.lots[fault.entity_id]
            fault.evidence.append(
                (
                    "certificate_value",
                    f"{fault.entity_id}|{prop}",
                    f"certificate {prop} {value} {cert.unit} against incoming spec {limit}",
                )
            )
            fault.evidence.append(
                (
                    "material_lot",
                    fault.entity_id,
                    f"{rm.name} lot from {lot.supplier_id}, received {ts(lot.created_at)}",
                )
            )

        param_faults = {"F02": "zone_temp", "F05": "roll_gap", "F07": "vacuum"}
        for fid, parameter in param_faults.items():
            fault = self.faults[fid]
            first_last: list[str] = []
            for step in plant.steps:
                if step.equipment_id != fault.entity_id:
                    continue
                for p in plant.params_by_step[step.step_id]:
                    if p.parameter == parameter and abs(p.actual - p.setpoint) > p.tolerance:
                        self._expose(plant, fault, step.lot_id)
                        first_last.append(f"{step.step_id}|{parameter}")
            assert first_last, fid
            fault.evidence.append(
                ("process_parameter", first_last[0], f"first {parameter} outside tolerance")
            )
            fault.evidence.append(
                ("process_parameter", first_last[-1], f"last {parameter} outside tolerance")
            )
            fault.evidence.extend(self._maintenance_evidence(plant, fault.entity_id, "corrective"))
            if fid == "F02":
                fault.evidence.extend(self._maintenance_evidence(plant, "OV-02", "inspection"))

        fault = self.faults["F03"]
        logs = sorted(
            (m for m in plant.maintenance if m.equipment_id == "MX-02" and m.value is not None),
            key=lambda m: m.logged_at,
        )
        over = [m for m in logs if m.value is not None and m.value > CLEARANCE_LIMIT]
        assert over
        fault.window_start, fault.window_end = over[0].logged_at, BLADE_REPLACED
        for step in plant.steps:
            if step.equipment_id != "MX-02" or step.step != "mix":
                continue
            prior = [m for m in logs if m.logged_at <= step.start]
            if prior and prior[-1].value is not None and prior[-1].value > CLEARANCE_LIMIT:
                self._expose(plant, fault, step.lot_id)
        for m in logs:
            if m.logged_at.year == 2026 and m.logged_at <= BLADE_REPLACED:
                fault.evidence.append(
                    ("maintenance_log", m.log_id, f"blade_wall_clearance {m.value} mm (limit 3.0)")
                )
        for fault in self.faults.values():
            assert fault.exposed, fault.fault_id

    @staticmethod
    def _maintenance_evidence(
        plant: Plant, equipment_id: str, kind: str
    ) -> list[tuple[str, str, str]]:
        return [
            ("maintenance_log", m.log_id, f"{kind}: {m.note}")
            for m in plant.maintenance
            if m.equipment_id == equipment_id
            and m.kind == kind
            and m.value is None
            and "Quarterly" not in m.note
        ]

    def faults_of(self, lot_id: str) -> list[str]:
        return [f.fault_id for f in self.faults.values() if lot_id in f.exposed]

    # ------------------------------------------------------------------ effects
    def test_effect(self, plant: Plant, lot: Lot, prop: cat.TestProperty, value: float) -> float:
        rng = plant.rng("effects")
        for fid in self.faults_of(lot.lot_id):
            r = rng.random()
            name = prop.name
            if fid in ("F01", "F07") and name == "thermal_impedance":
                value += 0.12 + 0.06 * r
            elif fid == "F03" and name == "thermal_impedance":
                value += 0.09 + 0.06 * r
            elif fid == "F03" and name == "flow_rate":
                value *= 0.50 + 0.08 * r
            elif fid == "F02" and name == "hardness" and lot.kind == "sheet":
                value -= 12.0 + 1.5 * max(0.0, self._deviation(plant, lot, "cure", "zone_temp") - 5)
            elif fid == "F04" and name == "hardness":
                value -= 14.0 + 6.0 * r
            elif fid == "F04" and name == "cure_time":
                value += 35.0 + 15.0 * r
            elif fid == "F05" and name == "thickness" and lot.kind == "sheet":
                value += self._deviation(plant, lot, "calender", "roll_gap")
        return value

    @staticmethod
    def _deviation(plant: Plant, lot: Lot, step: str, parameter: str) -> float:
        s = next(s for s in plant.steps_by_lot[lot.lot_id] if s.step == step)
        p = next(p for p in plant.params_by_step[s.step_id] if p.parameter == parameter)
        return abs(p.actual - p.setpoint)

    # ------------------------------------------------------------ notifications
    def after_tests(self, plant: Plant) -> None:
        from shopfloor.notifications import compose  # noqa: PLC0415 - imports this module

        self.drafts = compose(plant, self)
        for d in self.drafts:
            d.lot.status = "quarantine"
            plant.notifications.append(
                {
                    "notification_id": d.notification_id,
                    "source": d.source,
                    "lot_id": d.lot.lot_id,
                    "reported_at": d.reported_at,
                    "text": d.text,
                }
            )

    # ------------------------------------------------------------- ground truth
    def write_ground_truth(self, plant: Plant, conn: sqlite3.Connection) -> None:
        conn.executemany(
            "INSERT INTO fault VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    f.fault_id,
                    f.mechanism,
                    f.entity_table,
                    f.entity_id,
                    ts(f.window_start),
                    ts(f.window_end),
                    f.defect_codes,
                    f.description,
                )
                for f in self.faults.values()
                if f.window_start is not None and f.window_end is not None
            ],
        )
        conn.executemany(
            "INSERT INTO fault_evidence VALUES (?, ?, ?, ?, ?)",
            [
                (f.fault_id, i, table, key, note)
                for f in self.faults.values()
                for i, (table, key, note) in enumerate(f.evidence, start=1)
            ],
        )
        conn.executemany(
            "INSERT INTO exposed_lot VALUES (?, ?)",
            [(f.fault_id, lot_id) for f in self.faults.values() for lot_id in f.exposed],
        )
        drafts = getattr(self, "drafts", [])
        conn.executemany(
            "INSERT INTO notification_label VALUES (?, ?, ?, ?)",
            [
                (
                    d.notification_id,
                    "fault" if d.fault_id else "no_findable_cause",
                    d.fault_id,
                    d.defect_code if d.fault_id else None,
                )
                for d in drafts
            ],
        )
        conn.executemany(
            "INSERT INTO notification_chain VALUES (?, ?, ?, ?, ?)",
            [
                (d.notification_id, hop, table, key, note)
                for d in drafts
                for hop, (table, key, note) in enumerate(d.chain, start=1)
            ],
        )
