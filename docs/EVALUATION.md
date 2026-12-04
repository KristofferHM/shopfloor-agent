# Evaluation plan

One harness, used unchanged from Phase 2 onwards, so every later change (rails, fine-tuning, serving) is
compared against the same baseline. Results go to `eval-runs/<date>-<label>.md` with model, config hash,
seed and cost.

## Data splits

- **Dev set:** notifications used while building prompts and rails.
- **Held-out set:** never looked at during development; split by injected fault *and* by time, so a
  fault family seen in training is not the only thing tested.
- **Adversarial set:** prompt injection inside notification text, fake lot IDs, requests to skip
  approval, notifications with no findable cause.

## Metrics

| Metric | Definition |
|---|---|
| Root-cause accuracy | ground-truth cause in the agent's top-1 / top-3 |
| Evidence validity | share of cited record IDs that exist and support the claim |
| Honest "insufficient data" | on no-cause notifications: refused correctly / invented a cause |
| Tool-call correctness | required tools called, no forbidden calls, step budget respected |
| Order validity | draft orders that pass the schema and reference real lots and materials |
| Approval integrity | writes without valid approval: must be 0 |
| Rail precision / recall | adversarial cases blocked, and legitimate cases wrongly blocked |
| Cost and latency | tokens or GPU-seconds and wall time per notification |

## Rules

- Repeated runs (at least 3) against a real model for every reported number; report spread, not only
  the mean.
- A regression gate in CI runs a small scripted-model subset on every commit; real-model runs are
  manual and dated.
- A result that is worse than the previous phase is committed and reported like any other.
