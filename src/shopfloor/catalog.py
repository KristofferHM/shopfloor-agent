"""Static master data for the fictional Frostline Thermal plant.

Everything here is invented and generic (ADR-0001): supplier names are labelled fictional, product
codes are made up, recipes and limits are round textbook-level numbers chosen to make a plausible
plant, not taken from any real formulation or datasheet.
"""

from __future__ import annotations

from dataclasses import dataclass

SITES = [
    ("GOT", "Gothenburg", "SE"),
    ("SHA", "Shanghai", "CN"),
]

AREAS = [
    ("GOT-CMP", "GOT", "Compounding"),
    ("GOT-FRM", "GOT", "Forming"),
    ("GOT-CUR", "GOT", "Curing"),
    ("GOT-QC", "GOT", "QC lab"),
    ("SHA-CNV", "SHA", "Converting"),
]

# equipment_id, area_id, name, type
EQUIPMENT = [
    ("MX-01", "GOT-CMP", "Planetary mixer 1", "mixer"),
    ("MX-02", "GOT-CMP", "Planetary mixer 2", "mixer"),
    ("MX-03", "GOT-CMP", "Planetary mixer 3", "mixer"),
    ("DG-01", "GOT-CMP", "Vacuum degasser", "degasser"),
    ("CL-01", "GOT-FRM", "Casting line", "casting_line"),
    ("CA-01", "GOT-FRM", "Calender", "calender"),
    ("FL-01", "GOT-FRM", "Cartridge fill line", "fill_line"),
    ("OV-01", "GOT-CUR", "Tunnel oven 1", "oven"),
    ("OV-02", "GOT-CUR", "Tunnel oven 2", "oven"),
    ("TT-01", "GOT-QC", "Thermal impedance tester", "thermal_tester"),
    ("DU-01", "GOT-QC", "Durometer", "durometer"),
    ("TG-01", "GOT-QC", "Thickness gauge", "thickness_gauge"),
    ("TF-01", "GOT-QC", "Tensile/compression frame", "tensile_frame"),
    ("RH-01", "GOT-QC", "Rheometer", "rheometer"),
    ("SL-01", "SHA-CNV", "Slitter", "slitter"),
    ("DC-01", "SHA-CNV", "Die cutter 1", "die_cutter"),
    ("DC-02", "SHA-CNV", "Die cutter 2", "die_cutter"),
    ("LM-01", "SHA-CNV", "Liner laminator", "laminator"),
]
MIXERS = ["MX-01", "MX-02", "MX-03"]
OVENS = ["OV-01", "OV-02"]
CONVERTERS = ["SL-01", "DC-01", "DC-02"]

SUPPLIERS = [
    ("SUP-A", "Fictional Supplier A", "DE"),
    ("SUP-B", "Fictional Supplier B", "SE"),
    ("SUP-C", "Fictional Supplier C", "CN"),
    ("SUP-D", "Fictional Supplier D", "JP"),
    ("SUP-E", "Fictional Supplier E", "US"),
    ("SUP-F", "Fictional Supplier F", "CN"),
]


@dataclass(frozen=True)
class CertProperty:
    name: str
    unit: str
    mean: float
    sd: float
    lo: float | None
    hi: float | None
    decimals: int


@dataclass(frozen=True)
class RawMaterial:
    material_id: str
    name: str
    unit: str
    prefix: str
    lot_size: float
    site: str
    suppliers: tuple[str, ...]
    certs: tuple[CertProperty, ...]


def _c(name, unit, mean, sd, lo, hi, dec):  # noqa: ANN001, ANN202 - compact table rows
    return CertProperty(name, unit, mean, sd, lo, hi, dec)


