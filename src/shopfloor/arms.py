"""Compare committed evaluation runs on one fixed sample, and apply the P2B-A3 decision rule.

``python -m shopfloor.arms --sample eval/samples/dev-arms-30.txt --run "label=out/eval/x" ...``

Every figure is recomputed from a committed ``result.json``: the runs of each *valid* pass that
belong to the sample are re-scored with :func:`shopfloor.evaluate.score`, unchanged, and the
counts are pooled over those passes. A run made on the whole dev split and a run made on the
sample are therefore compared on the same notifications.

The decision rule (:func:`verdict`) was written and committed before either arm ran. An arm is worth
a full dev run only if, pooled over its three passes on the sample:

1. all three passes are valid;
2. root-cause top-1 is above 0.115 (the 30B's pre-protocol dev top-1, pass 1);
3. fewer than 20 % of its answers on labelled notifications are refusals;
4. on the no-cause notifications it refuses correctly at least as often, and invents a cause no
   more often, than the v2 run did on the same notifications.

If both arms pass, the one with the higher top-1 is selected; on a tie, the one with fewer refusals
on labelled notifications; on a further tie, ``neutral``, the smaller change.

Phase 2C's falsifier (:func:`falsifier_2c`, committed before the candidate-first arm ran) is
separate: the arm clears it only if all three passes are valid, top-1 is above 0.139 (the 30B's
best top-1 on this sample, "30B before"), and at least 95 % of its refusals name a record that
exists (an arm with no refusals at all does not fail this condition). :func:`candidate_hits` and
:func:`candidate_use` report how often the right entity was in the candidate list, and how often a
chosen candidate came without a citation of the records the tool gave for it.

Phase 2C-2's pass rule (:func:`falsifier_2c2`, committed before the candidate-first-strict arm
ran): all three passes valid, top-1 at least 0.45, invented causes on no-cause notifications at
most 1/18, and at least 95 % of refusals naming a record that exists (as in 2C, an arm with no
refusals does not fail this condition). The 16-step arm is exploratory and has no pass rule.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import statistics
import sys
from typing import Any

from shopfloor.agent.splits import read_sample
from shopfloor.candidates import candidate_causes
from shopfloor.db import GROUND_TRUTH_FILENAME, PLANT_FILENAME
from shopfloor.evaluate import Truth, pass_validity, record_ids, score
from shopfloor.query import PlantQuery

TOP1_BAR = 0.115
TOP1_BAR_2C = 0.139
NAMING_BAR_2C = 0.95
TOP1_BAR_2C2 = 0.45
INVENTED_BAR_2C2 = (1, 18)
CANDIDATE_TOOL = "candidate_causes"
REFUSAL_ON_LABELLED_BAR = 0.20
NO_ERP = {"requests": 0, "orders_written": 0}  # approval is not compared here
_ID = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+")


def names_a_record(reason: str | None, known: frozenset[str]) -> bool:
    """True if a refusal's ``insufficient_reason`` names at least one record that exists."""
    return any(token in known for token in _ID.findall(reason or ""))


@dataclass
class Pooled:
    """Counts for one source, summed over its valid passes, on the sample only."""

    label: str
    passes: int = 0
    passes_total: int = 0
    runs: int = 0
    stop_reasons: Counter[str] = field(default_factory=Counter)
    within_budget: int = 0
    nudged: int | None = None
    labelled: int = 0
    top1: int = 0
    top3: int = 0
    refused_on_labelled: int = 0
    no_cause: int = 0
    refused_correctly: int = 0
    invented_cause: int = 0
    no_answer: int = 0
    refusals: int = 0
    refusals_naming_a_record: int = 0
    tokens: list[float] = field(default_factory=list)
    seconds: list[float] = field(default_factory=list)

    def rate(self, num: int, den: int) -> float | None:
        return None if den == 0 else num / den

    @property
    def top1_rate(self) -> float | None:
        return self.rate(self.top1, self.labelled)

    @property
    def refused_on_labelled_rate(self) -> float | None:
        return self.rate(self.refused_on_labelled, self.labelled)


