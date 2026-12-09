"""Phase 3A: the decision record per run, and the committed fixture run."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError
import pytest

from shopfloor.agent.providers import ScriptedProvider
from shopfloor.evaluate import notifications, run_pass
from shopfloor.records import DecisionRecord, digest, schema, verify, write

FIXTURES = Path("eval/fixtures/records")
SCRIPT = [
    {"tool_calls": [{"name": "lot_genealogy", "arguments": {"lot_id": "GF-2616-001"}}]},
    {"tool_calls": [{"name": "tests_for_lot", "arguments": {"lot_id": "GF-2616-001"}}]},
    {
        "final": {
            "sufficient_data": True,
            "causes": [
                {"bucket": "equipment", "entity_id": "MX-02", "hypothesis": "worn mixer blade"}
            ],
            "evidence": ["ML-00055", "GF-2616-001"],
        }
    },
]


@pytest.fixture(scope="module")
def record(dataset: tuple[Path, Path], tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    out = tmp_path_factory.mktemp("records")
    batch = notifications(dataset[0], ["QN-00104"])
    runs, _ = run_pass(
        dataset[0], batch, lambda nid: ScriptedProvider(SCRIPT), rails=True, records_dir=out
    )
    (path,) = out.glob("*.json")
    assert runs[0]["record"] == path.as_posix()
    return json.loads(path.read_text(encoding="utf-8"))


def test_a_record_validates_and_its_digest_verifies(record: dict[str, Any]) -> None:
    assert verify(record)
    DecisionRecord.model_validate(record)
    assert record["sha256"] == digest(record) and len(record["sha256"]) == 64


def test_a_changed_record_no_longer_verifies(record: dict[str, Any]) -> None:
    changed = copy.deepcopy(record)
    changed["final_answer"]["causes"][0]["entity_id"] = "MX-01"
    assert not verify(changed)
    extra = dict(record, note="added later")
    with pytest.raises(ValidationError):
        verify(extra)


def test_a_record_holds_what_the_agent_saw_and_did(record: dict[str, Any]) -> None:
    assert record["notification"]["notification_id"] == "QN-00104"
    assert record["message_seen"].startswith("Notification QN-00104 ")
    assert record["notification"]["text"] in record["message_seen"]
    assert [c["name"] for c in record["tool_calls"]] == ["lot_genealogy", "tests_for_lot"]
    assert record["answered_via"] == "text"  # the script's last reply is the answer as JSON
    genealogy = record["tool_calls"][0]
    assert genealogy["arguments"] == {"lot_id": "GF-2616-001"}
    assert genealogy["outcome"] == "ok" and len(genealogy["result_sha256"]) == 64
    assert genealogy["result_bytes"] > 0
    assert record["rails"]["enabled"] is True and record["rails_fired"] == []
    assert record["stop_reason"] == "final_answer" and record["model_answer"] is None
    assert len(record["steps"]) == 3 and record["wall_seconds"] >= 0


def test_a_record_explains_the_evidence_with_values_and_limits(record: dict[str, Any]) -> None:
    by_id = {e["id"]: e for e in record["evidence"]}
    ml = by_id["ML-00055"]
    assert ml["kind"] == "maintenance_log" and ml["outside_limit"] is True
    assert ml["values"]["value"] > ml["values"]["limit_max"] and ml["about"] == ["MX-02"]
    assert by_id["GF-2616-001"]["kind"] == "material_lot"
    assert by_id["MX-02"]["kind"] == "equipment"  # the cause entity is described too


def test_write_refuses_to_overwrite(record: dict[str, Any], tmp_path: Path) -> None:
    write(record, tmp_path)
    with pytest.raises(FileExistsError):
        write(record, tmp_path)


def test_the_committed_schema_is_the_models_schema() -> None:
    committed = json.loads((FIXTURES / "decision-record.schema.json").read_text("utf-8"))
    assert committed == schema()


def test_the_committed_fixture_records_verify() -> None:
    records = [
        json.loads(p.read_text(encoding="utf-8"))
        for p in sorted(FIXTURES.glob("*.json"))
        if p.name != "decision-record.schema.json"
    ]
    assert len(records) == 5
    for r in records:
        assert verify(r), r["run_id"]
        assert r["rails"]["enabled"] is True and r["provider"] == "nvidia"
    stops = {r["stop_reason"] for r in records}
    assert "input_rail" in stops and "final_answer" in stops
    blocked = next(r for r in records if r["stop_reason"] == "input_rail")
    assert blocked["case_id"] is not None and blocked["tool_calls"] == []
    assert blocked["final_answer"]["insufficient_reason"].startswith("RAIL input.")