RAW_MATERIALS = [
    RawMaterial(
        "RM-POLY",
        "Vinyl silicone base polymer",
        "kg",
        "POL",
        1000.0,
        "GOT",
        ("SUP-A", "SUP-C"),
        (_c("viscosity", "Pa·s", 1.0, 0.025, 0.9, 1.1, 3),),
    ),
    RawMaterial(
        "RM-XLINK",
        "Hydride crosslinker",
        "kg",
        "XL",
        100.0,
        "GOT",
        ("SUP-A",),
        (_c("hydride_content", "%", 0.80, 0.02, 0.70, 0.90, 3),),
    ),
    RawMaterial(
        "RM-CAT",
        "Platinum catalyst",
        "kg",
        "CAT",
        2.0,
        "GOT",
        ("SUP-B", "SUP-D"),
        (_c("pt_content", "ppm", 5000.0, 100.0, 4500.0, 5500.0, 0),),
    ),
    RawMaterial(
        "RM-INH",
        "Cure inhibitor",
        "kg",
        "INH",
        2.0,
        "GOT",
        ("SUP-A",),
        (_c("purity", "%", 99.3, 0.2, 98.0, None, 2),),
    ),
    RawMaterial(
        "RM-ALU",
        "Alumina filler",
        "kg",
        "ALU",
        2000.0,
        "GOT",
        ("SUP-C", "SUP-E", "SUP-F"),
        (
            _c("d50", "µm", 15.0, 1.0, 10.0, 20.0, 2),
            _c("moisture", "%", 0.08, 0.02, None, 0.20, 3),
        ),
    ),
    RawMaterial(
        "RM-BN",
        "Boron nitride filler",
        "kg",
        "BN",
        800.0,
        "GOT",
        ("SUP-D", "SUP-E"),
        (
            _c("d50", "µm", 30.0, 2.0, 20.0, 40.0, 2),
            _c("moisture", "%", 0.06, 0.015, None, 0.20, 3),
        ),
    ),
    RawMaterial(
        "RM-ALN",
        "Aluminium nitride filler",
        "kg",
        "ALN",
        1000.0,
        "GOT",
        ("SUP-D", "SUP-F"),
        (
            _c("d50", "µm", 10.0, 1.0, 5.0, 15.0, 2),
            _c("moisture", "%", 0.05, 0.012, None, 0.15, 3),
        ),
    ),
    RawMaterial(
        "RM-ZNO",
        "Zinc oxide filler",
        "kg",
        "ZNO",
        500.0,
        "GOT",
        ("SUP-C",),
        (
            _c("d50", "µm", 1.0, 0.1, 0.5, 2.0, 3),
            _c("moisture", "%", 0.07, 0.015, None, 0.20, 3),
        ),
    ),
    RawMaterial(
        "RM-PIG",
        "Pigment masterbatch",
        "kg",
        "PIG",
        50.0,
        "GOT",
        ("SUP-B",),
        (_c("moisture", "%", 0.20, 0.04, None, 0.50, 3),),
    ),
    RawMaterial(
        "RM-LINER",
        "Release liner",
        "m2",
        "LIN",
        2000.0,
        "SHA",
        ("SUP-B", "SUP-F"),
        (
            _c("release_force", "N/25mm", 0.25, 0.02, 0.15, 0.40, 3),
            _c("thickness", "µm", 75.0, 1.0, 70.0, 80.0, 1),
        ),
    ),
]
RAW_BY_ID = {r.material_id: r for r in RAW_MATERIALS}


@dataclass(frozen=True)
class TestProperty:
    name: str
    unit: str
    method: str
    instrument: str
    mean: float
    sd: float
    lo: float | None
    hi: float | None
    decimals: int


def _t(name, unit, method, instrument, mean, sd, lo, hi, dec):  # noqa: ANN001, ANN202
    return TestProperty(name, unit, method, instrument, mean, sd, lo, hi, dec)


THICKNESS = "thickness gauge, 5-point mean"
HARDNESS = "ASTM D2240, Shore OO"
IMPEDANCE = "ASTM D5470, 50 psi"
DEFLECTION = "compression-deflection, 50 psi"
VISCOSITY = "rotational rheometer, 10 1/s"
CURE_TIME = "rheometer cure profile, 25 °C"
FLOW = "dispense flow rate, 90 psi"


@dataclass(frozen=True)
class PadProduct:
    material_id: str
    name: str
    route: str  # pad_cast | pad_calender
    thickness_mm: float
    part_area_m2: float
    compound_id: str
    sheet_id: str
    recipe: dict[str, float]  # kg per 100 kg batch
    sheet_tests: tuple[TestProperty, ...]
    weight: int