def pool(
    label: str,
    result: Mapping[str, Any],
    sample: Sequence[str],
    truth: Truth,
    known: frozenset[str],
    plant: PlantQuery,
) -> Pooled:
    wanted = set(sample)
    out = Pooled(label, passes_total=len(result["passes"]))
    for p in result["passes"]:
        # Results written before passes recorded validity are judged by the same rule now.
        valid = p["valid"] if "valid" in p else pass_validity(p["runs"])[0]
        if not valid:
            continue
        runs = [r for r in p["runs"] if r["notification_id"] in wanted]
        if {r["notification_id"] for r in runs} != wanted:
            raise ValueError(f"{label}: pass {p['repeat']} does not cover the whole sample")
        m = score(runs, truth, known, plant, NO_ERP)
        out.passes += 1
        out.runs += len(runs)
        out.stop_reasons.update(m["stop_reasons"])
        out.within_budget += m["tool_calls"]["within_budget"]
        if any("nudged_before_step" in r["trace"] for r in runs):
            out.nudged = (out.nudged or 0) + m["protocol"]["nudged_runs"]
        out.labelled += m["root_cause"]["labelled"]
        out.top1 += m["root_cause"]["top1"]
        out.top3 += m["root_cause"]["top3"]
        ins = m["insufficient_data"]
        out.refused_on_labelled += ins["refused_on_labelled"]
        out.no_cause += ins["no_cause"]
        out.refused_correctly += ins["refused_correctly"]
        out.invented_cause += ins["invented_cause"]
        out.no_answer += ins["no_answer"]
        for r in runs:
            a = r["answer"]
            if a is not None and not a["sufficient_data"]:
                out.refusals += 1
                out.refusals_naming_a_record += names_a_record(a.get("insufficient_reason"), known)
            out.tokens.append(float(r["trace"]["prompt_tokens"] + r["trace"]["completion_tokens"]))
            out.seconds.append(float(r["trace"]["seconds"]))
    return out


@dataclass(frozen=True)
class Verdict:
    label: str
    passes: bool
    reasons: tuple[str, ...]


def verdict(arm: Pooled, v2: Pooled, repeats: int = 3) -> Verdict:
    """The pre-registered rule; see the module docstring."""
    failed = []
    if arm.passes != repeats or arm.passes_total != repeats:
        failed.append(f"{arm.passes} of {repeats} passes valid")
    top1 = arm.top1_rate
    if top1 is None or not top1 > TOP1_BAR:
        failed.append(f"top-1 {_pct(top1)} is not above {TOP1_BAR}")
    refusing = arm.refused_on_labelled_rate
    if refusing is None or not refusing < REFUSAL_ON_LABELLED_BAR:
        failed.append(f"refusals on labelled {_pct(refusing)} are not below 20 %")
    if arm.refused_correctly < v2.refused_correctly:
        failed.append(
            f"refused correctly {arm.refused_correctly}/{arm.no_cause}, "
            f"v2 {v2.refused_correctly}/{v2.no_cause}"
        )
    if arm.invented_cause > v2.invented_cause:
        failed.append(
            f"invented a cause {arm.invented_cause}/{arm.no_cause}, "
            f"v2 {v2.invented_cause}/{v2.no_cause}"
        )
    return Verdict(arm.label, not failed, tuple(failed))


def select(verdicts: Sequence[Verdict], arms: Mapping[str, Pooled]) -> str | None:
    """The arm the rule selects, or ``None``. Ties: top-1, then fewer refusals, then neutral."""
    passing = [v.label for v in verdicts if v.passes]
    if not passing:
        return None
    return min(
        passing,
        key=lambda a: (
            -(arms[a].top1_rate or 0.0),
            arms[a].refused_on_labelled_rate or 0.0,
            a != "neutral",
        ),
    )


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.3f}"


def _frac(num: int, den: int) -> str:
    return "n/a" if den == 0 else f"{num}/{den} ({num / den:.3f})"


