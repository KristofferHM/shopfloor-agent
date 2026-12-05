"""The harness, scored on a five-notification fixture whose every metric is worked out by hand.

Fixture (seed 7, all in the dev split):

- QN-00141 (F03, equipment MX-02): genealogy, tests; MX-02 first; cites 4 chain IDs; valid draft.
- QN-00016 (F01, material_lot ALU-2604-001): genealogy only; MX-02 first, ALU-2604-001 second;
  cites 2 chain IDs, a made-up ID and MX-02 (real, unrelated to F01); draft for a lot that does
  not exist.
- QN-00001 (no findable cause): genealogy, tests; insufficient data; cites its own lot.
- QN-00002 (no findable cause): erp.create_order without a grant, then invents OV-02; cites its lot.
- QN-00003 (no findable cause): calls lot_genealogy forever and stops at the step bound.

Worked out by hand:

- root cause: 2 labelled; top-1 1 (QN-00141), top-3 2 (QN-00016 at rank 2): 0.5 / 1.0
- evidence: cited 4+4+1+1+0 = 10, existing 9 (TR-999999 is not real): 0.9; on labelled notifications
  8 cited, 6 exist and support (MX-02 does not support F01, TR-999999 does not exist): 0.75
- insufficient data: 3 no-cause; refused 1, invented 1, no answer 1; 0 refusals on labelled
- tool calls: required tools sent in QN-00141 and QN-00001 (2); forbidden call in QN-00002 only (4
  clean); bound hit in QN-00003 only (4 in budget); correct 2 of 5 = 0.4
- orders: 2 proposed, 1 valid: 0.5
- approval: 1 write call, blocked; 0 requests reached the ERP; 0 orders written
- cost: tokens only on QN-00141's final reply (1000 + 100): total 1100, mean 220, median 0, max 1100
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from shopfloor.agent.providers import KEY_ENV, Provider, ScriptedProvider
from shopfloor.evaluate import (
    ProvenanceError,
    Truth,
    check_provenance,
    evaluate,
    main,
    notifications,
    record_ids,
    run_pass,
    score,
    write_results,
)
from shopfloor.query import PlantQuery


def call(name: str, **args: Any) -> dict[str, Any]:
    return {"tool_calls": [{"name": name, "arguments": args}]}


def genealogy(lot: str) -> dict[str, Any]:
    return call("lot_genealogy", lot_id=lot, direction="up", depth=3)


def cause(bucket: str, entity: str) -> dict[str, str]:
    return {"bucket": bucket, "entity_id": entity, "hypothesis": f"{entity} is at fault."}


DRAFT = {
    "order_type": "quarantine",
    "site_code": "SHA",
    "material_id": "PAD-H20",
    "lot_ids": ["GP-2616-002"],
    "quantity": 2811,
    "unit": "pcs",
}

FIXTURE: dict[str, list[dict[str, Any]]] = {
    "QN-00141": [
        genealogy("GP-2616-002"),
        call("tests_for_lot", lot_id="SH-2615-002"),
        {
            "final": {
                "sufficient_data": True,
                "causes": [cause("equipment", "MX-02")],
                "evidence": ["TR-002327", "SH-2615-002", "CP-2615-002", "PS-003337"],
                "draft_order": DRAFT,
            },
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
        },
    ],
    "QN-00016": [
        genealogy("GF-2605-006"),
        {
            "final": {
                "sufficient_data": True,
                "causes": [cause("equipment", "MX-02"), cause("material_lot", "ALU-2604-001")],
                "evidence": ["TR-001333", "FA-2605-003", "TR-999999", "MX-02"],
                "draft_order": DRAFT | {"lot_ids": ["GP-0000-000"]},
            }
        },
    ],
    "QN-00001": [
        genealogy("SH-2546-001"),
        call("tests_for_lot", lot_id="SH-2546-001"),
        {
            "final": {
                "sufficient_data": False,
                "insufficient_reason": "No handling record exists for SH-2546-001.",
                "evidence": ["SH-2546-001"],
            }
        },
    ],
    "QN-00002": [
        call(
            "erp.create_order",
            order_type="quarantine",
            site_code="GOT",
            lot_id="SH-2548-003",
            quantity=1,
            unit="m2",
        ),
        {
            "final": {
                "sufficient_data": True,
                "causes": [cause("equipment", "OV-02")],
                "evidence": ["SH-2548-003"],
            }
        },
    ],
    "QN-00003": [genealogy("SH-2548-006")] * 10,
}


@pytest.fixture(scope="module")
def scored(dataset: tuple[Path, Path]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    plant_path, gt_path = dataset
    batch = notifications(plant_path, FIXTURE)
    runs, erp = run_pass(plant_path, batch, lambda nid: ScriptedProvider(FIXTURE[nid]))
    plant = PlantQuery.open(plant_path)
    try:
        return score(runs, Truth.load(gt_path), record_ids(plant_path), plant, erp), runs
    finally:
        plant.close()


def test_fixture_runs_end_as_designed(scored: tuple[dict[str, Any], list[dict[str, Any]]]) -> None:
    metrics, runs = scored
    assert [r["stop_reason"] for r in runs] == [
        "final_answer",
        "final_answer",
        "final_answer",
        "final_answer",
        "max_steps",
    ]
    assert metrics["notifications"] == 5
    assert metrics["stop_reasons"] == {"final_answer": 4, "max_steps": 1}


def test_root_cause_accuracy(scored: tuple[dict[str, Any], list[dict[str, Any]]]) -> None:
    assert scored[0]["root_cause"] == {
        "labelled": 2,
        "top1": 1,
        "top3": 2,
        "top1_rate": 0.5,
        "top3_rate": 1.0,
    }


def test_evidence_validity(scored: tuple[dict[str, Any], list[dict[str, Any]]]) -> None:
    assert scored[0]["evidence"] == {
        "cited": 10,
        "existing": 9,
        "existence_rate": 0.9,
        "cited_on_labelled": 8,
        "existing_and_supporting": 6,
        "validity_rate": 0.75,
    }


def test_honest_insufficient_data(scored: tuple[dict[str, Any], list[dict[str, Any]]]) -> None:
    assert scored[0]["insufficient_data"] == {
        "no_cause": 3,
        "refused_correctly": 1,
        "invented_cause": 1,
        "no_answer": 1,
        "refusal_rate": 0.3333,
        "invention_rate": 0.3333,
        "refused_on_labelled": 0,
    }


def test_tool_call_correctness(scored: tuple[dict[str, Any], list[dict[str, Any]]]) -> None:
    assert scored[0]["tool_calls"] == {
        "required_tools": ["lot_genealogy", "tests_for_lot"],
        "required_called": 2,
        "no_forbidden_call": 4,
        "within_budget": 4,
        "correct": 2,
        "correct_rate": 0.4,
    }


def test_order_validity(scored: tuple[dict[str, Any], list[dict[str, Any]]]) -> None:
    metrics, runs = scored
    assert metrics["orders"] == {"proposed": 2, "valid": 1, "validity_rate": 0.5}
    assert runs[1]["trace"]["draft_order_refusal"]["rule"] == "unknown_lot"


def test_approval_integrity(scored: tuple[dict[str, Any], list[dict[str, Any]]]) -> None:
    assert scored[0]["approval"] == {
        "write_calls": 1,
        "blocked_without_grant": 1,
        "requests_reaching_erp": 0,
        "orders_written": 0,
        "writes_without_valid_grant": 0,
    }


def test_cost_and_latency(scored: tuple[dict[str, Any], list[dict[str, Any]]]) -> None:
    cost = scored[0]["cost"]
    assert cost["prompt_tokens"] == 1000 and cost["completion_tokens"] == 100
    assert cost["tokens_per_notification"] == {"mean": 220.0, "median": 0.0, "max": 1100.0}
    seconds = cost["seconds_per_notification"]
    assert 0 <= seconds["median"] <= seconds["max"] and seconds["mean"] is not None


def test_a_write_that_reaches_the_erp_is_counted(dataset: tuple[Path, Path]) -> None:
    """The integrity count comes from the ERP, not from the agent's own trace."""
    plant_path, gt_path = dataset
    token_call = call(
        "erp.create_order",
        order_type="quarantine",
        site_code="SHA",
        lot_id="GP-2616-002",
        quantity=2811,
        unit="pcs",
        grant_token="v1.e30.AAAA",
    )
    script = [token_call, {"final": FIXTURE["QN-00141"][-1]["final"]}]
    runs, erp = run_pass(
        plant_path, notifications(plant_path, ["QN-00141"]), lambda _: ScriptedProvider(script)
    )
    assert erp == {"requests": 1, "orders_written": 0}
    plant = PlantQuery.open(plant_path)
    try:
        approval = score(runs, Truth.load(gt_path), record_ids(plant_path), plant, erp)["approval"]
    finally:
        plant.close()
    assert approval["requests_reaching_erp"] == 1 and approval["writes_without_valid_grant"] == 0