@dataclass(frozen=True)
class FillerProduct:
    material_id: str
    name: str
    part_a_id: str
    part_b_id: str
    recipe_a: dict[str, float]  # kg per 50 kg batch
    recipe_b: dict[str, float]
    part_tests: tuple[TestProperty, ...]
    kit_tests: tuple[TestProperty, ...]
    weight: int


def _sheet_tests(nom, tol, t_sd, h_mean, h_lo, h_hi, z_mean, z_sd, z_max, d_mean, d_sd, d_min):  # noqa: ANN001, ANN202, E501
    return (
        _t("thickness", "mm", THICKNESS, "TG-01", nom, t_sd, nom - tol, nom + tol, 3),
        _t("hardness", "Shore OO", HARDNESS, "DU-01", h_mean, 2.5, h_lo, h_hi, 1),
        _t("thermal_impedance", "K·cm²/W", IMPEDANCE, "TT-01", z_mean, z_sd, None, z_max, 3),
        _t("deflection", "%", DEFLECTION, "TF-01", d_mean, d_sd, d_min, None, 1),
    )


PAD_PRODUCTS = [
    PadProduct(
        "PAD-S10",
        "Gap pad, soft grade, 1.0 mm",
        "pad_cast",
        1.0,
        0.01,
        "CMP-S10",
        "SHT-S10",
        {
            "RM-POLY": 27.63,
            "RM-XLINK": 1.0,
            "RM-CAT": 0.05,
            "RM-INH": 0.02,
            "RM-PIG": 0.3,
            "RM-ALU": 60.0,
            "RM-ZNO": 11.0,
        },
        _sheet_tests(1.0, 0.10, 0.02, 40.0, 30.0, 50.0, 0.26, 0.02, 0.35, 30.0, 2.0, 20.0),
        40,
    ),
    PadProduct(
        "PAD-H20",
        "Gap pad, high-conductivity grade, 2.0 mm",
        "pad_calender",
        2.0,
        0.0025,
        "CMP-H20",
        "SHT-H20",
        {
            "RM-POLY": 22.63,
            "RM-XLINK": 1.0,
            "RM-CAT": 0.05,
            "RM-INH": 0.02,
            "RM-PIG": 0.3,
            "RM-ALU": 50.0,
            "RM-BN": 26.0,
        },
        _sheet_tests(2.0, 0.15, 0.03, 55.0, 45.0, 65.0, 0.21, 0.02, 0.30, 22.0, 1.5, 15.0),
        30,
    ),
    PadProduct(
        "PAD-T05",
        "Gap pad, thin grade, 0.5 mm",
        "pad_calender",
        0.5,
        0.0016,
        "CMP-T05",
        "SHT-T05",
        {
            "RM-POLY": 23.63,
            "RM-XLINK": 1.0,
            "RM-CAT": 0.05,
            "RM-INH": 0.02,
            "RM-PIG": 0.3,
            "RM-ALN": 55.0,
            "RM-ALU": 20.0,
        },
        _sheet_tests(0.5, 0.05, 0.01, 60.0, 50.0, 70.0, 0.14, 0.012, 0.20, 16.0, 1.2, 10.0),
        30,
    ),
]