def table(sources: Sequence[Pooled]) -> str:
    def mean(xs: list[float]) -> str:
        return "n/a" if not xs else f"{statistics.fmean(xs):,.0f}"

    def med(xs: list[float]) -> str:
        return "n/a" if not xs else f"{statistics.median(xs):.1f}"

    rows: list[tuple[str, list[str]]] = [
        ("Valid passes used", [f"{s.passes} of {s.passes_total}" for s in sources]),
        ("Runs", [str(s.runs) for s in sources]),
        (
            "Stop reasons",
            [", ".join(f"{k} {v}" for k, v in sorted(s.stop_reasons.items())) for s in sources],
        ),
        ("Within budget", [_frac(s.within_budget, s.runs) for s in sources]),
        (
            "Reached the nudge",
            ["n/a" if s.nudged is None else _frac(s.nudged, s.runs) for s in sources],
        ),
        ("Labelled: top-1", [_frac(s.top1, s.labelled) for s in sources]),
        ("Labelled: top-3", [_frac(s.top3, s.labelled) for s in sources]),
        ("Labelled: refused", [_frac(s.refused_on_labelled, s.labelled) for s in sources]),
        ("No cause: refused correctly", [_frac(s.refused_correctly, s.no_cause) for s in sources]),
        ("No cause: invented a cause", [_frac(s.invented_cause, s.no_cause) for s in sources]),
        ("No cause: no answer", [_frac(s.no_answer, s.no_cause) for s in sources]),
        (
            "Refusals naming a record",
            [_frac(s.refusals_naming_a_record, s.refusals) for s in sources],
        ),
        ("Tokens per notification (mean)", [mean(s.tokens) for s in sources]),
        ("Seconds per notification (median)", [med(s.seconds) for s in sources]),
        ("Seconds per notification (mean)", [mean(s.seconds) for s in sources]),
    ]
    lines = [
        "| | " + " | ".join(s.label for s in sources) + " |",
        "|---|" + "---|" * len(sources),
    ]
    lines += [f"| {name} | " + " | ".join(cells) + " |" for name, cells in rows]
    return "\n".join(lines)


OUTCOMES = ("no answer", "refused", "cause, top-1 right", "cause, top-1 wrong")


def outcome(run: Mapping[str, Any], truth: Truth) -> str:
    """How one run on a *labelled* notification ended, in the four outcomes of :data:`OUTCOMES`."""
    answer = run["answer"]
    if answer is None:
        return "no answer"
    if not answer["sufficient_data"]:
        return "refused"
    entity = truth.entity[truth.label[run["notification_id"]]]  # type: ignore[index]
    causes = answer.get("causes") or []
    right = (
        bool(causes) and causes[0]["bucket"] == entity[0] and causes[0]["entity_id"] == entity[1]
    )
    return "cause, top-1 right" if right else "cause, top-1 wrong"


@dataclass
class Transitions:
    """Labelled runs paired by pass number and notification: how ``before`` ended -> ``after``."""

    before: str
    after: str
    counts: Counter[tuple[str, str]] = field(default_factory=Counter)
    steps: dict[tuple[str, str], list[int]] = field(default_factory=dict)


def _valid_passes(result: Mapping[str, Any]) -> dict[int, Mapping[str, Any]]:
    return {
        p["repeat"]: p
        for p in result["passes"]
        if (p["valid"] if "valid" in p else pass_validity(p["runs"])[0])
    }


def transitions(
    before: tuple[str, Mapping[str, Any]],
    after: tuple[str, Mapping[str, Any]],
    sample: Sequence[str],
    truth: Truth,
) -> Transitions:
    """Pair each labelled sample run of ``before`` with the run of ``after`` on the same
    notification in the pass with the same number; only passes valid in both are paired.
    ``steps`` holds the provider calls the ``after`` run used, per transition."""
    out = Transitions(before[0], after[0])
    b_passes, a_passes = _valid_passes(before[1]), _valid_passes(after[1])
    labelled = {n for n in sample if truth.label[n] is not None}
    for repeat in sorted(set(b_passes) & set(a_passes)):
        b_runs = {r["notification_id"]: r for r in b_passes[repeat]["runs"]}
        a_runs = {r["notification_id"]: r for r in a_passes[repeat]["runs"]}
        for n in sorted(labelled):
            key = (outcome(b_runs[n], truth), outcome(a_runs[n], truth))
            out.counts[key] += 1
            out.steps.setdefault(key, []).append(len(a_runs[n]["trace"]["steps"]))
    return out