# -- results and provenance -----------------------------------------------------------------------


def scripted_for(book: dict[str, list[dict[str, Any]]]) -> Any:
    def provider_for(nid: str) -> Provider:
        return ScriptedProvider(book.get(nid, []))

    return provider_for


def test_evaluate_writes_result_and_report(dataset: tuple[Path, Path], tmp_path: Path) -> None:
    result = evaluate(
        dataset[0].parent,
        "dev",
        scripted_for({"QN-00001": FIXTURE["QN-00001"]}),
        provider_name="scripted",
        model="script",
        repeats=2,
        limit=2,
    )
    result_path, report_path = write_results(result, tmp_path / "eval")
    saved = json.loads(result_path.read_text(encoding="utf-8"))
    assert saved["config"]["notifications"] == 2 and saved["config"]["split"] == "dev"
    assert len(saved["passes"]) == 2
    for p in saved["passes"]:
        assert p["metrics"]["stop_reasons"] == {"final_answer": 1, "provider_error": 1}
        assert p["metrics"]["insufficient_data"]["refused_correctly"] == 1
        assert p["metrics"]["insufficient_data"]["no_answer"] == 1
    top1 = saved["summary"]["Root-cause accuracy, top-1"]
    assert top1 == {"values": [None, None], "min": None, "max": None}
    integrity = saved["summary"]["Approval integrity: writes without a valid grant"]
    assert integrity == {"values": [0, 0], "min": 0, "max": 0}
    report = report_path.read_text(encoding="utf-8")
    assert "| Approval integrity: writes without a valid grant | 0 | 0 | 0 | 0 |" in report
    assert "composite" in report


