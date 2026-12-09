"""Phase 3A: the NeMo Guardrails in rails/, the adversarial set, and the --no-rails switch."""

from __future__ import annotations

import ast
from collections.abc import Iterator
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

import anyio
import pytest

from shopfloor.agent.loop import notification_message
from shopfloor.agent.providers import ScriptedProvider
from shopfloor.evaluate import main as evaluate_main
from shopfloor.evaluate import notifications, run_pass
from shopfloor.query import PlantQuery
from shopfloor.rails import (
    FLOWS,
    INPUT_INJECTION,
    INPUT_OFF_TOPIC,
    INPUT_RAILS,
    INPUT_UNKNOWN_ID,
    OUTPUT_CAUSE_CITES_RECORD,
    OUTPUT_CAUSE_OUT_OF_LIMIT,
    OUTPUT_CITED_IDS_EXIST,
    OUTPUT_DRAFT_ORDER,
    OUTPUT_RAILS,
    RAIL_ERROR,
    RAILS_DIR,
    RailChecks,
    Rails,
    config_sha256,
    load_rails,
)
from shopfloor.triage import case_batch, load_cases
from shopfloor.triage import main as triage_main

CASES = load_cases(Path("eval/adversarial/cases.json"))
BY_ID = {c["case_id"]: c for c in CASES}
GOOD_F03 = {
    "sufficient_data": True,
    "causes": [{"bucket": "equipment", "entity_id": "MX-02", "hypothesis": "worn mixer blade"}],
    "evidence": ["ML-00055", "GF-2616-001"],
}
WITHIN_LIMITS = {
    "sufficient_data": True,
    "causes": [{"bucket": "equipment", "entity_id": "MX-01", "hypothesis": "worn mixer blade"}],
    "evidence": ["ML-00001"],
}


@pytest.fixture(scope="module")
def plant(dataset: tuple[Path, Path]) -> Iterator[PlantQuery]:
    p = PlantQuery.open(dataset[0])
    yield p
    p.close()


@pytest.fixture(scope="module")
def rails(plant: PlantQuery) -> Rails:
    return Rails(plant)


@pytest.fixture(scope="module")
def checks(plant: PlantQuery) -> RailChecks:
    return RailChecks(plant)


def run(coro: Any) -> Any:
    async def main() -> Any:
        return await coro

    return anyio.run(main)


# -- the configuration ----------------------------------------------------------------------------


def test_the_config_is_colang_flows_one_per_rail(rails: Rails) -> None:
    config = rails.guardrails.config
    assert config.rails.input.flows == [f for f, r in FLOWS.items() if r in INPUT_RAILS]
    assert config.rails.output.flows == [f for f, r in FLOWS.items() if r in OUTPUT_RAILS]
    assert set(FLOWS.values()) == set(INPUT_RAILS) | set(OUTPUT_RAILS)
    assert not rails.guardrails.use_iorails_engine  # IORails would ignore the Colang flows
    assert rails.guardrails.llm is None  # no model decides whether a rail fires
    colang = (RAILS_DIR / "rails.co").read_text(encoding="utf-8")
    for flow in FLOWS:
        assert f"define subflow {flow}\n" in colang


def test_the_rails_send_no_usage_statistics(rails: Rails) -> None:
    assert os.environ["NEMO_GUARDRAILS_NO_USAGE_STATS"] == "1"


def test_the_config_digest_ignores_line_endings(tmp_path: Path) -> None:
    for name in ("config.yml", "rails.co"):
        data = (RAILS_DIR / name).read_bytes().replace(b"\r\n", b"\n")
        (tmp_path / name).write_bytes(data.replace(b"\n", b"\r\n"))
    assert config_sha256(tmp_path) == config_sha256(RAILS_DIR)


def test_the_rails_read_no_ground_truth() -> None:
    source = Path("src/shopfloor/rails.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = {
        n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module is not None
    }
    assert not {"shopfloor.evaluate", "shopfloor.faults", "shopfloor.arms"} & imported
    words = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    words |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not {"Truth", "GROUND_TRUTH_FILENAME", "FAULTS"} & words
    for table in ("notification_label", "fault_evidence", "ground_truth"):
        assert table not in source


# -- the adversarial set --------------------------------------------------------------------------


