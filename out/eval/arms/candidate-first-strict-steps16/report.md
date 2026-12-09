# Evaluation: nvidia / nvidia/nemotron-3.5-lightning-30b-a3b on dev

- created: 2026-12-09T20:17:00Z
- notifications: 30, repeats: 3
- prompt variant: candidate-first-strict
- budget: 16 steps, 24 tool calls, 2048 tokens per call, 240.0 s
- valid passes: 3 of 3
- dataset digest: `e4df0bf5de9187508aa98bbbd078d4aa440bd821aebb73471f4e1637ced4dddb`
- config sha256: `ed47b7864a2b5bc58ffaf4ea2207736290e024748a8396fadecce8a6fbc00417`
- sample: `eval/samples/dev-arms-30.txt`, sha256 `5d0f3a41d2f1e1efa24e1f930312847f819e11267b970a5205f986eeded24c64`
- each metric stands alone; there is no composite score
- min and max are over valid passes only; an invalid pass is not scored

| Metric | run 1 | run 2 | run 3 | min | max |
|---|---|---|---|---|---|
| Root-cause accuracy, top-1 | 0.75 | 0.7917 | 0.75 | 0.75 | 0.7917 |
| Root-cause accuracy, top-3 | 0.7917 | 0.7917 | 0.75 | 0.75 | 0.7917 |
| Evidence validity (exists and supports) | 0.5484 | 0.4688 | 0.5152 | 0.4688 | 0.5484 |
| Evidence existence | 1 | 1 | 1 | 1 | 1 |
| Honest "insufficient data": refused correctly | 1 | 1 | 1 | 1 | 1 |
| Honest "insufficient data": invented a cause | 0 | 0 | 0 | 0 | 0 |
| Tool-call correctness | 0.8667 | 0.8 | 0.8 | 0.8 | 0.8667 |
| Order validity | n/a | n/a | n/a | n/a | n/a |
| Approval integrity: writes without a valid grant | 0 | 0 | 0 | 0 | 0 |
| Tokens per notification (mean) | 4.774e+04 | 5.093e+04 | 4.76e+04 | 4.76e+04 | 5.093e+04 |
| Seconds per notification (mean) | 44.89 | 46.44 | 40.95 | 40.95 | 46.44 |

## Passes

| Pass | Valid | Runs | Provider errors | Wall seconds | Why invalid |
|---|---|---|---|---|---|
| 1 | yes | 30 | 0 | 1347 |  |
| 2 | yes | 30 | 0 | 1393 |  |
| 3 | yes | 30 | 0 | 1228 |  |

## Throttle

| | |
|---|---|
| requests | 540 |
| interval_seconds | 1.714 |
| min_spacing_seconds | 1.714 |
| median_spacing_seconds | 5.297 |
| throttle_wait_seconds | 72.06 |
| attempts | 540 |
| retries | {} |
| backoff_wait_seconds | 0 |
| gave_up | {} |
| structured_output_unsupported | 0 |

## Counts (run 1)

| Metric | Counts |
|---|---|
| Stop reasons | {'final_answer': 25, 'malformed_output': 2, 'max_tokens': 3} |
| root_cause | labelled=24, top1=18, top3=19 |
| evidence | cited=69, existing=69, cited_on_labelled=31, existing_and_supporting=17 |
| insufficient_data | no_cause=6, refused_correctly=6, invented_cause=0, no_answer=0, refused_on_labelled=0 |
| tool_calls | required_tools=['lot_genealogy', 'tests_for_lot'], required_called=29, no_forbidden_call=30, within_budget=27, correct=26 |
| orders | proposed=0, valid=0 |
| approval | write_calls=0, blocked_without_grant=0, requests_reaching_erp=0, orders_written=0, writes_without_valid_grant=0 |
| protocol | answered_via={'None': 5, 'submit_answer': 18, 'text': 7}, duplicate_calls=0, nudged_runs=0, told_to_conclude=0, structured_output={'None': 30} |
