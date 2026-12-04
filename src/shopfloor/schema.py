"""SQLite schemas for the plant database and the separate ground-truth database.

The plant schema implements ``docs/DATA-MODEL.md``. Every table is ``STRICT``; enumerated columns
carry a named ``CHECK`` constraint so a failed write names the rule it broke; foreign keys are
enforced because :func:`shopfloor.db.connect` turns them on for every connection.

Naming convention for constraints (the tests rely on it):

- ``ck_<name>``                 hand-written; one case each in ``tests/test_schema.py``;
- ``ck_ts__<table>__<column>``   ISO-8601 timestamp format ``YYYY-MM-DDTHH:MM:SS``;
- ``ck_unit__<table>__<column>`` unit must be one of :data:`UNITS`.

The ground-truth schema lives in a different file and is described in :mod:`shopfloor.db`.
"""

from __future__ import annotations

SITES: tuple[str, ...] = ("GOT", "SHA")
FAMILIES: tuple[str, ...] = ("gap_pad", "gap_filler")
MATERIAL_TYPES: tuple[str, ...] = ("raw", "intermediate", "finished")
MATERIAL_UNITS: tuple[str, ...] = ("kg", "m2", "pcs")
LOT_STATUSES: tuple[str, ...] = ("released", "quarantine", "blocked")
EQUIPMENT_TYPES: tuple[str, ...] = (
    "mixer",
    "degasser",
    "casting_line",
    "calender",
    "fill_line",
    "oven",
    "thermal_tester",
    "durometer",
    "thickness_gauge",
    "tensile_frame",
    "rheometer",
    "slitter",
    "die_cutter",
    "laminator",
)
EQUIPMENT_STATUSES: tuple[str, ...] = ("in_service", "down", "retired")
MAINTENANCE_KINDS: tuple[str, ...] = ("inspection", "preventive", "corrective", "calibration")
ROUTES: tuple[str, ...] = ("pad_cast", "pad_calender", "filler_fill")
ORDER_STATUSES: tuple[str, ...] = ("planned", "released", "completed", "closed")
STEPS: tuple[str, ...] = ("mix", "degas", "cast", "calender", "cure", "convert", "laminate", "fill")
SHIFTS: tuple[str, ...] = ("A", "B", "C")
NOTIFICATION_SOURCES: tuple[str, ...] = ("production", "qc", "customer")
ERP_ORDER_TYPES: tuple[str, ...] = (
    "quarantine",
    "retest",
    "rework",
    "replacement_production",
    "supplier_complaint",
)
ERP_ORDER_STATUSES: tuple[str, ...] = ("draft", "approved", "executed", "rejected")
UNITS: tuple[str, ...] = (
    "kg",
    "m2",
    "pcs",
    "mm",
    "µm",
    "°C",
    "min",
    "rpm",
    "mbar",
    "m/min",
    "bar",
    "g/min",
    "%",
    "ppm",
    "K·cm²/W",
    "Shore OO",
    "Pa·s",
    "N/25mm",
)

TS_GLOB = "[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]"


def _in(values: tuple[str, ...]) -> str:
    return "(" + ", ".join("'" + v.replace("'", "''") + "'" for v in values) + ")"


def _ts(table: str, col: str, *, nullable: bool = False) -> str:
    null = "" if nullable else " NOT NULL"
    cond = f"{col} GLOB '{TS_GLOB}'"
    if nullable:
        cond = f"{col} IS NULL OR {cond}"
    return f"{col} TEXT{null} CONSTRAINT ck_ts__{table}__{col} CHECK ({cond})"


def _unit(table: str, col: str, *, nullable: bool = False, values: tuple[str, ...] = UNITS) -> str:
    null = "" if nullable else " NOT NULL"
    cond = f"{col} IN {_in(values)}"
    if nullable:
        cond = f"{col} IS NULL OR {cond}"
    return f"{col} TEXT{null} CONSTRAINT ck_unit__{table}__{col} CHECK ({cond})"


