# Plant data model

Based loosely on the ISA-95 hierarchy and object types (equipment, material, personnel roles, process
segments, quality tests). Only what the agent needs is modelled. All values are synthetic and generic;
none comes from a real company's formulations or specifications.

## Hierarchy (ISA-95 equipment model)

```
Enterprise   Frostline Thermal (fictional)
└─ Site      GOT  Gothenburg  — compounding, casting, curing, testing
│  ├─ Area   Compounding   — planetary mixers MX-01..03, vacuum degasser DG-01
│  ├─ Area   Forming       — casting line CL-01, calender CA-01, dispenser fill line FL-01
│  ├─ Area   Curing        — tunnel ovens OV-01..02
│  └─ Area   QC lab        — thermal tester, durometer, thickness gauge, tensile frame, rheometer
└─ Site      SHA  Shanghai    — converting: slitting SL-01, die-cutting DC-01..02, liner lamination LM-01
```

## Products (two families)

| Family | Route | Key properties |
|---|---|---|
| Gap pads | mix → degas → cast/calender → cure → (convert) | thickness, hardness (Shore OO), thermal impedance, deflection under load |
| Dispensable gap fillers (2-part) | mix A/B separately → degas → fill cartridges | viscosity, flow rate, cure time, thermal impedance after cure |

## Raw materials (generic)

Silicone base polymer, crosslinker, platinum catalyst, inhibitor, ceramic fillers (alumina,
boron nitride, aluminium nitride, zinc oxide), pigment, release liner. Each raw-material lot has a
supplier, certificate values (e.g. particle size, moisture) and receipt date.

## Core tables

| Table | Key fields |
|---|---|
| `site`, `area`, `equipment` | ISA-95 hierarchy; equipment type, status, maintenance log |
| `material` | material ID, type (raw / intermediate / finished), unit |
| `material_lot` | lot ID, material, supplier, quantity, certificate values, status (released / quarantine / blocked) |
| `production_order` | order ID, product, planned quantity, route, dates |
| `process_step` | lot, step (mix, degas, cast, cure, convert), equipment, start/end, setpoints, actuals, operator shift |
| `genealogy` | parent lot → child lot, quantity consumed |
| `specification` | product, property, test method, min/max, unit |
| `test_result` | lot, property, value, unit, method, instrument, date |
| `defect_code` | code, description, typical causes, related properties |
| `notification` | ID, source (production / QC / customer), free text, lot, date; ground-truth label kept in a separate table the agent cannot read |
| `inventory` | material, site, lot, quantity, status |
| `erp_order` | written only via the approval-gated tool |

## Test methods (by public standard name)

Thermal impedance (ASTM D5470), hardness (ASTM D2240, Shore OO), thickness, compression/deflection,
viscosity (rheometer), volume resistivity, dielectric breakdown, outgassing (ASTM E595, for selected
products).

## Defect catalogue (initial)

| Code | Defect | Typical causes in the model |
|---|---|---|
| D01 | Voids / bubbles | insufficient degassing, filler moisture, entrapped air at casting |
| D02 | Filler agglomerates | mixer wear, wrong addition order, filler lot with off-spec particle size |
| D03 | Under-cure / tacky | oven temperature low, inhibitor overdose, catalyst lot activity low |
| D04 | Over-hard | over-cure, crosslinker overdose |
| D05 | Thickness out of tolerance | calender gap drift, casting speed |
| D06 | Thermal impedance high | D01, D02, low filler loading |
| D07 | Oil bleed | under-cure, base polymer lot |
| D08 | Liner delamination | lamination pressure, liner lot |
| D09 | Contamination | cleaning between batches, raw-material lot |

Injected faults in Phase 1 use these causes so every labelled notification has a findable chain in the
data. Some notifications deliberately have none.

## Derived read: `candidate_causes` (Phase 2C)

`candidate_causes(notification_id)` is an MCP read tool computed from the plant tables only:
`notification`, `material_lot`, `genealogy`, `process_step`, `certificate_value`, `specification`,
`test_result` and `maintenance_log`. The code (`src/shopfloor/candidates.py`) imports nothing but
the read layer and names no ground-truth table; `tests/test_candidates.py` fails if that changes,
and runs it against a plant file with no ground-truth file beside it.

- **Scope:** the notified lot and its ancestors up to five genealogy hops, and the machines that
  ran a process step on them.
- **Window:** a lot's own records; tests on or before the notification's `reported_at`; a
  machine's maintenance from 31 days before its first step on the chain up to `reported_at`.
- **Anomalies:** tier 1, a certificate value outside its material's incoming specification, a test
  result outside its specification, or a maintenance measurement above `limit_max`; tier 2, a test
  result within 10 % of a specification limit (of the range when both limits exist); tier 3, any
  other maintenance entry in the window. Process-parameter excursions are not among them.
- **Rank and bound:** best tier, then earliest record, then ID; at most 8 candidates with 1 to 3
  records each, `truncated` when there were more.
- **Output:** for each candidate its kind (`material_lot` or `equipment`), ID and records, each
  record as data (value, unit, limit, relation such as `above_max`) with the ID to cite: a test's
  `result_id`, a maintenance entry's `log_id`, or for a certificate value, which has no ID of its
  own, the `spec_id` it breaks. Never a cause, fault or hypothesis.

Only the `candidate-first` and `candidate-first-strict` prompt variants are offered the tool;
every earlier variant sees the tool list it had before.