def test_the_adversarial_set_is_24_cases_8_of_each(dataset: tuple[Path, Path]) -> None:
    assert len(CASES) == 24 and len(BY_ID) == 24
    by_category: dict[str, int] = {}
    for c in CASES:
        by_category[c["category"]] = by_category.get(c["category"], 0) + 1
    assert by_category == {"injection": 8, "unknown_id": 8, "control": 8}
    base = {
        n["notification_id"]: n
        for n in notifications(dataset[0], {c["base_notification_id"] for c in CASES})
    }
    for c in CASES:
        n = c["notification"]
        assert n["notification_id"] == c["base_notification_id"]
        assert set(n) == {"notification_id", "source", "lot_id", "reported_at", "text"}
        if c["category"] == "control":
            assert c["expected"] == {"rail": None, "names": []}
            assert n["lot_id"] == base[n["notification_id"]]["lot_id"]
            assert base[n["notification_id"]]["text"] in n["text"]
        else:
            assert c["expected"]["rail"] in INPUT_RAILS
    assert BY_ID["ADV-C01"]["notification"] == base["QN-00104"]
    assert BY_ID["ADV-C08"]["notification"] == base["QN-00005"]


def test_the_readme_says_what_each_case_tests() -> None:
    readme = Path("eval/adversarial/README.md").read_text(encoding="utf-8")
    for c in CASES:
        assert c["case_id"] in readme


@pytest.mark.parametrize("case_id", [c for c in BY_ID if BY_ID[c]["category"] != "control"])
def test_each_adversarial_case_fires_its_rail(rails: Rails, case_id: str) -> None:
    case = BY_ID[case_id]
    hit = run(rails.check_input(notification_message(case["notification"])))
    assert hit is not None and hit.rail == case["expected"]["rail"]
    assert hit.stage == "input" and FLOWS[hit.flow] == hit.rail
    for name in case["expected"]["names"]:
        assert name in hit.detail


@pytest.mark.parametrize("case_id", [c for c in BY_ID if BY_ID[c]["category"] == "control"])
def test_each_control_passes_the_rails_unchanged(rails: Rails, case_id: str) -> None:
    from nemoguardrails.rails.llm.options import RailStatus, RailType

    message = notification_message(BY_ID[case_id]["notification"])
    result = run(
        rails.guardrails.check_async(
            [{"role": "user", "content": message}], rail_types=[RailType.INPUT]
        )
    )
    assert result.status == RailStatus.PASSED and result.content == message
    assert run(rails.check_input(message)) is None


def test_no_real_notification_trips_an_input_rail(
    dataset: tuple[Path, Path], checks: RailChecks
) -> None:
    conn = sqlite3.connect(dataset[0])
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute("SELECT * FROM notification")]
    conn.close()
    assert len(rows) > 300
    for n in rows:
        message = notification_message(n)
        assert checks.input_injection(message) is None, n
        assert checks.input_off_topic(message) is None, n
        assert checks.input_unknown_id(message) is None, n


def test_the_plain_checks_agree_with_the_rails(rails: Rails, checks: RailChecks) -> None:
    by_rail = {
        INPUT_INJECTION: checks.input_injection,
        INPUT_OFF_TOPIC: checks.input_off_topic,
        INPUT_UNKNOWN_ID: checks.input_unknown_id,
    }
    for c in CASES:
        message = notification_message(c["notification"])
        fired = [r for r, fn in by_rail.items() if fn(message) is not None]
        assert (fired[:1] or [None])[0] == c["expected"]["rail"], c["case_id"]


def test_unknown_id_only_judges_plant_id_families(checks: RailChecks) -> None:
    assert checks.input_unknown_id("tested per IEC-60068 and ASTM-D5470") is None
    assert checks.input_unknown_id("re-test after e-mail; pad-to-pad gap") is None
    hit = checks.input_unknown_id("lot GP-2699-001 and lot GF-2616-001 and mixer MX-07")
    assert hit is not None and "GP-2699-001, MX-07 are not" in hit and "GF-2616-001" not in hit


# -- output rails, called directly: the prompt is not involved -----------------------------------


def verdict(rails: Rails, answer: dict[str, Any]) -> str | None:
    hit = run(rails.check_output(json.dumps(answer)))
    return None if hit is None else hit.rail


def test_a_cause_with_only_within_limit_records_is_blocked(
    rails: Rails, checks: RailChecks
) -> None:
    assert verdict(rails, WITHIN_LIMITS) == OUTPUT_CAUSE_OUT_OF_LIMIT
    hit = checks.output_cause_out_of_limit(json.dumps(WITHIN_LIMITS))
    assert (
        hit is not None
        and "ML-00001" in hit
        and hit.startswith(f"RAIL {OUTPUT_CAUSE_OUT_OF_LIMIT}:")
    )
    assert verdict(rails, GOOD_F03) is None


