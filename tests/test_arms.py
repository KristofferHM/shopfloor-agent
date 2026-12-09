"""The P2B-A3 comparison and its pre-registered decision rule."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from shopfloor.agent.splits import read_sample
from shopfloor.arms import (
    Pooled,
    candidate_hits,
    candidate_report,
    candidate_use,
    falsifier_2c,
    falsifier_2c2,
    names_a_record,
    outcome,
    pool,
    select,
    transition_table,
    transitions,
    verdict,
)
from shopfloor.evaluate import Truth, record_ids
from shopfloor.query import PlantQuery

KNOWN = frozenset({"GP-2616-002", "SH-2616-001", "MX-02"})


def arm(label: str, **kw: Any) -> Pooled:
    base: dict[str, Any] = {
        "passes": 3,
        "passes_total": 3,
        "labelled": 72,
        "top1": 12,
        "refused_on_labelled": 10,
        "no_cause": 18,
        "refused_correctly": 16,
        "invented_cause": 0,
    }
    return Pooled(label, **(base | kw))


V2 = arm("v2", top1=0, refused_on_labelled=25, refused_correctly=16, invented_cause=0)


def test_a_refusal_names_a_record_only_if_the_record_exists() -> None:
    assert names_a_record("No test results for GP-2616-002 or its parent SH-2616-001", KNOWN)
    assert names_a_record("mixer MX-02 has no maintenance log", KNOWN)
    assert not names_a_record("no test results for GP-9999-001", KNOWN)
    assert not names_a_record("the records do not support a cause", KNOWN)
    assert not names_a_record(None, KNOWN)


def test_an_arm_that_meets_every_condition_passes() -> None:
    v = verdict(arm("neutral"), V2)
    assert v.passes and v.reasons == ()


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"top1": 8}, "top-1"),  # 8/72 = 0.111, not above 0.115
        ({"refused_on_labelled": 15}, "refusals on labelled"),  # 15/72 = 0.208
        ({"refused_correctly": 15}, "refused correctly"),
        ({"invented_cause": 1}, "invented a cause"),
        ({"passes": 2}, "passes valid"),
    ],
)
def test_each_condition_alone_fails_an_arm(change: dict[str, Any], reason: str) -> None:
    v = verdict(arm("neutral", **change), V2)
    assert not v.passes
    assert len(v.reasons) == 1 and reason in v.reasons[0]


def test_the_bars_are_strict() -> None:
    assert arm("a", top1=9).top1_rate == 0.125  # above 0.115
    assert verdict(arm("a", top1=9), V2).passes
    assert not verdict(arm("a", refused_on_labelled=0, labelled=0), V2).passes


def test_selection_prefers_top1_then_fewer_refusals_then_neutral() -> None:
    arms = {
        "neutral": arm("neutral", top1=12, refused_on_labelled=10),
        "catalogue": arm("catalogue", top1=14, refused_on_labelled=12),
    }
    verdicts = [verdict(a, V2) for a in arms.values()]
    assert select(verdicts, arms) == "catalogue"
    arms["catalogue"] = arm("catalogue", top1=12, refused_on_labelled=9)
    assert select([verdict(a, V2) for a in arms.values()], arms) == "catalogue"
    arms["catalogue"] = arm("catalogue", top1=12, refused_on_labelled=10)
    assert select([verdict(a, V2) for a in arms.values()], arms) == "neutral"
    arms["neutral"] = arm("neutral", top1=1)
    arms["catalogue"] = arm("catalogue", top1=1)
    assert select([verdict(a, V2) for a in arms.values()], arms) is None


def test_pool_rescoring_matches_the_harness_on_the_sample(dataset: tuple[Path, Path]) -> None:
    plant_path, gt_path = dataset
    truth = Truth.load(gt_path)
    known = record_ids(plant_path)
    sample = ["QN-00001", "QN-00016"]
    no_cause, labelled = sample
    answer_none = {"sufficient_data": False, "insufficient_reason": "nothing", "causes": []}

    def run(nid: str, answer: Any, stop: str = "final_answer") -> dict[str, Any]:
        trace = {"tool_calls": [], "prompt_tokens": 10, "completion_tokens": 2, "seconds": 1.0}
        return {"notification_id": nid, "stop_reason": stop, "answer": answer, "trace": trace}

    passes = [
        {
            "repeat": i,
            "valid": True,
            "runs": [run(no_cause, answer_none), run(labelled, None, "max_steps")],
        }
        for i in (1, 2)
    ] + [{"repeat": 3, "valid": False, "runs": []}]
    plant = PlantQuery.open(plant_path)
    try:
        p = pool("x", {"passes": passes}, sample, truth, known, plant)
    finally:
        plant.close()
    assert (p.passes, p.passes_total, p.runs) == (2, 3, 4)
    assert (p.no_cause, p.refused_correctly, p.labelled, p.top1) == (2, 2, 2, 0)
    assert (p.refusals, p.refusals_naming_a_record) == (2, 0)
    assert p.stop_reasons == {"final_answer": 2, "max_steps": 2} and p.within_budget == 2
    assert p.nudged is None


def test_transitions_pair_runs_by_pass_and_notification(dataset: tuple[Path, Path]) -> None:
    truth = Truth.load(dataset[1])
    labelled = sorted(n for n, f in truth.label.items() if f is not None)[:2]
    no_cause = next(n for n, f in truth.label.items() if f is None)
    sample = [*labelled, no_cause]
    entity = truth.entity[truth.label[labelled[0]]]  # type: ignore[index]
    right = {
        "sufficient_data": True,
        "causes": [{"bucket": entity[0], "entity_id": entity[1], "hypothesis": "h"}],
    }
    wrong = {
        "sufficient_data": True,
        "causes": [{"bucket": "equipment", "entity_id": "XX-99", "hypothesis": "h"}],
    }
    refusal = {"sufficient_data": False, "causes": []}

    def run(nid: str, answer: Any, steps: int) -> dict[str, Any]:
        return {"notification_id": nid, "answer": answer, "trace": {"steps": [{}] * steps}}

    def result(passes: list[tuple[int, bool, list[dict[str, Any]]]]) -> dict[str, Any]:
        return {"passes": [{"repeat": r, "valid": v, "runs": runs} for r, v, runs in passes]}

    before = result(
        [
            (
                1,
                True,
                [run(labelled[0], None, 8), run(labelled[1], None, 8), run(no_cause, None, 8)],
            ),
            (
                2,
                True,
                [run(labelled[0], refusal, 3), run(labelled[1], None, 8), run(no_cause, None, 8)],
            ),
            (3, False, []),
        ]
    )
    after = result(
        [
            (
                1,
                True,
                [run(labelled[0], right, 12), run(labelled[1], wrong, 15), run(no_cause, None, 2)],
            ),
            (
                2,
                True,
                [run(labelled[0], refusal, 4), run(labelled[1], None, 16), run(no_cause, None, 2)],
            ),
            (
                3,
                True,
                [run(labelled[0], right, 5), run(labelled[1], right, 5), run(no_cause, None, 2)],
            ),
        ]
    )
    t = transitions(("v2", before), ("A", after), sample, truth)
    assert sum(t.counts.values()) == 4  # pass 3 is invalid in v2; no-cause runs are not paired
    assert t.counts[("no answer", "cause, top-1 right")] == 1
    assert t.counts[("no answer", "cause, top-1 wrong")] == 1
    assert t.counts[("no answer", "no answer")] == 1
    assert t.counts[("refused", "refused")] == 1
    assert t.steps[("no answer", "cause, top-1 wrong")] == [15]
    assert outcome(run(labelled[0], wrong, 1), truth) == "cause, top-1 wrong"
    table = transition_table(t)
    assert "| no answer | 1 | 0 | 1 | 1 | 3 |" in table
    assert "no answer -> cause, top-1 wrong: 1 runs, median 15, max 15" in table


# -- Phase 2C -------------------------------------------------------------------------------------


def test_the_2c_falsifier_needs_top1_above_0_139_and_named_refusals() -> None:
    clears = arm("cf", top1=11, refusals=20, refusals_naming_a_record=19)  # 0.153, 0.95
    assert falsifier_2c(clears).passes
    assert not falsifier_2c(arm("cf", top1=10)).passes  # 10/72 = 0.1389 is the bar, not above it
    v = falsifier_2c(arm("cf", top1=11, refusals=20, refusals_naming_a_record=18))
    assert not v.passes and "refusals naming a record 0.900" in v.reasons[0]
    assert falsifier_2c(arm("cf", top1=11, refusals=0)).passes  # no refusal to name anything
    assert not falsifier_2c(arm("cf", top1=30, passes=2)).passes


def test_the_2c2_rule_needs_top1_invention_and_named_refusals() -> None:
    passes = arm("s", top1=33, invented_cause=1, refusals=20, refusals_naming_a_record=19)
    assert passes.top1_rate == 33 / 72 and passes.no_cause == 18
    assert falsifier_2c2(passes).passes  # 0.458, 1/18, 0.95
    assert not falsifier_2c2(arm("s", top1=32, invented_cause=0)).passes  # 0.444 < 0.45
    v = falsifier_2c2(arm("s", top1=35, invented_cause=2))
    assert not v.passes and v.reasons == ("invented causes 2/18 are above 1/18",)
    v = falsifier_2c2(arm("s", top1=35, refusals=10, refusals_naming_a_record=9))
    assert not v.passes and "refusals naming a record 0.900" in v.reasons[0]
    assert not falsifier_2c2(arm("s", top1=40, passes=2)).passes
    # the committed candidate-first arm (35/72, 3/18, 9/10) fails it on two counts
    v = falsifier_2c2(arm("cf", top1=35, invented_cause=3, refusals=10, refusals_naming_a_record=9))
    assert len(v.reasons) == 2


def test_candidate_hits_on_the_committed_sample(dataset: tuple[Path, Path]) -> None:
    truth = Truth.load(dataset[1])
    sample = read_sample(Path("eval/samples/dev-arms-30.txt"))
    plant = PlantQuery.open(dataset[0])
    try:
        hits = candidate_hits(plant, sample, truth)
    finally:
        plant.close()
    assert (hits.labelled, hits.no_cause) == (24, 6)
    assert hits.in_list >= hits.at_rank_1
    assert max(hits.candidates) <= 8


def test_candidate_use_counts_a_choice_without_its_records(dataset: tuple[Path, Path]) -> None:
    truth = Truth.load(dataset[1])
    labelled = sorted(n for n, f in truth.label.items() if f is not None)[:2]
    no_cause = sorted(n for n, f in truth.label.items() if f is None)[0]
    entity = truth.entity[truth.label[labelled[0]]]  # type: ignore[index]
    listed = {
        "candidates": [
            {"entity_kind": entity[0], "entity_id": entity[1], "records": [{"cite": "SPEC-1"}]},
            {"entity_kind": "equipment", "entity_id": "MX-01", "records": [{"cite": "ML-1"}]},
        ]
    }
    call = {
        "name": "candidate_causes",
        "outcome": "ok",
        "seconds": 0.01,
        "observation": {"ok": True, "result": listed},
    }

    def answer(e: tuple[str, str], cites: list[str]) -> dict[str, Any]:
        cause = {"bucket": e[0], "entity_id": e[1], "hypothesis": "h"}
        return {"sufficient_data": True, "causes": [cause], "evidence": cites}

    def run(nid: str, a: Any, calls: list[dict[str, Any]]) -> dict[str, Any]:
        return {"notification_id": nid, "answer": a, "trace": {"tool_calls": calls}}

    runs = [
        run(labelled[0], answer(entity, ["SPEC-1"]), [call]),  # right, cited
        run(labelled[1], answer(entity, ["GP-1"]), [call]),  # a candidate, not its record
        run(no_cause, answer(("equipment", "MX-01"), []), [call]),  # guessed from the list
    ]
    result = {"passes": [{"repeat": 1, "valid": True, "runs": runs}]}
    u = candidate_use("cf", result, [*labelled, no_cause], truth)
    assert (u.runs, u.called, u.labelled, u.right_in_seen_list) == (3, 3, 2, 2)
    assert (u.chose_candidate, u.chose_without_citing) == (2, 1)
    assert (u.right_and_cited, u.no_cause_chose_candidate) == (1, 1)
    assert u.tool_seconds == [0.01, 0.01, 0.01]
    report = candidate_report(None, [u])
    assert "of those, without citing a record the tool gave for it: 1/2 (0.500)" in report