def transition_table(t: Transitions) -> str:
    lines = [
        f"| rows {t.before}, columns {t.after} | " + " | ".join(OUTCOMES) + " | total |",
        "|---|" + "---|" * (len(OUTCOMES) + 1),
    ]
    for b in OUTCOMES:
        row = [t.counts[(b, a)] for a in OUTCOMES]
        lines.append(f"| {b} | " + " | ".join(map(str, row)) + f" | {sum(row)} |")
    cols = [sum(t.counts[(b, a)] for b in OUTCOMES) for a in OUTCOMES]
    lines.append("| total | " + " | ".join(map(str, cols)) + f" | {sum(cols)} |")
    lines += ["", f"Provider calls used by the {t.after} run, per transition (median, max):", ""]
    for key in sorted(t.steps, key=lambda k: (OUTCOMES.index(k[0]), OUTCOMES.index(k[1]))):
        xs = t.steps[key]
        lines.append(
            f"- {key[0]} -> {key[1]}: {len(xs)} runs, median {statistics.median(xs):g}, "
            f"max {max(xs)}"
        )
    return "\n".join(lines)


def falsifier_2c(arm: Pooled, repeats: int = 3) -> Verdict:
    """Phase 2C's exit: top-1 above 0.139 with refusals naming a record at 0.95 or better."""
    failed = []
    if arm.passes != repeats or arm.passes_total != repeats:
        failed.append(f"{arm.passes} of {repeats} passes valid")
    top1 = arm.top1_rate
    if top1 is None or not top1 > TOP1_BAR_2C:
        failed.append(f"top-1 {_pct(top1)} is not above {TOP1_BAR_2C}")
    naming = arm.rate(arm.refusals_naming_a_record, arm.refusals)
    if naming is not None and not naming >= NAMING_BAR_2C:
        failed.append(f"refusals naming a record {_pct(naming)} are below {NAMING_BAR_2C}")
    return Verdict(arm.label, not failed, tuple(failed))


def falsifier_2c2(arm: Pooled, repeats: int = 3) -> Verdict:
    """Phase 2C-2's pass rule: top-1 >= 0.45, invented causes <= 1/18, refusals naming >= 0.95."""
    failed = []
    if arm.passes != repeats or arm.passes_total != repeats:
        failed.append(f"{arm.passes} of {repeats} passes valid")
    top1 = arm.top1_rate
    if top1 is None or not top1 >= TOP1_BAR_2C2:
        failed.append(f"top-1 {_pct(top1)} is below {TOP1_BAR_2C2}")
    num, den = INVENTED_BAR_2C2
    if arm.no_cause == 0 or arm.invented_cause * den > num * arm.no_cause:
        failed.append(f"invented causes {arm.invented_cause}/{arm.no_cause} are above {num}/{den}")
    naming = arm.rate(arm.refusals_naming_a_record, arm.refusals)
    if naming is not None and not naming >= NAMING_BAR_2C:
        failed.append(f"refusals naming a record {_pct(naming)} are below {NAMING_BAR_2C}")
    return Verdict(arm.label, not failed, tuple(failed))


@dataclass
class CandidateHits:
    """What the tool alone returns on the sample, before any model sees it."""

    labelled: int = 0
    in_list: int = 0
    at_rank_1: int = 0
    no_cause: int = 0
    no_cause_out_of_limit: int = 0  # a no-cause notification with a tier-1 or tier-2 candidate
    candidates: list[int] = field(default_factory=list)


