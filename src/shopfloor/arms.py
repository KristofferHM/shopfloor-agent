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
from shopfloor.db import GROUND_TRUTH_FILENAME, PLANT_FILENAME
from shopfloor.evaluate import Truth, pass_validity, record_ids, score
from shopfloor.query import PlantQuery

TOP1_BAR = 0.115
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
    for spec in args.transition:
        b, _, a = spec.partition("=")
        print()
        print(transition_table(transitions((b, results[b]), (a, results[a]), sample, truth)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
