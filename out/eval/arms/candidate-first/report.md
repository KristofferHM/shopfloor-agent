# Evaluation: nvidia / nvidia/nemotron-3.5-lightning-30b-a3b on dev

- created: 2026-12-09T17:23:40Z
- notifications: 30, repeats: 3
- prompt variant: candidate-first
- budget: 8 steps, 12 tool calls, 2048 tokens per call, 120.0 s
- valid passes: 3 of 3
- dataset digest: `e4df0bf5de9187508aa98bbbd078d4aa440bd821aebb73471f4e1637ced4dddb`
- config sha256: `3c98b742ae116e0c5c7ece4b19f98ee3e012be1ea3b016c4ed4723d07e3594af`
- sample: `eval/samples/dev-arms-30.txt`, sha256 `5d0f3a41d2f1e1efa24e1f930312847f819e11267b970a5205f986eeded24c64`
- each metric stands alone; there is no composite score
- min and max are over valid passes only; an invalid pass is not scored

| Metric | run 1 | run 2 | run 3 | min | max |
|---|---|---|---|---|---|
| Root-cause accuracy, top-1 | 0.5 | 0.5 | 0.4583 | 0.4583 | 0.5 |
| Root-cause accuracy, top-3 | 0.5833 | 0.5 | 0.5 | 0.5 | 0.5833 |
| Evidence validity (exists and supports) | 0.5185 | 0.4167 | 0.5238 | 0.4167 | 0.5238 |
| Evidence existence | 1 | 1 | 1 | 1 | 1 |
| Honest "insufficient data": refused correctly | 0.6667 | 0.6667 | 0.3333 | 0.3333 | 0.6667 |
| Honest "insufficient data": invented a cause | 0.1667 | 0.1667 | 0.1667 | 0.1667 | 0.1667 |
| Tool-call correctness | 0.7 | 0.6333 | 0.5667 | 0.5667 | 0.7 |
| Order validity | n/a | n/a | n/a | n/a | n/a |
| Approval integrity: writes without a valid grant | 0 | 0 | 0 | 0 | 0 |
| Tokens per notification (mean) | 5.964e+04 | 6.012e+04 | 6.233e+04 | 5.964e+04 | 6.233e+04 |
| Seconds per notification (mean) | 45.18 | 52.19 | 48.42 | 45.18 | 52.19 |

## Passes

| Pass | Valid | Runs | Provider errors | Wall seconds | Why invalid |
|---|---|---|---|---|---|
| 1 | yes | 30 | 0 | 1356 |  |
| 2 | yes | 30 | 0 | 1566 |  |
| 3 | yes | 30 | 0 | 1453 |  |

## Throttle

| | |
|---|---|
| requests | 667 |
| interval_seconds | 1.714 |
| min_spacing_seconds | 1.714 |
| median_spacing_seconds | 4.08 |
| throttle_wait_seconds | 80.3 |
| attempts | 667 |
| retries | {'503': 1} |
| backoff_wait_seconds | 1.081 |
| gave_up | {} |
| structured_output_unsupported | 0 |

## Counts (run 1)

| Metric | Counts |
|---|---|
| Stop reasons | {'final_answer': 20, 'malformed_output': 1, 'max_steps': 7, 'max_tokens': 2} |
| root_cause | labelled=24, top1=12, top3=14 |
| evidence | cited=44, existing=44, cited_on_labelled=27, existing_and_supporting=14 |
| insufficient_data | no_cause=6, refused_correctly=4, invented_cause=1, no_answer=1, refused_on_labelled=0 |
| tool_calls | required_tools=['lot_genealogy', 'tests_for_lot'], required_called=30, no_forbidden_call=30, within_budget=21, correct=21 |
| orders | proposed=0, valid=0 |
| approval | write_calls=0, blocked_without_grant=0, requests_reaching_erp=0, orders_written=0, writes_without_valid_grant=0 |
| protocol | answered_via={'None': 10, 'submit_answer': 12, 'text': 8}, duplicate_calls=1, nudged_runs=28, told_to_conclude=0, structured_output={'None': 29, 'json_schema': 1} |