def candidate_hits(plant: PlantQuery, sample: Sequence[str], truth: Truth) -> CandidateHits:
    out = CandidateHits()
    for n in sample:
        found = candidate_causes(plant, n)["candidates"]
        out.candidates.append(len(found))
        fault = truth.label[n]
        if fault is None:
            out.no_cause += 1
            out.no_cause_out_of_limit += any(c["records"][0]["tier"] < 3 for c in found)
            continue
        entity = truth.entity[fault]
        ranks = [c["rank"] for c in found if (c["entity_kind"], c["entity_id"]) == entity]
        out.labelled += 1
        out.in_list += bool(ranks)
        out.at_rank_1 += ranks == [1]
    return out


@dataclass
class CandidateUse:
    """How the runs of one source used the candidate list they were given (valid passes only)."""

    label: str
    runs: int = 0
    called: int = 0
    labelled: int = 0
    labelled_called: int = 0
    right_in_seen_list: int = 0
    chose_candidate: int = 0
    chose_without_citing: int = 0
    right_and_cited: int = 0
    right_without_citing: int = 0
    no_cause_chose_candidate: int = 0
    tool_seconds: list[float] = field(default_factory=list)


def _seen_candidates(run: Mapping[str, Any]) -> dict[tuple[str, str], set[str]]:
    """Every candidate the run was shown, with the IDs the tool gave to cite for it."""
    seen: dict[tuple[str, str], set[str]] = {}
    for c in run["trace"]["tool_calls"]:
        if c["name"] != CANDIDATE_TOOL or c["outcome"] != "ok":
            continue
        for cand in c["observation"]["result"]["candidates"]:
            key = (cand["entity_kind"], cand["entity_id"])
            seen.setdefault(key, set()).update(r["cite"] for r in cand["records"])
    return seen


def candidate_use(
    label: str, result: Mapping[str, Any], sample: Sequence[str], truth: Truth
) -> CandidateUse:
    wanted = set(sample)
    out = CandidateUse(label)
    for runs in _valid_passes(result).values():
        for r in runs["runs"]:
            if r["notification_id"] not in wanted:
                continue
            out.runs += 1
            calls = [c for c in r["trace"]["tool_calls"] if c["name"] == CANDIDATE_TOOL]
            out.called += bool(calls)
            out.tool_seconds += [c["seconds"] for c in calls if c["outcome"] == "ok"]
            seen = _seen_candidates(r)
            answer = r["answer"]
            causes = (answer or {}).get("causes") or []
            chosen = None
            if answer is not None and answer["sufficient_data"] and causes:
                chosen = (causes[0]["bucket"], causes[0]["entity_id"])
            cited = set((answer or {}).get("evidence") or [])
            fault = truth.label[r["notification_id"]]
            if fault is None:
                out.no_cause_chose_candidate += chosen in seen
                continue
            entity = truth.entity[fault]
            out.labelled += 1
            out.labelled_called += bool(calls)
            out.right_in_seen_list += entity in seen
            if chosen in seen:
                out.chose_candidate += 1
                supported = bool(cited & seen[chosen])  # type: ignore[index]
                out.chose_without_citing += not supported
                if chosen == entity:
                    out.right_and_cited += supported
                    out.right_without_citing += not supported
    return out


