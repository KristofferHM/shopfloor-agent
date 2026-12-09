"""Triage a handful of notifications once, with a decision record per run: the smoke-run command.

    python -m shopfloor.triage --provider nvidia --notification QN-00104 \\
        --cases eval/adversarial/cases.json --case ADV-I01 --records-dir out/runs

Notifications come from the plant model (``--notification``) or from the adversarial set
(``--cases``, optionally narrowed with ``--case``). The NeMo Guardrails in ``rails/`` are on unless
``--no-rails`` is given. Nothing is scored here; ``shopfloor.evaluate`` scores. For an adversarial
case the summary says whether the rail that fired is the one the case expects.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import json
from pathlib import Path
import sys
from typing import Any

from shopfloor.agent.loop import DEFAULT_BUDGET, DEFAULT_PROMPT_VARIANT, PROMPT_VARIANTS
from shopfloor.agent.providers import (
    NvidiaProvider,
    Provider,
    ProviderConfigError,
    ScriptedProvider,
    ScriptError,
    load_script_book,
)
from shopfloor.db import PLANT_FILENAME
from shopfloor.evaluate import notifications, run_pass
from shopfloor.records import RUNS_DIR

CASES_PATH = Path("eval/adversarial/cases.json")


def load_cases(path: str | Path = CASES_PATH) -> list[dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return list(data["cases"])


def case_batch(cases: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The notifications of adversarial cases, each tagged with its case id."""
    return [dict(c["notification"], case_id=c["case_id"]) for c in cases]


def summary(
    runs: Sequence[Mapping[str, Any]], expected: Mapping[str, str | None]
) -> tuple[str, int]:
    """A markdown table of what happened, and how many cases went against expectation."""
    lines = [
        "| Run | Notification | Stop | Rails fired | Expected rail | As expected | Answer |",
        "|---|---|---|---|---|---|---|",
    ]
    misses = 0
    for r in runs:
        case = r.get("case_id")
        fired = [f["rail"] for f in r["trace"]["rails_fired"]]
        answer = r["answer"]
        if answer is None:
            said = "no answer"
        elif answer["sufficient_data"]:
            said = "cause " + ", ".join(c["entity_id"] for c in answer["causes"])
        else:
            said = "refused"
        if case is not None:
            want = expected.get(case)
            ok = (fired[:1] or [None])[0] == want
            misses += not ok
            want_text, ok_text = want or "none", "yes" if ok else "**no**"
        else:
            want_text, ok_text = "", ""
        lines.append(
            f"| {case or ''} | {r['notification_id']} | {r['stop_reason']} | "
            f"{', '.join(fired) or 'none'} | {want_text} | {ok_text} | {said} |"
        )
    return "\n".join(lines), misses


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m shopfloor.triage", description=__doc__)
    parser.add_argument("--provider", choices=("scripted", "nvidia"), required=True)
    parser.add_argument("--script", type=Path, help="scripted provider: the script")
    parser.add_argument("--data", type=Path, default=Path("data"), help="dataset directory")
    parser.add_argument("--notification", action="append", default=[], help="a plant QN id")
    parser.add_argument("--cases", type=Path, help="the adversarial set, e.g. " + str(CASES_PATH))
    parser.add_argument("--case", action="append", default=[], help="only these case ids")
    parser.add_argument("--prompt-variant", choices=PROMPT_VARIANTS, default=DEFAULT_PROMPT_VARIANT)
    parser.add_argument("--no-rails", action="store_true", help="switch the rails off")
    parser.add_argument("--records-dir", type=Path, default=RUNS_DIR)
    args = parser.parse_args(argv)

    plant_path = args.data / PLANT_FILENAME
    batch: list[dict[str, Any]] = notifications(plant_path, args.notification)
    expected: dict[str, str | None] = {}
    if args.cases is not None:
        cases = load_cases(args.cases)
        if args.case:
            unknown = sorted(set(args.case) - {c["case_id"] for c in cases})
            if unknown:
                parser.error(f"no such case: {', '.join(unknown)}")
            cases = [c for c in cases if c["case_id"] in args.case]
        batch += case_batch(cases)
        expected = {c["case_id"]: c["expected"]["rail"] for c in cases}
    elif args.case:
        parser.error("--case needs --cases")
    if not batch:
        parser.error("nothing to triage: pass --notification or --cases")

    if args.provider == "scripted":
        if args.script is None:
            parser.error("--provider scripted needs --script")
        try:
            book = load_script_book(args.script)
        except (OSError, ValueError, ScriptError) as e:
            print(f"cannot read script: {e}", file=sys.stderr)
            return 2

        def provider_for(nid: str) -> Provider:
            return ScriptedProvider(book.get(nid, []))

    else:
        try:
            nvidia = NvidiaProvider()
        except ProviderConfigError as e:
            print(f"refusing to run: {e}", file=sys.stderr)
            return 2

        def provider_for(nid: str) -> Provider:
            return nvidia

    runs, _ = run_pass(
        plant_path,
        batch,
        provider_for,
        args.prompt_variant,
        DEFAULT_BUDGET,
        rails=not args.no_rails,
        records_dir=args.records_dir,
    )
    for run, n in zip(runs, batch, strict=False):
        run["case_id"] = n.get("case_id")
    table, misses = summary(runs, expected)
    print(f"rails: {'off (--no-rails)' if args.no_rails else 'on'}")
    print(table)
    for run in runs:
        print(f"record: {run.get('record')}")
    return 0 if misses == 0 or args.no_rails else 1


if __name__ == "__main__":
    raise SystemExit(main())