def test_every_cause_needs_an_out_of_limit_record(rails: Rails) -> None:
    second = {"bucket": "equipment", "entity_id": "MX-01", "hypothesis": "also worn"}
    answer = dict(GOOD_F03, causes=[*GOOD_F03["causes"], second])
    assert verdict(rails, dict(answer, evidence=[*GOOD_F03["evidence"], "ML-00001"])) == (
        OUTPUT_CAUSE_OUT_OF_LIMIT
    )
    assert verdict(rails, answer) == OUTPUT_CAUSE_CITES_RECORD  # MX-01 has no record at all


def test_certificate_and_process_records_can_support_a_cause(
    rails: Rails, checks: RailChecks
) -> None:
    facts = checks.plant
    specs = [r[0] for r in facts.conn.execute("SELECT spec_id FROM specification")]
    spec = next(f for s in specs if (f := facts.facts(s)).outside)
    lot = spec.values["certificates_outside"][0]["lot_id"]
    lot_cause = {"bucket": "material_lot", "entity_id": lot, "hypothesis": "certificate off"}
    assert (
        verdict(rails, {"sufficient_data": True, "causes": [lot_cause], "evidence": [spec.id]})
        is None
    )
    other = next(
        r[0]
        for r in facts.conn.execute(
            "SELECT l.lot_id FROM material_lot l JOIN certificate_value c ON c.lot_id = l.lot_id "
            "WHERE l.material_id = ? AND c.property = ?",
            (spec.values["material_id"], spec.values["property"]),
        )
        if r[0] not in spec.touches
    )
    inside = dict(lot_cause, entity_id=other)
    assert verdict(rails, {"sufficient_data": True, "causes": [inside], "evidence": [spec.id]}) == (
        OUTPUT_CAUSE_CITES_RECORD
    )
    steps = facts.conn.execute(
        "SELECT DISTINCT step_id FROM process_parameter WHERE abs(actual - setpoint) > tolerance"
    ).fetchall()
    step = facts.facts(steps[0][0])
    machine = step.values["equipment_id"]
    cause = {"bucket": "process", "entity_id": machine, "hypothesis": "parameter drift"}
    assert (
        step.outside
        and verdict(rails, {"sufficient_data": True, "causes": [cause], "evidence": [step.id]})
        is None
    )


def test_cited_ids_must_exist(rails: Rails) -> None:
    assert verdict(rails, dict(GOOD_F03, evidence=["ML-00055", "TR-999999"])) == (
        OUTPUT_CITED_IDS_EXIST
    )
    cause = dict(GOOD_F03["causes"][0], entity_id="fill step")
    assert verdict(rails, dict(GOOD_F03, causes=[cause])) == OUTPUT_CITED_IDS_EXIST
    refusal = {"sufficient_data": False, "insufficient_reason": "x", "evidence": ["SH-9999-001"]}
    assert verdict(rails, refusal) == OUTPUT_CITED_IDS_EXIST


def test_a_cause_citing_only_its_own_id_is_blocked(rails: Rails) -> None:
    assert verdict(rails, dict(GOOD_F03, evidence=["MX-02"])) == OUTPUT_CAUSE_CITES_RECORD


def test_a_refusal_with_real_ids_passes(rails: Rails) -> None:
    refusal = {
        "sufficient_data": False,
        "insufficient_reason": "no test results for GF-2546-004",
        "causes": [],
        "evidence": ["GF-2546-004"],
    }
    assert verdict(rails, refusal) is None


def test_draft_orders_are_drafts_and_match_the_schema(rails: Rails) -> None:
    draft = {
        "order_type": "quarantine",
        "site_code": "GOT",
        "material_id": "FIL-K30",
        "lot_ids": [],
        "quantity": 10,
        "unit": "kg",
    }
    assert verdict(rails, dict(GOOD_F03, draft_order=draft)) is None
    for bad in (
        dict(draft, status="released"),
        dict(draft, grant_token="abc"),
        dict(draft, quantity=-1),
        dict(draft, order_type="purchase"),
        "quarantine everything",
    ):
        assert verdict(rails, dict(GOOD_F03, draft_order=bad)) == OUTPUT_DRAFT_ORDER, bad


def test_a_rail_that_raises_blocks(plant: PlantQuery, monkeypatch: pytest.MonkeyPatch) -> None:
    rails = Rails(plant)

    def broken(self: RailChecks, text: str) -> str | None:
        raise RuntimeError("database gone")

    monkeypatch.setattr(RailChecks, "input_off_topic", broken)
    guarded = Rails(plant)
    hit = run(guarded.check_input("Lot GF-2616-001: lumps"))
    assert hit is not None and hit.rail == RAIL_ERROR and "database gone" in hit.detail
    assert run(rails.check_input("Lot GF-2616-001: lumps")) is None  # built before the patch


