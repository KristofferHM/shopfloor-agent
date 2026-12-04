"""Seeded generator for the synthetic Frostline Thermal plant.

``python -m shopfloor.generate --seed 7 --out data`` writes two SQLite files into ``--out``:

- ``plant.db``: twelve months of production for two sites (GOT compounds, forms, cures and tests;
  SHA converts and laminates gap pads), raw-material lots with supplier certificates, process steps
  with setpoints and actuals, test results, maintenance log, genealogy and an inventory snapshot;
- ``plant_ground_truth.db``: what the generator injected and why (see :mod:`shopfloor.faults`).

**The ground-truth boundary is an interface boundary, not a security boundary.** The plant
database contains no table, view, trigger or column that references the ground-truth file, so code
holding only the plant path cannot reach a label through SQL. Nothing stops a process with
file-system access from opening the ground-truth file; no permission is set and none is claimed.

Determinism: every random draw comes from :class:`random.Random` instances seeded from strings
(``"<seed>:<stream>"``), one per concern, and only ``random()``/``randint``/``choice`` are used.
Normal-looking noise is an Irwin-Hall sum of twelve uniforms, so the values involve nothing but
IEEE additions and multiplications and are identical on every platform. Nothing reads the clock.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import math
from pathlib import Path
import random
import sqlite3
from typing import Any

from shopfloor import catalog as cat
from shopfloor.db import (
    GROUND_TRUTH_FILENAME,
    PLANT_FILENAME,
    create_ground_truth_db,
    create_plant_db,
)
from shopfloor.dump import dataset_digest

GENERATOR_VERSION = "1"
PERIOD_START = datetime(2025, 11, 3)  # a Monday
WEEKS = 52
PERIOD_END = PERIOD_START + timedelta(weeks=WEEKS)
SNAPSHOT = datetime(2026, 11, 30, 23, 0)
SHIPPED_AFTER_DAYS = 42


def ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def normal(rng: random.Random, mu: float, sd: float) -> float:
    """Approximately normal draw (Irwin-Hall, n=12) using only exact IEEE arithmetic."""
    s = 0.0
    for _ in range(12):
        s += rng.random()
    return mu + sd * (s - 6.0)


def clipped(
    rng: random.Random,
    mu: float,
    sd: float,
    lo: float | None,
    hi: float | None,
    decimals: int,
    *,
    sigmas: float = 3.0,
) -> float:
    """Normal draw kept inside mu +/- sigmas*sd and inside [lo, hi], rounded."""
    lower = mu - sigmas * sd if lo is None else max(lo, mu - sigmas * sd)
    upper = mu + sigmas * sd if hi is None else min(hi, mu + sigmas * sd)
    return round(min(max(normal(rng, mu, sd), lower), upper), decimals)


def floor_to(x: float, decimals: int) -> float:
    f = 10**decimals
    return math.floor(x * f) / f


def shift_of(dt: datetime) -> str:
    if 6 <= dt.hour < 14:
        return "A"
    if 14 <= dt.hour < 22:
        return "B"
    return "C"


def yyww(dt: datetime) -> str:
    iso = dt.isocalendar()
    return f"{iso.year % 100:02d}{iso.week:02d}"


@dataclass
class Lot:
    lot_id: str
    material_id: str
    site: str
    quantity: float
    unit: str
    created_at: datetime
    kind: str  # raw | compound | sheet | pad | part | kit
    family: str | None = None
    product: str | None = None  # finished product id, for produced lots
    supplier_id: str | None = None
    order_id: str | None = None
    status: str = "released"
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Step:
    step_id: str
    lot_id: str
    step: str
    equipment_id: str
    start: datetime
    end: datetime


@dataclass
class Param:
    step_id: str
    parameter: str
    setpoint: float
    actual: float
    tolerance: float
    unit: str


@dataclass
class Maintenance:
    equipment_id: str
    logged_at: datetime
    kind: str
    note: str
    measurement: str | None = None
    value: float | None = None
    unit: str | None = None
    limit_max: float | None = None
    log_id: str = ""


@dataclass
class TestResult:
    lot_id: str
    prop: cat.TestProperty
    value: float
    tested_at: datetime
    result_id: str = ""


class FaultPlan:
    """Hooks through which faults are injected. This base plan injects nothing."""

    def on_raw_receipt(self, plant: Plant, lot: Lot, certs: dict[str, float]) -> None:
        return None

    def param_actual(
        self, plant: Plant, step: Step, parameter: str, setpoint: float, actual: float
    ) -> float:
        return actual

    def mixer_clearance(self, equipment_id: str, when: datetime, baseline: float) -> float:
        return baseline

    def extra_maintenance(self) -> list[Maintenance]:
        return []

    def after_schedule(self, plant: Plant) -> None:
        return None

    def test_effect(self, plant: Plant, lot: Lot, prop: cat.TestProperty, value: float) -> float:
        return value


class Plant:
    """In-memory plant built by :meth:`build`, written to SQLite by :func:`write_plant`."""

    def __init__(self, seed: int, plan: FaultPlan | None = None) -> None:
        self.seed = seed
        self.plan = plan or FaultPlan()
        self.lots: dict[str, Lot] = {}
        self.certs: list[tuple[str, str, float, str]] = []
        self.steps: list[Step] = []
        self.steps_by_lot: dict[str, list[Step]] = {}
        self.params: list[Param] = []
        self.params_by_step: dict[str, list[Param]] = {}
        self.genealogy: list[tuple[str, str, float]] = []
        self.parents: dict[str, list[str]] = {}
        self.children: dict[str, list[str]] = {}
        self.tests: list[TestResult] = []
        self.maintenance: list[Maintenance] = []
        self.orders: list[dict[str, Any]] = []
        self.notifications: list[dict[str, Any]] = []
        self.inventory: list[tuple[str, str, str, float, str]] = []
        self.raw_use: dict[str, list[datetime]] = {}
        self._free: dict[str, datetime] = {}
        self._lot_seq: dict[tuple[str, str], int] = {}
        self._raw_open: dict[str, list[Any]] = {}
        self._step_n = 0
        self._order_n = 0

    # ----------------------------------------------------------------- helpers
    def rng(self, stream: str) -> random.Random:
        if not hasattr(self, "_rngs"):
            self._rngs: dict[str, random.Random] = {}
        if stream not in self._rngs:
            self._rngs[stream] = random.Random(f"{self.seed}:{stream}")
        return self._rngs[stream]

    def new_lot_id(self, prefix: str, dt: datetime) -> str:
        key = (prefix, yyww(dt))
        n = self._lot_seq.get(key, 0) + 1
        self._lot_seq[key] = n
        return f"{prefix}-{key[1]}-{n:03d}"

    def add_lot(self, lot: Lot) -> Lot:
        assert lot.lot_id not in self.lots, lot.lot_id
        self.lots[lot.lot_id] = lot
        return lot

    def link(self, parent: str, child: str, qty: float) -> None:
        self.genealogy.append((parent, child, qty))
        self.parents.setdefault(child, []).append(parent)
        self.children.setdefault(parent, []).append(child)

    def book(
        self, equipment_id: str, earliest: datetime, minutes: int
    ) -> tuple[datetime, datetime]:
        start = max(earliest, self._free.get(equipment_id, earliest))
        end = start + timedelta(minutes=minutes)
        self._free[equipment_id] = end + timedelta(minutes=15)
        return start, end

    def add_step(
        self,
        lot_id: str,
        step: str,
        equipment_id: str,
        start: datetime,
        end: datetime,
        gap_mm: float | None = None,
    ) -> Step:
        self._step_n += 1
        s = Step(f"PS-{self._step_n:06d}", lot_id, step, equipment_id, start, end)
        self.steps.append(s)
        self.steps_by_lot.setdefault(lot_id, []).append(s)
        rng = self.rng("process")
        for name, unit, sp, tol, sd, dec in cat.PROCESS_PARAMETERS[step]:
            setpoint = gap_mm if sp is None else sp
            assert setpoint is not None
            band = min(3.0 * sd, 0.6 * tol)
            actual = min(max(normal(rng, setpoint, sd), setpoint - band), setpoint + band)
            actual = round(self.plan.param_actual(self, s, name, setpoint, actual), dec)
            p = Param(s.step_id, name, setpoint, actual, tol, unit)
            self.params.append(p)
            self.params_by_step.setdefault(s.step_id, []).append(p)
        return s

    def ancestors(self, lot_id: str) -> list[str]:
        seen: dict[str, None] = {}
        stack = [lot_id]
        while stack:
            for p in self.parents.get(stack.pop(), []):
                if p not in seen:
                    seen[p] = None
                    stack.append(p)
        return list(seen)

    def descendants(self, lot_id: str) -> list[str]:
        seen: dict[str, None] = {}
        stack = [lot_id]
        while stack:
            for c in self.children.get(stack.pop(), []):
                if c not in seen:
                    seen[c] = None
                    stack.append(c)
        return list(seen)

    # ------------------------------------------------------------ raw material
    def _receive(self, material_id: str, need: datetime) -> list[Any]:
        rm = cat.RAW_BY_ID[material_id]
        rng = self.rng("raw")
        received = (need - timedelta(days=rng.randint(3, 14))).replace(
            hour=rng.choice([8, 10, 13]), minute=0, second=0
        )
        supplier = rng.choice(rm.suppliers)
        lot = self.add_lot(
            Lot(
                self.new_lot_id(rm.prefix, received),
                material_id,
                rm.site,
                rm.lot_size,
                rm.unit,
                received,
                "raw",
                supplier_id=supplier,
            )
        )
        crng = self.rng("certificate")
        certs = {c.name: clipped(crng, c.mean, c.sd, c.lo, c.hi, c.decimals) for c in rm.certs}
        self.plan.on_raw_receipt(self, lot, certs)
        for c in rm.certs:
            self.certs.append((lot.lot_id, c.name, certs[c.name], c.unit))
        entry = [lot.lot_id, rm.lot_size]
        self._raw_open[material_id] = entry
        return entry

    def consume_raw(self, material_id: str, qty: float, at: datetime, child: str) -> None:
        qty = round(qty, 3)
        entry = self._raw_open.get(material_id)
        if entry is None or entry[1] < qty:
            entry = self._receive(material_id, at)
        entry[1] = round(entry[1] - qty, 3)
        self.link(entry[0], child, qty)
        self.raw_use.setdefault(entry[0], []).append(at)

    # -------------------------------------------------------------- production
    def _new_order(self, product: str, route: str, site: str, ready: datetime) -> str:
        self._order_n += 1
        oid = f"PO-{self._order_n:05d}"
        days = 10 if route != "filler_fill" else 3
        end = ready + timedelta(days=days)
        self.orders.append(
            {
                "order_id": oid,
                "material_id": product,
                "site_code": site,
                "route": route,
                "planned_qty": 0.0,
                "unit": "pcs",
                "planned_start": ready,
                "planned_end": end,
                "status": "closed" if end < SNAPSHOT - timedelta(days=30) else "completed",
            }
        )
        return oid

    def _compound(
        self,
        prefix: str,
        material_id: str,
        recipe: dict[str, float],
        batch_kg: float,
        ready: datetime,
        order_id: str,
        family: str,
        product: str,
        kind: str,
    ) -> Lot:
        rng = self.rng("schedule")
        mixer = rng.choice(cat.MIXERS)
        mix_s, mix_e = self.book(mixer, ready, rng.randint(60, 75))
        deg_s, deg_e = self.book("DG-01", mix_e + timedelta(minutes=10), rng.randint(20, 25))
        lot_id = self.new_lot_id(prefix, deg_e)
        for mat, kg in recipe.items():
            self.consume_raw(mat, kg, mix_s, lot_id)  # recipes are per batch
        qty = round(batch_kg - (0.5 + rng.random()), 2)
        lot = self.add_lot(
            Lot(
                lot_id,
                material_id,
                "GOT",
                qty,
                "kg",
                deg_e,
                kind,
                family,
                product,
                order_id=order_id,
            )
        )
        self.add_step(lot_id, "mix", mixer, mix_s, mix_e)
        self.add_step(lot_id, "degas", "DG-01", deg_s, deg_e)
        return lot

    def pad_order(self, product: cat.PadProduct, ready: datetime) -> None:
        rng = self.rng("schedule")
        oid = self._new_order(product.material_id, product.route, "SHA", ready)
        cmp_lot = self._compound(
            "CP",
            product.compound_id,
            product.recipe,
            100.0,
            ready,
            oid,
            "gap_pad",
            product.material_id,
            "compound",
        )
        form_eq, form_step = (
            ("CL-01", "cast") if product.route == "pad_cast" else ("CA-01", "calender")
        )
        f_s, f_e = self.book(
            form_eq,
            cmp_lot.created_at + timedelta(minutes=rng.randint(60, 180)),
            rng.randint(40, 60),
        )
        oven = rng.choice(cat.OVENS)
        c_s, c_e = self.book(oven, f_e + timedelta(minutes=30), rng.randint(60, 90))
        sheet_id = self.new_lot_id("SH", c_e)
        area = floor_to(
            cmp_lot.quantity / (cat.SHEET_KG_PER_M2_MM * product.thickness_mm) * cat.SHEET_YIELD, 2
        )
        sheet = self.add_lot(
            Lot(
                sheet_id,
                product.sheet_id,
                "GOT",
                area,
                "m2",
                c_e,
                "sheet",
                "gap_pad",
                product.material_id,
                order_id=oid,
            )
        )
        self.link(cmp_lot.lot_id, sheet_id, cmp_lot.quantity)
        self.add_step(sheet_id, form_step, form_eq, f_s, f_e, gap_mm=product.thickness_mm)
        self.add_step(sheet_id, "cure", oven, c_s, c_e)
        sheet.meta["test_after"] = c_e

        arrival = (c_e + timedelta(days=rng.randint(4, 7))).replace(hour=8, minute=0, second=0)
        total = 0
        for _ in range(2):
            cons = floor_to(area / 2, 2)
            lam_s, lam_e = self.book(
                "LM-01", arrival + timedelta(hours=rng.randint(0, 24)), rng.randint(30, 60)
            )
            conv = rng.choice(cat.CONVERTERS)
            cv_s, cv_e = self.book(conv, lam_e + timedelta(minutes=20), rng.randint(60, 120))
            gp_id = self.new_lot_id("GP", cv_e)
            pcs = int(cons / product.part_area_m2 * cat.PART_YIELD)
            self.consume_raw("RM-LINER", round(cons * 1.05, 2), lam_s, gp_id)
            self.link(sheet_id, gp_id, cons)
            self.add_lot(
                Lot(
                    gp_id,
                    product.material_id,
                    "SHA",
                    float(pcs),
                    "pcs",
                    cv_e,
                    "pad",
                    "gap_pad",
                    product.material_id,
                    order_id=oid,
                )
            )
            self.add_step(gp_id, "laminate", "LM-01", lam_s, lam_e)
            self.add_step(gp_id, "convert", conv, cv_s, cv_e)
            total += pcs
        self.orders[-1]["planned_qty"] = float(total)

    def filler_order(self, product: cat.FillerProduct, ready: datetime) -> None:
        rng = self.rng("schedule")
        oid = self._new_order(product.material_id, "filler_fill", "GOT", ready)
        parts = []
        for prefix, mid, recipe in (
            ("FA", product.part_a_id, product.recipe_a),
            ("FB", product.part_b_id, product.recipe_b),
        ):
            part = self._compound(
                prefix, mid, recipe, 50.0, ready, oid, "gap_filler", product.material_id, "part"
            )
            part.meta["test_after"] = part.created_at
            parts.append(part)
        ready_fill = max(p.created_at for p in parts) + timedelta(minutes=rng.randint(60, 240))
        total = 0
        for _ in range(2):
            fl_s, fl_e = self.book("FL-01", ready_fill, rng.randint(90, 120))
            kit_id = self.new_lot_id("GF", fl_e)
            cons = [floor_to(p.quantity / 2, 2) for p in parts]
            pcs = int(sum(cons) / cat.KIT_KG_PER_PCS)
            for p, c in zip(parts, cons, strict=True):
                self.link(p.lot_id, kit_id, c)
            kit = self.add_lot(
                Lot(
                    kit_id,
                    product.material_id,
                    "GOT",
                    float(pcs),
                    "pcs",
                    fl_e,
                    "kit",
                    "gap_filler",
                    product.material_id,
                    order_id=oid,
                )
            )
            kit.meta["test_after"] = fl_e
            self.add_step(kit_id, "fill", "FL-01", fl_s, fl_e)
            total += pcs
        self.orders[-1]["planned_qty"] = float(total)

    def schedule(self) -> None:
        rng = self.rng("orders")
        pads = cat.PAD_PRODUCTS
        fillers = cat.FILLER_PRODUCTS
        for w in range(WEEKS):
            week_start = PERIOD_START + timedelta(weeks=w)
            planned: list[tuple[int, int, Any]] = []
            n_pad = rng.randint(12, 16)
            n_fil = rng.randint(5, 7)
            for i in range(n_pad):
                p = rng.choices(pads, weights=[p.weight for p in pads])[0]
                planned.append((rng.randint(0, 4), i, p))
            for i in range(n_fil):
                f = rng.choices(fillers, weights=[f.weight for f in fillers])[0]
                planned.append((rng.randint(0, 4), n_pad + i, f))
            planned.sort(key=lambda t: (t[0], t[1]))
            for day, _, prod in planned:
                ready = week_start + timedelta(days=day, hours=6)
                if isinstance(prod, cat.PadProduct):
                    self.pad_order(prod, ready)
                else:
                    self.filler_order(prod, ready)

    # ------------------------------------------------------------- maintenance
    def maintenance_log(self) -> None:
        rng = self.rng("maintenance")
        months = []
        d = PERIOD_START
        while d < PERIOD_END:
            first = d.replace(day=1)
            first_monday = first + timedelta(days=(7 - first.weekday()) % 7)
            if first_monday >= PERIOD_START and first_monday not in months:
                months.append(first_monday)
            d = (first + timedelta(days=32)).replace(day=1)
        for m_idx, monday in enumerate(months):
            when = monday.replace(hour=5, minute=30)
            for mx in cat.MIXERS:
                base = round(1.0 + 0.04 * m_idx + 0.05 * (rng.random() - 0.5), 2)
                value = round(self.plan.mixer_clearance(mx, when, base), 2)
                self.maintenance.append(
                    Maintenance(
                        mx,
                        when,
                        "inspection",
                        "Monthly inspection: blade-to-wall clearance measured.",
                        "blade_wall_clearance",
                        value,
                        "mm",
                        3.0,
                    )
                )
            if m_idx % 3 == 0:
                for eq_id, _, _, eq_type in cat.EQUIPMENT:
                    q_when = monday + timedelta(days=5, hours=rng.randint(7, 12))
                    if eq_type in {
                        "thermal_tester",
                        "durometer",
                        "thickness_gauge",
                        "tensile_frame",
                        "rheometer",
                    }:
                        self.maintenance.append(
                            Maintenance(
                                eq_id,
                                q_when,
                                "calibration",
                                "Quarterly calibration against reference standard; within limits.",
                            )
                        )
                    else:
                        self.maintenance.append(
                            Maintenance(
                                eq_id,
                                q_when,
                                "preventive",
                                "Quarterly preventive maintenance completed; no findings.",
                            )
                        )
        self.maintenance.extend(self.plan.extra_maintenance())
        self.maintenance.sort(key=lambda m: (m.logged_at, m.equipment_id, m.kind, m.note))
        for i, m in enumerate(self.maintenance, start=1):
            m.log_id = f"ML-{i:05d}"

    # ------------------------------------------------------------------- tests
    def test_lots(self) -> None:
        rng = self.rng("tests")
        pad_by_id = {p.material_id: p for p in cat.PAD_PRODUCTS}
        fil_by_id = {f.material_id: f for f in cat.FILLER_PRODUCTS}
        for lot in self.lots.values():
            if lot.kind == "sheet":
                props = pad_by_id[lot.product].sheet_tests
            elif lot.kind == "part":
                props = fil_by_id[lot.product].part_tests
            elif lot.kind == "kit":
                props = fil_by_id[lot.product].kit_tests
            else:
                continue
            tested_at = lot.meta["test_after"] + timedelta(hours=rng.randint(2, 20))
            for prop in props:
                base = clipped(rng, prop.mean, prop.sd, prop.lo, prop.hi, prop.decimals)
                value = round(self.plan.test_effect(self, lot, prop, base), prop.decimals)
                self.tests.append(TestResult(lot.lot_id, prop, value, tested_at))
        self.tests.sort(key=lambda t: (t.tested_at, t.lot_id, t.prop.name))
        for i, t in enumerate(self.tests, start=1):
            t.result_id = f"TR-{i:06d}"

    # --------------------------------------------------------------- inventory
    def take_inventory(self) -> None:
        rng = self.rng("inventory")
        consumed: dict[str, float] = {}
        for parent, _, qty in self.genealogy:
            consumed[parent] = consumed.get(parent, 0.0) + qty
        for lot in self.lots.values():
            remaining = round(lot.quantity - consumed.get(lot.lot_id, 0.0), 3)
            if lot.kind in {"pad", "kit"}:
                age = (SNAPSHOT - lot.created_at).days
                if age > SHIPPED_AFTER_DAYS and lot.status == "released":
                    remaining = 0.0
                elif lot.status == "released":
                    remaining = float(math.floor(remaining * (0.3 + 0.7 * rng.random())))
            if remaining < 1.0:
                continue
            if lot.kind == "kit" and remaining >= 10:
                at_sha = float(math.floor(remaining * 0.4))
                self.inventory.append(
                    ("GOT", lot.lot_id, lot.material_id, remaining - at_sha, lot.status)
                )
                self.inventory.append(("SHA", lot.lot_id, lot.material_id, at_sha, lot.status))
            else:
                self.inventory.append(
                    (lot.site, lot.lot_id, lot.material_id, remaining, lot.status)
                )

    # ------------------------------------------------------------------- build
    def build(self) -> Plant:
        self.schedule()
        self.maintenance_log()
        self.plan.after_schedule(self)
        self.test_lots()
        self.after_tests()
        self.take_inventory()
        return self

    def after_tests(self) -> None:
        """Hook for notifications; the base plant writes none."""
        return None


# ---------------------------------------------------------------------- writers
def _materials() -> list[tuple[str, str, str, str | None, str]]:
    rows: list[tuple[str, str, str, str | None, str]] = []
    for rm in cat.RAW_MATERIALS:
        rows.append((rm.material_id, rm.name, "raw", None, rm.unit))
    for p in cat.PAD_PRODUCTS:
        rows.append(
            (p.compound_id, f"Compound for {p.material_id}", "intermediate", "gap_pad", "kg")
        )
        rows.append(
            (p.sheet_id, f"Cured sheet for {p.material_id}", "intermediate", "gap_pad", "m2")
        )
        rows.append((p.material_id, p.name, "finished", "gap_pad", "pcs"))
    for f in cat.FILLER_PRODUCTS:
        rows.append(
            (f.part_a_id, f"Part A for {f.material_id}", "intermediate", "gap_filler", "kg")
        )
        rows.append(
            (f.part_b_id, f"Part B for {f.material_id}", "intermediate", "gap_filler", "kg")
        )
        rows.append((f.material_id, f.name, "finished", "gap_filler", "pcs"))
    return rows


def _specifications() -> list[tuple[str, str, str, str, float | None, float | None, str]]:
    rows = []
    for rm in cat.RAW_MATERIALS:
        for c in rm.certs:
            rows.append(
                (rm.material_id, c.name, "supplier certificate of analysis", c.lo, c.hi, c.unit)
            )
    for p in cat.PAD_PRODUCTS:
        for t in p.sheet_tests:
            rows.append((p.sheet_id, t.name, t.method, t.lo, t.hi, t.unit))
    for f in cat.FILLER_PRODUCTS:
        for t in f.part_tests:
            rows.append((f.part_a_id, t.name, t.method, t.lo, t.hi, t.unit))
            rows.append((f.part_b_id, t.name, t.method, t.lo, t.hi, t.unit))
        for t in f.kit_tests:
            rows.append((f.material_id, t.name, t.method, t.lo, t.hi, t.unit))
    return [(f"SP-{i:03d}", *r) for i, r in enumerate(rows, start=1)]


def write_plant(plant: Plant, path: Path) -> None:
    conn = create_plant_db(path)
    with conn:
        ex = conn.executemany
        ex(
            "INSERT INTO dataset_info VALUES (?, ?)",
            [
                ("generator_version", GENERATOR_VERSION),
                ("seed", str(plant.seed)),
                ("period_start", ts(PERIOD_START)),
                ("period_end", ts(PERIOD_END)),
                ("inventory_snapshot", ts(SNAPSHOT)),
                ("note", "Synthetic data for the fictional Frostline Thermal (ADR-0001)."),
            ],
        )
        ex("INSERT INTO site VALUES (?, ?, ?)", cat.SITES)
        ex("INSERT INTO area VALUES (?, ?, ?)", cat.AREAS)
        ex("INSERT INTO supplier VALUES (?, ?, ?)", cat.SUPPLIERS)
        ex(
            "INSERT INTO equipment VALUES (?, ?, ?, ?, 'in_service')",
            cat.EQUIPMENT,
        )
        ex(
            "INSERT INTO maintenance_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    m.log_id,
                    m.equipment_id,
                    ts(m.logged_at),
                    m.kind,
                    m.measurement,
                    m.value,
                    m.unit,
                    m.limit_max,
                    m.note,
                )
                for m in plant.maintenance
            ],
        )
        ex("INSERT INTO material VALUES (?, ?, ?, ?, ?)", _materials())
        ex(
            "INSERT INTO production_order VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    o["order_id"],
                    o["material_id"],
                    o["site_code"],
                    o["route"],
                    o["planned_qty"],
                    o["unit"],
                    ts(o["planned_start"]),
                    ts(o["planned_end"]),
                    o["status"],
                )
                for o in plant.orders
            ],
        )
        ex(
            "INSERT INTO material_lot VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    lot.lot_id,
                    lot.material_id,
                    lot.site,
                    lot.supplier_id,
                    lot.order_id,
                    lot.quantity,
                    lot.unit,
                    lot.status,
                    ts(lot.created_at),
                )
                for lot in plant.lots.values()
            ],
        )
        ex("INSERT INTO certificate_value VALUES (?, ?, ?, ?)", plant.certs)
        ex(
            "INSERT INTO process_step VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    s.step_id,
                    s.lot_id,
                    s.step,
                    s.equipment_id,
                    ts(s.start),
                    ts(s.end),
                    shift_of(s.start),
                )
                for s in plant.steps
            ],
        )
        ex(
            "INSERT INTO process_parameter VALUES (?, ?, ?, ?, ?, ?)",
            [
                (p.step_id, p.parameter, p.setpoint, p.actual, p.tolerance, p.unit)
                for p in plant.params
            ],
        )
        ex("INSERT INTO genealogy VALUES (?, ?, ?)", plant.genealogy)
        ex("INSERT INTO specification VALUES (?, ?, ?, ?, ?, ?, ?)", _specifications())
        ex(
            "INSERT INTO test_result VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    t.result_id,
                    t.lot_id,
                    t.prop.name,
                    t.value,
                    t.prop.unit,
                    t.prop.method,
                    t.prop.instrument,
                    ts(t.tested_at),
                )
                for t in plant.tests
            ],
        )
        ex("INSERT INTO defect_code VALUES (?, ?, ?, ?)", cat.DEFECT_CODES)
        ex(
            "INSERT INTO notification VALUES (?, ?, ?, ?, ?)",
            [
                (n["notification_id"], n["source"], n["lot_id"], ts(n["reported_at"]), n["text"])
                for n in plant.notifications
            ],
        )
        ex("INSERT INTO inventory VALUES (?, ?, ?, ?, ?)", plant.inventory)
    conn.close()


def write_ground_truth(plant: Plant, path: Path) -> None:
    conn = create_ground_truth_db(path)
    with conn:
        conn.executemany(
            "INSERT INTO dataset_info VALUES (?, ?)",
            [("generator_version", GENERATOR_VERSION), ("seed", str(plant.seed))],
        )
        writer = getattr(plant.plan, "write_ground_truth", None)
        if writer is not None:
            writer(plant, conn)
    conn.close()


def make_plant(seed: int) -> Plant:
    from shopfloor.faults import InjectedFaults  # noqa: PLC0415 - faults imports this module

    return Plant(seed, InjectedFaults()).build()


def generate(seed: int, out: Path, *, force: bool = False) -> tuple[Plant, Path, Path]:
    out.mkdir(parents=True, exist_ok=True)
    plant_path = out / PLANT_FILENAME
    gt_path = out / GROUND_TRUTH_FILENAME
    for p in (plant_path, gt_path):
        if p.exists():
            if not force:
                raise FileExistsError(f"{p} exists; pass --force to overwrite")
            p.unlink()
    plant = make_plant(seed)
    write_plant(plant, plant_path)
    write_ground_truth(plant, gt_path)
    return plant, plant_path, gt_path


def summary(plant_path: Path, gt_path: Path) -> str:
    conn = sqlite3.connect(f"file:{plant_path.as_posix()}?mode=ro", uri=True)
    q = conn.execute
    lines = ["Lots by site, family and kind:"]
    for site, family, mtype, n in q(
        "SELECT l.site_code, coalesce(m.family, '-'), m.material_type, count(*) "
        "FROM material_lot l JOIN material m USING (material_id) "
        "GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
    ):
        lines.append(f"  {site}  {family:<10} {mtype:<12} {n:>5}")
    n_fin = q(
        "SELECT count(*) FROM material_lot JOIN material USING (material_id) "
        "WHERE material_type = 'finished'"
    ).fetchone()[0]
    n_prod = q(
        "SELECT count(*) FROM material_lot WHERE production_order_id IS NOT NULL"
    ).fetchone()[0]
    lines.append(f"  finished lots: {n_fin}; all produced lots: {n_prod}")
    n_raw, n_sup = q(
        "SELECT count(*), count(DISTINCT supplier_id) FROM material_lot "
        "WHERE supplier_id IS NOT NULL"
    ).fetchone()
    lines.append(f"Raw-material lots: {n_raw} from {n_sup} suppliers")
    for table in (
        "production_order",
        "process_step",
        "process_parameter",
        "genealogy",
        "test_result",
        "certificate_value",
        "maintenance_log",
        "notification",
        "inventory",
    ):
        lines.append(f"  {table:<18} {q(f'SELECT count(*) FROM {table}').fetchone()[0]:>6} rows")
    conn.close()
    lines.extend(_ground_truth_summary(gt_path))
    return "\n".join(lines)


def _ground_truth_summary(gt_path: Path) -> list[str]:
    conn = sqlite3.connect(f"file:{gt_path.as_posix()}?mode=ro", uri=True)
    q = conn.execute
    lines: list[str] = []
    tables = {r[0] for r in q("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "fault" in tables and q("SELECT count(*) FROM fault").fetchone()[0]:
        lines.append("Faults by mechanism (entity, exposed lots, notifications):")
        for fid, mech, entity, n_exp, n_not in q(
            "SELECT f.fault_id, f.mechanism, f.entity_id, "
            "(SELECT count(*) FROM exposed_lot e WHERE e.fault_id = f.fault_id), "
            "(SELECT count(*) FROM notification_label n WHERE n.fault_id = f.fault_id) "
            "FROM fault f ORDER BY f.fault_id"
        ):
            lines.append(f"  {fid} {mech:<24} {entity:<14} exposed={n_exp:>4} notified={n_not:>4}")
        for label, n in q("SELECT label, count(*) FROM notification_label GROUP BY 1 ORDER BY 1"):
            lines.append(f"Notifications labelled {label}: {n}")
    conn.close()
    return lines


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m shopfloor.generate",
        description=(
            "Generate the synthetic Frostline Thermal plant database and a separate "
            "ground-truth database from a seed."
        ),
    )
    parser.add_argument("--seed", type=int, default=7, help="random seed (default: 7)")
    parser.add_argument(
        "--out", type=Path, default=Path("data"), help="output directory (default: ./data)"
    )
    parser.add_argument(
        "--force", action="store_true", help="overwrite existing database files in --out"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _, plant_path, gt_path = generate(args.seed, args.out, force=args.force)
    print(f"Wrote {plant_path} and {gt_path} (seed {args.seed})")
    print(summary(plant_path, gt_path))
    digests = dataset_digest(plant_path, gt_path)
    print(f"plant digest:        {digests['plant']}")
    print(f"ground-truth digest: {digests['ground_truth']}")
    print(f"dataset digest:      {digests['dataset']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
