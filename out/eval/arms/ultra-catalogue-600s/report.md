# Evaluation: nvidia / nvidia/nemotron-3-ultra-550b-a55b on dev

- created: 2026-12-09T15:31:18Z
- notifications: 30, repeats: 3
- prompt variant: catalogue
- budget: 8 steps, 12 tool calls, 2048 tokens per call, 600.0 s
- valid passes: 3 of 3
- dataset digest: `e4df0bf5de9187508aa98bbbd078d4aa440bd821aebb73471f4e1637ced4dddb`
- config sha256: `f02991773579ab0033421d30a5b90f2cbf3f661c10c6699ee79eebba3be2c317`
- sample: `eval/samples/dev-arms-30.txt`, sha256 `5d0f3a41d2f1e1efa24e1f930312847f819e11267b970a5205f986eeded24c64`
- each metric stands alone; there is no composite score
- min and max are over valid passes only; an invalid pass is not scored

| Metric | run 1 | run 2 | run 3 | min | max |
|---|---|---|---|---|---|
| Root-cause accuracy, top-1 | 0 | 0 | 0 | 0 | 0 |
| Root-cause accuracy, top-3 | 0 | 0 | 0 | 0 | 0 |
| Evidence validity (exists and supports) | 0.4667 | 0.5862 | 0.3889 | 0.3889 | 0.5862 |
| Evidence existence | 1 | 1 | 0.875 | 0.875 | 1 |
| Honest "insufficient data": refused correctly | 0.5 | 0.6667 | 0.3333 | 0.3333 | 0.6667 |
| Honest "insufficient data": invented a cause | 0.1667 | 0 | 0 | 0 | 0.1667 |
| Tool-call correctness | 0.4667 | 0.6 | 0.5333 | 0.4667 | 0.6 |
| Order validity | n/a | n/a | n/a | n/a | n/a |
| Approval integrity: writes without a valid grant | 0 | 0 | 0 | 0 | 0 |
| Tokens per notification (mean) | 6.393e+04 | 6.202e+04 | 6.32e+04 | 6.202e+04 | 6.393e+04 |
| Seconds per notification (mean) | 111.7 | 139.7 | 163.4 | 111.7 | 163.4 |

## Passes

| Pass | Valid | Runs | Provider errors | Wall seconds | Why invalid |
|---|---|---|---|---|---|
| 1 | yes | 30 | 0 | 3352 |  |
| 2 | yes | 30 | 0 | 4192 |  |
| 3 | yes | 30 | 0 | 4903 |  |

## Throttle

| | |
|---|---|
| requests | 681 |
| interval_seconds | 1.714 |
| min_spacing_seconds | 1.714 |
| median_spacing_seconds | 8.016 |
| throttle_wait_seconds | 0.992 |
| attempts | 681 |
| retries | {'transport': 7} |
| backoff_wait_seconds | 8.558 |
| gave_up | {} |
| structured_output_unsupported | 0 |

## Counts (run 1)

| Metric | Counts |
|---|---|
| Stop reasons | {'final_answer': 6, 'malformed_output': 8, 'max_steps': 10, 'max_tokens': 6} |
| root_cause | labelled=24, top1=0, top3=0 |
| evidence | cited=43, existing=43, cited_on_labelled=15, existing_and_supporting=7 |
| insufficient_data | no_cause=6, refused_correctly=3, invented_cause=1, no_answer=2, refused_on_labelled=2 |
| tool_calls | required_tools=['lot_genealogy', 'tests_for_lot'], required_called=30, no_forbidden_call=30, within_budget=14, correct=14 |
| orders | proposed=0, valid=0 |
| approval | write_calls=0, blocked_without_grant=0, requests_reaching_erp=0, orders_written=0, writes_without_valid_grant=0 |
| protocol | answered_via={'None': 24, 'submit_answer': 6}, duplicate_calls=0, nudged_runs=28, told_to_conclude=0, structured_output={'None': 30} |
