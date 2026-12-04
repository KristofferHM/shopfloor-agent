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
└─ Site      (second site) — converting: slitting SL-01, die-cutting DC-01..02, liner lamination LM-01
```

## Products (proposal: two families)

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
