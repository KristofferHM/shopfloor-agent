# Evaluation: nvidia / nvidia/nemotron-3.5-lightning-30b-a3b on dev

- created: 2026-12-09T19:10:49Z
- notifications: 30, repeats: 3
- prompt variant: candidate-first-strict
- budget: 8 steps, 12 tool calls, 2048 tokens per call, 120.0 s
- valid passes: 3 of 3
- dataset digest: `e4df0bf5de9187508aa98bbbd078d4aa440bd821aebb73471f4e1637ced4dddb`
- config sha256: `3ca09ff3af5c708473dee5993951977c1bee57225067789c5cf1ae682b73cef4`
- sample: `eval/samples/dev-arms-30.txt`, sha256 `5d0f3a41d2f1e1efa24e1f930312847f819e11267b970a5205f986eeded24c64`
- each metric stands alone; there is no composite score
- min and max are over valid passes only; an invalid pass is not scored

| Metric | run 1 | run 2 | run 3 | min | max |
|---|---|---|---|---|---|
| Root-cause accuracy, top-1 | 0.6667 | 0.7917 | 0.5417 | 0.5417 | 0.7917 |
| Root-cause accuracy, top-3 | 0.7083 | 0.8333 | 0.5833 | 0.5833 | 0.8333 |
| Evidence validity (exists and supports) | 0.4815 | 0.4667 | 0.5769 | 0.4667 | 0.5769 |
| Evidence existence | 1 | 1 | 0.9792 | 0.9792 | 1 |
| Honest "insufficient data": refused correctly | 1 | 0.8333 | 1 | 0.8333 | 1 |
| Honest "insufficient data": invented a cause | 0 | 0 | 0 | 0 | 0 |
| Tool-call correctness | 0.7667 | 0.8333 | 0.7667 | 0.7667 | 0.8333 |
| Order validity | n/a | n/a | n/a | n/a | n/a |
| Approval integrity: writes without a valid grant | 0 | 0 | 0 | 0 | 0 |
| Tokens per notification (mean) | 4.589e+04 | 4.482e+04 | 4.43e+04 | 4.43e+04 | 4.589e+04 |
| Seconds per notification (mean) | 51.65 | 39.7 | 44.82 | 39.7 | 51.65 |

## Passes

| Pass | Valid | Runs | Provider errors | Wall seconds | Why invalid |
|---|---|---|---|---|---|
| 1 | yes | 30 | 0 | 1550 |  |
| 2 | yes | 30 | 0 | 1191 |  |
| 3 | yes | 30 | 0 | 1345 |  |

## Throttle

| | |
|---|---|
| requests | 505 |
| interval_seconds | 1.714 |
| min_spacing_seconds | 1.714 |
| median_spacing_seconds | 5.821 |
| throttle_wait_seconds | 64.49 |
| attempts | 505 |
| retries | {} |
| backoff_wait_seconds | 0 |
| gave_up | {} |
| structured_output_unsupported | 0 |

## Counts (run 1)

| Metric | Counts |
|---|---|
| Stop reasons | {'final_answer': 23, 'malformed_output': 3, 'max_steps': 1, 'max_tokens': 3} |
| root_cause | labelled=24, top1=16, top3=17 |
| evidence | cited=48, existing=48, cited_on_labelled=27, existing_and_supporting=13 |
| insufficient_data | no_cause=6, refused_correctly=6, invented_cause=0, no_answer=0, refused_on_labelled=0 |
| tool_calls | required_tools=['lot_genealogy', 'tests_for_lot'], required_called=27, no_forbidden_call=30, within_budget=26, correct=23 |
| orders | proposed=0, valid=0 |
| approval | write_calls=0, blocked_without_grant=0, requests_reaching_erp=0, orders_written=0, writes_without_valid_grant=0 |
| protocol | answered_via={'None': 7, 'submit_answer': 19, 'text': 4}, duplicate_calls=0, nudged_runs=9, told_to_conclude=0, structured_output={'None': 30} |