PLANT_SCHEMA = f"""
CREATE TABLE dataset_info (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) STRICT;

CREATE TABLE site (
    site_code TEXT PRIMARY KEY CONSTRAINT ck_site_code CHECK (site_code IN {_in(SITES)}),
    name      TEXT NOT NULL UNIQUE,
    country   TEXT NOT NULL CONSTRAINT ck_site_country CHECK (country GLOB '[A-Z][A-Z]')
) STRICT;

CREATE TABLE area (
    area_id   TEXT PRIMARY KEY,
    site_code TEXT NOT NULL REFERENCES site (site_code),
    name      TEXT NOT NULL,
    UNIQUE (site_code, name)
) STRICT;

CREATE TABLE supplier (
    supplier_id TEXT PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    country     TEXT NOT NULL CONSTRAINT ck_supplier_country CHECK (country GLOB '[A-Z][A-Z]')
) STRICT;

CREATE TABLE equipment (
    equipment_id   TEXT PRIMARY KEY,
    area_id        TEXT NOT NULL REFERENCES area (area_id),
    name           TEXT NOT NULL,
    equipment_type TEXT NOT NULL
        CONSTRAINT ck_equipment_type CHECK (equipment_type IN {_in(EQUIPMENT_TYPES)}),
    status         TEXT NOT NULL
        CONSTRAINT ck_equipment_status CHECK (status IN {_in(EQUIPMENT_STATUSES)})
) STRICT;

CREATE TABLE maintenance_log (
    log_id       TEXT PRIMARY KEY,
    equipment_id TEXT NOT NULL REFERENCES equipment (equipment_id),
    {_ts("maintenance_log", "logged_at")},
    kind         TEXT NOT NULL
        CONSTRAINT ck_maintenance_kind CHECK (kind IN {_in(MAINTENANCE_KINDS)}),
    measurement  TEXT,
    value        REAL,
    {_unit("maintenance_log", "unit", nullable=True)},
    limit_max    REAL,
    note         TEXT NOT NULL,
    CONSTRAINT ck_maintenance_measurement CHECK (
        (measurement IS NULL) = (value IS NULL) AND (measurement IS NULL) = (unit IS NULL)
        AND (limit_max IS NULL OR measurement IS NOT NULL)
    )
) STRICT;

CREATE TABLE material (
    material_id   TEXT PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    material_type TEXT NOT NULL
        CONSTRAINT ck_material_type CHECK (material_type IN {_in(MATERIAL_TYPES)}),
    family        TEXT
        CONSTRAINT ck_material_family CHECK (family IS NULL OR family IN {_in(FAMILIES)}),
    {_unit("material", "unit", values=MATERIAL_UNITS)},
    CONSTRAINT ck_material_family_required CHECK (material_type = 'raw' OR family IS NOT NULL)
) STRICT;

CREATE TABLE production_order (
    order_id      TEXT PRIMARY KEY,
    material_id   TEXT NOT NULL REFERENCES material (material_id),
    site_code     TEXT NOT NULL REFERENCES site (site_code),
    route         TEXT NOT NULL CONSTRAINT ck_order_route CHECK (route IN {_in(ROUTES)}),
    planned_qty   REAL NOT NULL CONSTRAINT ck_order_qty CHECK (planned_qty > 0),
    {_unit("production_order", "unit", values=MATERIAL_UNITS)},
    {_ts("production_order", "planned_start")},
    {_ts("production_order", "planned_end")},
    status        TEXT NOT NULL CONSTRAINT ck_order_status CHECK (status IN {_in(ORDER_STATUSES)}),
    CONSTRAINT ck_order_dates CHECK (planned_end >= planned_start)
) STRICT;

CREATE TABLE material_lot (
    lot_id              TEXT PRIMARY KEY,
    material_id         TEXT NOT NULL REFERENCES material (material_id),
    site_code           TEXT NOT NULL REFERENCES site (site_code),
    supplier_id         TEXT REFERENCES supplier (supplier_id),
    production_order_id TEXT REFERENCES production_order (order_id),
    quantity            REAL NOT NULL CONSTRAINT ck_lot_quantity CHECK (quantity > 0),
    {_unit("material_lot", "unit", values=MATERIAL_UNITS)},
    status              TEXT NOT NULL
        CONSTRAINT ck_lot_status CHECK (status IN {_in(LOT_STATUSES)}),
    {_ts("material_lot", "created_at")},
    CONSTRAINT ck_lot_origin CHECK ((supplier_id IS NULL) <> (production_order_id IS NULL)),
    UNIQUE (lot_id, material_id)
) STRICT;

CREATE TABLE certificate_value (
    lot_id   TEXT NOT NULL REFERENCES material_lot (lot_id),
    property TEXT NOT NULL,
    value    REAL NOT NULL,
    {_unit("certificate_value", "unit")},
    PRIMARY KEY (lot_id, property)
) STRICT;

CREATE TABLE process_step (
    step_id        TEXT PRIMARY KEY,
    lot_id         TEXT NOT NULL REFERENCES material_lot (lot_id),
    step           TEXT NOT NULL CONSTRAINT ck_step_name CHECK (step IN {_in(STEPS)}),
    equipment_id   TEXT NOT NULL REFERENCES equipment (equipment_id),
    {_ts("process_step", "started_at")},
    {_ts("process_step", "ended_at")},
    operator_shift TEXT NOT NULL CONSTRAINT ck_step_shift CHECK (operator_shift IN {_in(SHIFTS)}),
    CONSTRAINT ck_step_times CHECK (ended_at > started_at),
    UNIQUE (lot_id, step)
) STRICT;

CREATE TABLE process_parameter (
    step_id   TEXT NOT NULL REFERENCES process_step (step_id),
    parameter TEXT NOT NULL,
    setpoint  REAL NOT NULL,
    actual    REAL NOT NULL,
    tolerance REAL NOT NULL CONSTRAINT ck_param_tolerance CHECK (tolerance > 0),
    {_unit("process_parameter", "unit")},
    PRIMARY KEY (step_id, parameter)
) STRICT;

CREATE TABLE genealogy (
    parent_lot_id     TEXT NOT NULL REFERENCES material_lot (lot_id),
    child_lot_id      TEXT NOT NULL REFERENCES material_lot (lot_id),
    quantity_consumed REAL NOT NULL CONSTRAINT ck_genealogy_qty CHECK (quantity_consumed > 0),
    PRIMARY KEY (parent_lot_id, child_lot_id),
    CONSTRAINT ck_genealogy_self CHECK (parent_lot_id <> child_lot_id)
) STRICT;

CREATE TABLE specification (
    spec_id     TEXT PRIMARY KEY,
    material_id TEXT NOT NULL REFERENCES material (material_id),
    property    TEXT NOT NULL,
    test_method TEXT NOT NULL,
    min_value   REAL,
    max_value   REAL,
    {_unit("specification", "unit")},
    CONSTRAINT ck_spec_limits CHECK (
        (min_value IS NOT NULL OR max_value IS NOT NULL)
        AND (min_value IS NULL OR max_value IS NULL OR min_value <= max_value)
    ),
    UNIQUE (material_id, property)
) STRICT;

CREATE TABLE test_result (
    result_id     TEXT PRIMARY KEY,
    lot_id        TEXT NOT NULL REFERENCES material_lot (lot_id),
    property      TEXT NOT NULL,
    value         REAL NOT NULL,
    {_unit("test_result", "unit")},
    test_method   TEXT NOT NULL,
    instrument_id TEXT NOT NULL REFERENCES equipment (equipment_id),
    {_ts("test_result", "tested_at")},
    UNIQUE (lot_id, property, tested_at)
) STRICT;

CREATE TABLE defect_code (
    code               TEXT PRIMARY KEY CONSTRAINT ck_defect_code CHECK (code GLOB 'D[0-9][0-9]'),
    description        TEXT NOT NULL,
    typical_causes     TEXT NOT NULL,
    related_properties TEXT NOT NULL
) STRICT;

CREATE TABLE notification (
    notification_id TEXT PRIMARY KEY,
    source          TEXT NOT NULL
        CONSTRAINT ck_notification_source CHECK (source IN {_in(NOTIFICATION_SOURCES)}),
    lot_id          TEXT NOT NULL REFERENCES material_lot (lot_id),
    {_ts("notification", "reported_at")},
    text            TEXT NOT NULL CONSTRAINT ck_notification_text CHECK (length(trim(text)) > 0)
) STRICT;

CREATE TABLE inventory (
    site_code   TEXT NOT NULL REFERENCES site (site_code),
    lot_id      TEXT NOT NULL,
    material_id TEXT NOT NULL REFERENCES material (material_id),
    quantity    REAL NOT NULL CONSTRAINT ck_inventory_qty CHECK (quantity > 0),
    status      TEXT NOT NULL CONSTRAINT ck_inventory_status CHECK (status IN {_in(LOT_STATUSES)}),
    PRIMARY KEY (site_code, lot_id),
    FOREIGN KEY (lot_id, material_id) REFERENCES material_lot (lot_id, material_id)
) STRICT;

CREATE TABLE erp_order (
    order_id       TEXT PRIMARY KEY,
    order_type     TEXT NOT NULL
        CONSTRAINT ck_erp_type CHECK (order_type IN {_in(ERP_ORDER_TYPES)}),
    status         TEXT NOT NULL
        CONSTRAINT ck_erp_status CHECK (status IN {_in(ERP_ORDER_STATUSES)}),
    lot_id         TEXT REFERENCES material_lot (lot_id),
    material_id    TEXT REFERENCES material (material_id),
    site_code      TEXT NOT NULL REFERENCES site (site_code),
    quantity       REAL CONSTRAINT ck_erp_qty CHECK (quantity IS NULL OR quantity > 0),
    {_unit("erp_order", "unit", nullable=True, values=MATERIAL_UNITS)},
    {_ts("erp_order", "created_at")},
    created_by     TEXT NOT NULL,
    approved_by    TEXT,
    approval_grant TEXT,
    CONSTRAINT ck_erp_approval CHECK (
        status IN ('draft', 'rejected')
        OR (approved_by IS NOT NULL AND approval_grant IS NOT NULL AND approved_by <> created_by)
    ),
    CONSTRAINT ck_erp_target CHECK (lot_id IS NOT NULL OR material_id IS NOT NULL)
) STRICT;

CREATE INDEX ix_lot_material ON material_lot (material_id);
CREATE INDEX ix_genealogy_child ON genealogy (child_lot_id);
CREATE INDEX ix_step_lot ON process_step (lot_id);
CREATE INDEX ix_step_equipment ON process_step (equipment_id, started_at);
CREATE INDEX ix_test_lot ON test_result (lot_id);
CREATE INDEX ix_notification_lot ON notification (lot_id);
CREATE INDEX ix_maintenance_equipment ON maintenance_log (equipment_id, logged_at);
"""