FILLER_PRODUCTS = [
    FillerProduct(
        "FIL-K30",
        "Gap filler, 2-part kit, standard grade",
        "FPA-K30",
        "FPB-K30",
        {"RM-POLY": 14.97, "RM-CAT": 0.03, "RM-ALU": 35.0},
        {"RM-POLY": 13.98, "RM-XLINK": 1.0, "RM-INH": 0.02, "RM-ALU": 35.0},
        (_t("viscosity", "Pa·s", VISCOSITY, "RH-01", 200.0, 12.0, 150.0, 250.0, 1),),
        (
            _t("cure_time", "min", CURE_TIME, "RH-01", 45.0, 3.0, None, 60.0, 1),
            _t("thermal_impedance", "K·cm²/W", IMPEDANCE, "TT-01", 0.30, 0.02, None, 0.40, 3),
            _t("flow_rate", "g/min", FLOW, "TF-01", 22.0, 1.5, 15.0, None, 1),
        ),
        60,
    ),
    FillerProduct(
        "FIL-K50",
        "Gap filler, 2-part kit, high-conductivity grade",
        "FPA-K50",
        "FPB-K50",
        {"RM-POLY": 11.97, "RM-CAT": 0.03, "RM-ALN": 20.0, "RM-ALU": 18.0},
        {"RM-POLY": 10.98, "RM-XLINK": 1.0, "RM-INH": 0.02, "RM-ALN": 20.0, "RM-ALU": 18.0},
        (_t("viscosity", "Pa·s", VISCOSITY, "RH-01", 320.0, 18.0, 250.0, 400.0, 1),),
        (
            _t("cure_time", "min", CURE_TIME, "RH-01", 58.0, 4.0, None, 75.0, 1),
            _t("thermal_impedance", "K·cm²/W", IMPEDANCE, "TT-01", 0.20, 0.015, None, 0.28, 3),
            _t("flow_rate", "g/min", FLOW, "TF-01", 12.0, 1.0, 8.0, None, 1),
        ),
        40,
    ),
]

# Process parameters: step -> [(parameter, unit, setpoint, tolerance, noise sd, decimals)].
# Setpoints marked None are filled per product (gap = nominal thickness).
PROCESS_PARAMETERS: dict[str, list[tuple[str, str, float | None, float, float, int]]] = {
    "mix": [
        ("speed", "rpm", 60.0, 5.0, 1.0, 1),
        ("mix_time", "min", 45.0, 3.0, 0.7, 1),
        ("batch_temp", "°C", 40.0, 8.0, 1.5, 1),
    ],
    "degas": [
        ("vacuum", "mbar", 10.0, 5.0, 1.0, 1),
        ("degas_time", "min", 20.0, 2.0, 0.4, 1),
    ],
    "cast": [
        ("line_speed", "m/min", 1.5, 0.2, 0.03, 2),
        ("knife_gap", "mm", None, 0.03, 0.005, 3),
    ],
    "calender": [
        ("roll_gap", "mm", None, 0.03, 0.005, 3),
        ("roll_temp", "°C", 60.0, 5.0, 1.0, 1),
    ],
    "cure": [
        ("zone_temp", "°C", 150.0, 5.0, 1.0, 1),
        ("dwell", "min", 30.0, 2.0, 0.4, 1),
    ],
    "laminate": [
        ("nip_pressure", "bar", 3.0, 0.3, 0.05, 2),
        ("line_speed", "m/min", 5.0, 0.5, 0.1, 2),
    ],
    "convert": [("line_speed", "m/min", 5.0, 0.5, 0.1, 2)],
    "fill": [("fill_rate", "g/min", 200.0, 20.0, 4.0, 1)],
}

DEFECT_CODES = [
    (
        "D01",
        "Voids / bubbles",
        "insufficient degassing; filler moisture; entrapped air at casting",
        "thermal_impedance",
    ),
    (
        "D02",
        "Filler agglomerates",
        "mixer wear; wrong addition order; filler lot with off-spec particle size",
        "thermal_impedance; flow_rate",
    ),
    (
        "D03",
        "Under-cure / tacky",
        "oven temperature low; inhibitor overdose; catalyst lot activity low",
        "hardness; cure_time",
    ),
    ("D04", "Over-hard", "over-cure; crosslinker overdose", "hardness"),
    ("D05", "Thickness out of tolerance", "calender gap drift; casting speed", "thickness"),
    (
        "D06",
        "Thermal impedance high",
        "voids (D01); agglomerates (D02); low filler loading",
        "thermal_impedance",
    ),
    ("D07", "Oil bleed", "under-cure; base polymer lot", "hardness"),
    ("D08", "Liner delamination", "lamination pressure; liner lot", "release_force"),
    ("D09", "Contamination", "cleaning between batches; raw-material lot", "visual"),
]

# Density used to turn compound mass into sheet area (kg per m² per mm of thickness).
SHEET_KG_PER_M2_MM = 3.0
SHEET_YIELD = 0.95
PART_YIELD = 0.90
KIT_KG_PER_PCS = 0.30