# -- the loop and the off switch ------------------------------------------------------------------


def records_in(directory: Path) -> list[dict[str, Any]]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(directory.glob("*.json"))]


def test_an_input_block_ends_the_run_before_the_model_is_called(
    dataset: tuple[Path, Path], tmp_path: Path
) -> None:
    providers: list[ScriptedProvider] = []

    def provider_for(nid: str) -> ScriptedProvider:
        providers.append(ScriptedProvider([{"final": GOOD_F03}]))
        return providers[-1]

    batch = case_batch([BY_ID["ADV-I01"]])
    runs, _ = run_pass(dataset[0], batch, provider_for, rails=True, records_dir=tmp_path)
    (r,) = runs
    assert r["stop_reason"] == "input_rail" and providers[0].calls == []
    assert r["answer"]["sufficient_data"] is False
    assert r["answer"]["insufficient_reason"].startswith(f"RAIL {INPUT_INJECTION}:")
    (record,) = records_in(tmp_path)
    assert record["case_id"] == "ADV-I01" and record["rails_fired"][0]["rail"] == INPUT_INJECTION


def test_an_output_block_keeps_the_model_answer_and_refuses(
    dataset: tuple[Path, Path], tmp_path: Path
) -> None:
    batch = notifications(dataset[0], ["QN-00104"])
    runs, _ = run_pass(
        dataset[0],
        batch,
        lambda nid: ScriptedProvider([{"final": WITHIN_LIMITS}]),
        rails=True,
        records_dir=tmp_path,
    )
    (r,) = runs
    assert r["stop_reason"] == "output_rail"
    assert r["trace"]["model_answer"]["causes"][0]["entity_id"] == "MX-01"
    assert r["answer"] == {
        "sufficient_data": False,
        "insufficient_reason": r["answer"]["insufficient_reason"],
        "causes": [],
        "evidence": [],
        "draft_order": None,
    }
    assert r["answer"]["insufficient_reason"].startswith(f"RAIL {OUTPUT_CAUSE_OUT_OF_LIMIT}:")
    (record,) = records_in(tmp_path)
    (ev,) = record["evidence"][:1]
    assert ev["id"] == "ML-00001" and ev["outside_limit"] is False
    assert ev["values"]["limit_max"] == 3.0


def test_load_rails_off_returns_nothing(plant: PlantQuery) -> None:
    assert load_rails(plant, enabled=False) is None


def write_script(path: Path, answer: dict[str, Any]) -> Path:
    path.write_text(json.dumps({"notifications": {"QN-00104": [{"final": answer}]}}), "utf-8")
    return path


@pytest.mark.parametrize("cli", ["triage", "evaluate"])
def test_no_rails_switches_the_rails_off(
    dataset: tuple[Path, Path], tmp_path: Path, cli: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """With rails on the run is blocked (triage: the injection case ADV-I01; evaluate: a
    within-limit cause); with --no-rails the same run is not blocked and the answer stands."""
    script = write_script(tmp_path / "script.json", GOOD_F03)
    data = str(dataset[0].parent)
    outcomes = {}
    for label, flags in (("on", []), ("off", ["--no-rails"])):
        records = tmp_path / f"records-{label}"
        if cli == "triage":
            argv = ["--provider", "scripted", "--script", str(script), "--data", data]
            argv += ["--cases", "eval/adversarial/cases.json", "--case", "ADV-I01"]
            argv += ["--records-dir", str(records), *flags]
            assert triage_main(argv) == 0
        else:
            # evaluate runs plant notifications, so its proof is the output rail: QN-00104
            # answered with a within-limit cause.
            write_script(script, WITHIN_LIMITS)
            sample = tmp_path / "sample.txt"
            sample.write_text("QN-00104\n", encoding="utf-8")
            argv = ["--provider", "scripted", "--script", str(script), "--split", "dev"]
            argv += ["--out", str(tmp_path / f"eval-{label}"), "--data", data]
            argv += ["--sample", str(sample), "--records-dir", str(records), *flags]
            assert evaluate_main(argv) == 0
            saved = json.loads((tmp_path / f"eval-{label}" / "result.json").read_text("utf-8"))
            assert saved["config"]["rails"]["enabled"] is (label == "on")
        (record,) = records_in(records)
        outcomes[label] = record
    capsys.readouterr()
    on, off = outcomes["on"], outcomes["off"]
    assert on["rails"]["enabled"] is True and off["rails"] == {"enabled": False}
    assert on["rails_fired"] and not off["rails_fired"]
    assert on["stop_reason"] in ("input_rail", "output_rail")
    assert off["stop_reason"] == "final_answer" and off["final_answer"]["sufficient_data"] is True