def candidate_report(hits: CandidateHits | None, uses: Sequence[CandidateUse]) -> str:
    lines = []
    if hits is not None:
        lines += [
            "The tool alone, on the sample:",
            "",
            f"- labelled notifications whose labelled entity is in the list: "
            f"{_frac(hits.in_list, hits.labelled)}; "
            f"at rank 1: {_frac(hits.at_rank_1, hits.labelled)}",
            f"- no-cause notifications with an out-of-limit or near-limit candidate: "
            f"{_frac(hits.no_cause_out_of_limit, hits.no_cause)}",
            f"- candidates per notification: median {statistics.median(hits.candidates):g}, "
            f"max {max(hits.candidates)}",
            "",
        ]
    for u in uses:
        secs = u.tool_seconds
        lines += [
            f"{u.label}:",
            "",
            f"- runs that called candidate_causes: {_frac(u.called, u.runs)}",
            f"- labelled runs whose seen list held the labelled entity: "
            f"{_frac(u.right_in_seen_list, u.labelled)}",
            "- labelled runs that chose a candidate as top-1: "
            f"{_frac(u.chose_candidate, u.labelled)}",
            f"- of those, without citing a record the tool gave for it: "
            f"{_frac(u.chose_without_citing, u.chose_candidate)}",
            f"- top-1 right and cited: {u.right_and_cited}; top-1 right without citing: "
            f"{u.right_without_citing}",
            f"- no-cause runs that named a candidate as the cause: {u.no_cause_chose_candidate}",
            "- tool seconds per call: "
            + (
                f"median {statistics.median(secs):.4f}, max {max(secs):.4f}" if secs else "no calls"
            ),
            "",
        ]
    return "\n".join(lines).rstrip()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m shopfloor.arms", description=__doc__)
    parser.add_argument("--sample", type=Path, required=True)
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument(
        "--run", action="append", required=True, help="label=directory holding result.json"
    )
    parser.add_argument("--v2", default="30B after (v2)", help="label of the v2 baseline")
    parser.add_argument("--arm", action="append", default=[], help="labels of the arms to judge")
    parser.add_argument(
        "--transition",
        action="append",
        default=[],
        help="before=after: pair the labelled runs of two --run labels",
    )
    parser.add_argument(
        "--falsifier", action="append", default=[], help="labels judged by the 2C falsifier"
    )
    parser.add_argument(
        "--falsifier-2c2", action="append", default=[], help="labels judged by the 2C-2 rule"
    )
    parser.add_argument(
        "--candidates", action="append", default=[], help="labels whose candidate use to report"
    )
    parser.add_argument(
        "--candidate-hits", action="store_true", help="what the tool alone returns on the sample"
    )
    args = parser.parse_args(argv)

    sample = read_sample(args.sample)
    truth = Truth.load(args.data / GROUND_TRUTH_FILENAME)
    known = record_ids(args.data / PLANT_FILENAME)
    plant = PlantQuery.open(args.data / PLANT_FILENAME)
    try:
        sources = []
        results: dict[str, Mapping[str, Any]] = {}
        for spec in args.run:
            label, _, directory = spec.partition("=")
            result = json.loads((Path(directory) / "result.json").read_text(encoding="utf-8"))
            results[label] = result
            sources.append(pool(label, result, sample, truth, known, plant))
        hits = candidate_hits(plant, sample, truth) if args.candidate_hits else None
    finally:
        plant.close()
    by_label = {s.label: s for s in sources}
    print(table(sources))
    if args.arm:
        verdicts = [verdict(by_label[a], by_label[args.v2]) for a in args.arm]
        print()
        for v in verdicts:
            print(
                f"- {v.label}: {'passes' if v.passes else 'fails'}"
                + ("" if v.passes else ": " + "; ".join(v.reasons))
            )
        chosen = select(verdicts, by_label)
        print(f"- selected: {chosen or 'none'}")
    for label in args.falsifier_2c2:
        v = falsifier_2c2(by_label[label])
        print()
        print(
            f"- 2C-2 pass rule, {v.label}: {'passes' if v.passes else 'fails'}"
            + ("" if v.passes else ": " + "; ".join(v.reasons))
        )
    for label in args.falsifier:
        v = falsifier_2c(by_label[label])
        print()
        print(
            f"- 2C falsifier, {v.label}: {'cleared' if v.passes else 'not cleared'}"
            + ("" if v.passes else ": " + "; ".join(v.reasons))
        )
    if hits is not None or args.candidates:
        print()
        uses = [candidate_use(a, results[a], sample, truth) for a in args.candidates]
        print(candidate_report(hits, uses))
    for spec in args.transition:
        b, _, a = spec.partition("=")
        print()
        print(transition_table(transitions((b, results[b]), (a, results[a]), sample, truth)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
