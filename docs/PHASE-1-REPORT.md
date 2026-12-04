# Phase 1 report: plant model and synthetic data

Status: exit criteria pass locally (Windows 10, Python 3.12.12, SQLite 3.50.4). The numbers below
come from `uv run pytest` and from `uv run python -m shopfloor.generate --seed 7` run twice into two
directories.

## What was built

- `src/shopfloor/schema.py`: SQLite schema for `docs/DATA-MODEL.md`, all tables `STRICT`, named
  `CHECK` constraints on every enumerated column (status, source, unit, site code, family, step,
  shift, timestamps), `UNIQUE` and `NOT NULL` where the model implies them. `db.connect()` switches
  foreign keys on for every connection.
- Tables beyond the data model's list, needed to hold what it describes: `supplier`,
  `certificate_value` (lot certificate values), `process_parameter` (setpoint, actual, tolerance
  per step), `maintenance_log` (the equipment maintenance log, with measured values and limits),
  `dataset_info` (seed and generator version).
- `src/shopfloor/generate.py`: seeded generator, 52 weeks from 2025-11-03. GOT mixes, degasses,
  casts or calenders, cures and tests; SHA laminates and converts gap pads. Raw lots are received
  on demand from six fictional suppliers with certificate values.
- `src/shopfloor/faults.py`: seven injected mechanisms, each recorded in `plant_ground_truth.db`
  with its entity, window, mechanism, evidence records and exposed lots.
- `src/shopfloor/notifications.py`: notifications written from the data, with labels and
  diagnosis chains in the ground truth.
- `src/shopfloor/dump.py`: canonical row-sorted dump and SHA-256 digest used for determinism.
- CI: `.github/workflows/ci.yml` runs `uv sync --locked`, `ruff check`, `ruff format --check`
  and `pytest` on push and pull request.

The ground truth is a separate file. That is an interface boundary, not a security one: the plant
database has no table, view, trigger or column that refers to it, and a test proves a connection
to the plant file alone cannot reach a label. Nothing stops a process from opening the second file.

## Tests

239 tests, all passing (`239 passed in 34.50s`):

- schema: every named `CHECK`, every foreign key, every `UNIQUE` and every `NOT NULL` column
  rejects a bad write; coverage is derived from the live schema, so a new constraint without a
  case fails; foreign keys on for every connection, and shown to be off without the pragma;
- genealogy: acyclic, no dangling parents, consumption and inventory never exceed production;
- determinism: a second `--seed 7` run through the CLI matches row by row; the digest is pinned;
- ground truth: every exposed lot shows its fault in plant data, every other lot is clean, and
  the plant file reaches no label;
- cause chains: for each labelled notification an independent walk of the plant data reaches the
  labelled entity, and every hop of the recorded chain exists and is reachable; unexplained
  notifications have nothing to find; a mutation test breaks one link per mechanism and the check
  fails for each.

## Generator output (seed 7)

| | |
|---|---|
| Finished lots | 2,100: GOT gap fillers 632, SHA gap pads 1,468 |
| All produced lots | 4,200 (adds 1,468 GOT pad compounds/sheets and 632 filler part A/B lots) |
| Raw-material lots | 153 from 6 suppliers (GOT 138, SHA 15 liner lots) |
| Production orders | 1,050 |
| Process steps / parameters | 7,768 / 14,802 |
| Genealogy edges | 12,550 |
| Test results | 5,464 |
| Notifications | 351: 301 labelled with a fault, 50 with no findable cause |
| by source | customer 142, production 114, QC 95 |

| Fault | Mechanism | Entity | Exposed lots | Notifications |
|---|---|---|---|---|
| F01 | filler_moisture | ALU-2604-001 | 156 | 43 |
| F02 | oven_temperature_drift | OV-02 | 93 | 43 |
| F03 | mixer_blade_wear | MX-02 | 148 | 43 |
| F04 | catalyst_low_activity | CAT-2622-001 | 166 | 43 |
| F05 | calender_gap_drift | CA-01 | 117 | 43 |
| F06 | liner_low_release_force | LIN-2632-001 | 89 | 43 |
| F07 | degasser_vacuum_loss | DG-01 | 232 | 43 |

Determinism: both runs gave dataset digest
`e4df0bf5de9187508aa98bbbd078d4aa440bd821aebb73471f4e1637ced4dddb`
(plant `fb8b64d6dd4d69f757bca4d8a5c4b65ea8b68c52b5c3cb048ffe9ef927ccbb5d`,
ground truth `ab68f62b55008ee5f5ef2a332c22f930cada593e5914f951962c44a84e612fb5`).

## Example

`QN-00141` (customer, lot `GP-2616-002`, 2026-05-09T16:59:00):

> Customer complaint, lot GP-2616-002: white specks/lumps in pads, rejected at incoming

Label: fault `F03` (mixer_blade_wear, MX-02), defect `D02`. Chain:

1. `test_result TR-002327`: sheet `SH-2615-002` thermal impedance 0.329 K·cm²/W, spec max 0.30
2. `genealogy SH-2615-002 → GP-2616-002`
3. `genealogy CP-2615-002 → SH-2615-002`
4. `process_step PS-003337`: compound mixed on MX-02, 2026-04-06 06:00
5. `maintenance_log ML-00055`: MX-02 blade-to-wall clearance 3.3 mm at 05:30 that day, limit 3.0

## Choices and what is not done

- "~2,000 lots" is read as finished lots (2,100). Counting intermediates it is 4,200.
- Faults are deliberately clean: baseline noise is clipped inside every spec and tolerance, and
  notifications are written only on lots exposed to exactly one fault (six lots carry both F04 and
  F05 and get none). That keeps every label unambiguous; it is less messy than a real plant.
- Counts in production and customer texts (pieces scrapped, m² set aside) are generated text, not
  records in the plant database. Test values quoted by QC notifications are real records.
- The 50 unexplained notifications describe handling, packaging and appearance, which the plant
  model does not record; "no findable cause" holds because the model is silent on them.
- `erp_order` exists with its constraints (approval by a different identity) but holds no rows;
  the approval-gated write tool is Phase 2 and was not started.
- No `eval-runs/` entry: Phase 1 has no model to evaluate; its exit criteria are the tests above.
- Determinism holds across platforms: the digest was pinned on Windows and the same test passes in
  CI on ubuntu-latest (Python 3.12.16, run 47383478403, `239 passed`). Noise uses only exact IEEE
  arithmetic, which is why.
- The first CI run (47383272785) failed at set-up: `astral-sh/setup-uv@v10` does not exist as a
  tag. Pinned to `v10.4.2` in a follow-up commit.
