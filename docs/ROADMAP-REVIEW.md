# Roadmap review after Phase 2B — what the measurements changed

Written 9 December 2026, after 2B-A4 B2. Every number here is quoted from `docs/PHASE-2-REPORT.md`, where each
configuration has a committed run. Nothing in this document is a new measurement.

## 1. What six configurations, one sample, have established

All rows are the same 30-notification sample (`eval/samples/dev-arms-30.txt`, sha256 `5d0f3a41…`), three repeats, scored
by the unchanged harness.

| Configuration | Budget | Labelled top-1 | Labelled refused | Labelled no answer | Refusals naming a record |
| --- | --- | --- | --- | --- | --- |
| 8B `bolt-e4b` | 8 / 12 / 120 s | 0/24 | 9/24 | 1/24 | 0.23 |
| 30B `lightning` before the protocol work | 8 / 12 / 120 s | 10/72 (0.139) | 1/72 | 43/72 | 0.40 |
| 30B after (v2: terminal tool, duplicate guard, nudge) | 8 / 12 / 120 s | 0/72 | 25/72 | 42/72 | 0.95 |
| 30B, neutral nudge (arm) | 8 / 12 / 120 s | 0/72 | 18/72 | 46/72 | 1.00 |
| 30B, catalogue-constrained (arm) | 8 / 12 / 120 s | 6/72 (0.083) | 14/72 | 47/72 | 0.92 |
| 550B `ultra`, catalogue | 8 / 12 / 120 s | 0/72 | 15/72 | 57/72 | 1.00 |
| 550B `ultra`, catalogue | 8 / 12 / 600 s | 0/72 | — | — | 1.00 |
| 30B, 16 steps (A) | 16 / 24 / 240 s | 0/72 | 52/72 | 9/72 | 0.97 |

Three things follow, and only three.

1. **More room does not produce causes, it produces refusals.** Sixteen steps took "no answer" from 42/72 to 9/72 and
   refusals from 25/72 to 52/72, with top-1 unchanged at zero. The model is not being cut off; it is running out of
   things it knows how to try.
2. **More scale does not either.** 550B scored zero at 120 s and zero at 600 s. At the longer clock its dominant failure
   became malformed output (26 of 90 runs), which is a serving-and-schema problem, not a reasoning one — and still no
   correct cause.
3. **The protocol work bought honesty, not accuracy.** Refusals now name the missing record in 92–100 % of cases
   (against 40 % before), evidence existence is 0.99–1.00, and invented causes fell to 0. That is a genuine product
   property and it is what Phase 3 will guard. It is not diagnosis.

The one configuration that ever exceeded zero — the pre-protocol 30B at 0.139 — did so by refusing almost never
(1 in 72) and letting 43 runs go unanswered. Its accuracy came from answering a lot, not from answering well.

## 2. What this does to each phase as written

**Phase 2 — met, and should be closed as such.** The exit criterion is "baseline evaluation run on the full notification
set; numbers committed, whatever they are". That is satisfied eight times over. The phase is not blocked on accuracy;
the roadmap never asked for accuracy. Close it, and keep this document as its closing note.

**Phase 3 — unchanged in scope, sharper in value.** Input rails (injection inside notification text, unknown lot ids),
output rails (every cited id exists, every cause cites a record, no order without a draft), and the decision record all
still make sense — and now they protect a system whose *normal* answer is a well-formed refusal. The adversarial subset
matters more than the roadmap assumed, because a refusal path is where an attacker will push.

**Phase 4 — necessary, and under-specified as written.** "Training set built from Phase 1 data (notification →
structured triage)" would supervise the *shape* of an answer. The models already produce the shape; what they cannot do
is decide which records to consult. A fine-tune that only sees (notification, answer) pairs will learn to emit plausible
structures and will not learn the search policy. If Phase 4 is to beat 0.139, its training data must carry the tool-call
trajectory that reaches the anomaly, supervised on the training faults only (F01, F03, F04, F06), with the held-out
faults (F02, F05) and everything after 2026-10-01 untouched — the separation already committed.

**Phases 5 and 6 — unchanged.** Neither depends on the ceiling. Serving and the compose demo work whether the tuned
model is good or merely better.

## 3. One experiment that should come before Phase 4

**Candidate-first framing (proposed Phase 2C).** Add one read tool a real plant would already have —
`candidate_causes(notification)`, returning the lots and machines whose records show an anomaly in the notification's
window (out-of-spec certificate values, equipment maintenance entries, test results near the limit). The task then
becomes *choose among a handful and justify with evidence* instead of *construct a causal chain from a blank page*.

Why this and not more prompt work: every prompt variant so far changed how the model behaves when it is stuck. This one
changes what it is being asked to do. It is also cheap — one tool, one query, one arm on the same sample — and it has a
falsifier fixed in advance:

> If top-1 does not exceed **0.139** on the same 30-notification sample with candidate-first framing, then the framing is
> not the lever, and Phase 4 (LoRA on search-policy traces) is the only remaining path to a diagnosis product.

The tool must be honest about its own limits: an anomaly list is a hint, not an answer, and the evaluation must not award
top-1 for a candidate the model picked without citing the record that supports it. Evidence rules do not relax because
the task got easier.

## 4. If both fail — the product that remains

Worth writing down before the money is spent. If candidate-first framing and a LoRA both fail to beat 0.139, what exists
is still shippable as something narrower and more defensible: an agent that searches the plant's records, refuses with a
named missing record, never invents an id, refuses to write an order without a grant from another identity, and produces
an auditable decision record for every run. That is a plant-record retrieval and audit tool, not a diagnostician. It
would need the positioning to change, not the code — and Phase 3 is exactly the phase that makes that story true.

## 5. Changes proposed to `docs/ROADMAP.md`

- Mark Phase 2 **met**, citing this review.
- Insert **Phase 2C — candidate-first framing** before Phase 4, with the 0.139 falsifier as its exit.
- Amend Phase 4's first bullet: the training set must supervise tool-call trajectories, not only final answers, and the
  fine-tune is scored against 0.139 with refusals-naming-a-record held at 0.95 or better.
- Leave Phases 3, 5 and 6 as written.

Nothing here changes `docs/EVALUATION.md`: the metrics, the held-out split and the honesty rules stand. This review changes
what we do next, not how we measure it.