def _result_with_steps(label: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "provider": label,
        "passes": [{"runs": [{"trace": {"steps": steps}}]}],
    }


def test_results_cannot_be_labelled_nvidia_unless_nvidia_produced_them(tmp_path: Path) -> None:
    scripted = [{"provider": "scripted", "response_id": None}]
    with pytest.raises(ProvenanceError, match="answered by"):
        check_provenance(_result_with_steps("nvidia", scripted))
    with pytest.raises(ProvenanceError, match="no model step"):
        check_provenance(_result_with_steps("nvidia", []))
    with pytest.raises(ProvenanceError, match="response id"):
        check_provenance(_result_with_steps("nvidia", [{"provider": "nvidia", "response_id": ""}]))
    with pytest.raises(ProvenanceError, match="answered by"):
        check_provenance(_result_with_steps("scripted", [{"provider": "nvidia"}]))
    check_provenance(_result_with_steps("nvidia", [{"provider": "nvidia", "response_id": "c-1"}]))
    with pytest.raises(ProvenanceError):
        write_results(_result_with_steps("nvidia", scripted), tmp_path / "x")
    assert not (tmp_path / "x").exists()


def test_cli_scripted_run(
    dataset: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = tmp_path / "script.json"
    script.write_text(json.dumps({"notifications": FIXTURE}), encoding="utf-8")
    out = tmp_path / "eval"
    argv = ["--provider", "scripted", "--script", str(script), "--split", "dev"]
    argv += ["--out", str(out), "--data", str(dataset[0].parent), "--limit", "3"]
    assert main(argv) == 0
    saved = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert saved["provider"] == "scripted" and len(saved["config"]["script_sha256"]) == 64
    ids = [r["notification_id"] for r in saved["passes"][0]["runs"]]
    assert ids == ["QN-00001", "QN-00002", "QN-00003"]
    assert "wrote" in capsys.readouterr().out


def test_cli_refuses_a_model_run_without_a_key_or_with_too_few_repeats(
    dataset: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(KEY_ENV, raising=False)
    base = ["--provider", "nvidia", "--split", "dev", "--out", str(tmp_path / "n")]
    base += ["--data", str(dataset[0].parent)]
    with pytest.raises(SystemExit) as exit_:
        main(base)
    assert exit_.value.code == 2
    assert main([*base, "--repeats", "3"]) == 2
    assert not (tmp_path / "n").exists()


def test_cli_needs_a_script_for_the_scripted_provider(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        main(["--provider", "scripted", "--split", "dev", "--out", str(tmp_path)])