MECHANISMS: tuple[str, ...] = (
    "filler_moisture",
    "oven_temperature_drift",
    "mixer_blade_wear",
    "catalyst_low_activity",
    "calender_gap_drift",
    "liner_low_release_force",
    "degasser_vacuum_loss",
)
LABELS: tuple[str, ...] = ("fault", "no_findable_cause")

GROUND_TRUTH_SCHEMA = f"""
CREATE TABLE dataset_info (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) STRICT;

CREATE TABLE fault (
    fault_id     TEXT PRIMARY KEY,
    mechanism    TEXT NOT NULL UNIQUE
        CONSTRAINT ck_fault_mechanism CHECK (mechanism IN {_in(MECHANISMS)}),
    entity_table TEXT NOT NULL
        CONSTRAINT ck_fault_entity_table CHECK (entity_table IN ('material_lot', 'equipment')),
    entity_id    TEXT NOT NULL,
    {_ts("fault", "window_start")},
    {_ts("fault", "window_end")},
    defect_codes TEXT NOT NULL,
    description  TEXT NOT NULL,
    CONSTRAINT ck_fault_window CHECK (window_end >= window_start)
) STRICT;

CREATE TABLE fault_evidence (
    fault_id     TEXT NOT NULL REFERENCES fault (fault_id),
    seq          INTEGER NOT NULL,
    record_table TEXT NOT NULL,
    record_key   TEXT NOT NULL,
    note         TEXT NOT NULL,
    PRIMARY KEY (fault_id, seq)
) STRICT;

CREATE TABLE exposed_lot (
    fault_id TEXT NOT NULL REFERENCES fault (fault_id),
    lot_id   TEXT NOT NULL,
    PRIMARY KEY (fault_id, lot_id)
) STRICT;

CREATE TABLE notification_label (
    notification_id TEXT PRIMARY KEY,
    label           TEXT NOT NULL CONSTRAINT ck_label CHECK (label IN {_in(LABELS)}),
    fault_id        TEXT REFERENCES fault (fault_id),
    defect_code     TEXT,
    CONSTRAINT ck_label_fault CHECK (
        (label = 'fault') = (fault_id IS NOT NULL)
        AND (fault_id IS NULL) = (defect_code IS NULL)
    )
) STRICT;

CREATE TABLE notification_chain (
    notification_id TEXT NOT NULL REFERENCES notification_label (notification_id),
    hop             INTEGER NOT NULL,
    record_table    TEXT NOT NULL,
    record_key      TEXT NOT NULL,
    note            TEXT NOT NULL,
    PRIMARY KEY (notification_id, hop)
) STRICT;
"""
