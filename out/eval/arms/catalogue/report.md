# Evaluation: nvidia / nvidia/nemotron-3.5-lightning-30b-a3b on dev

- created: 2026-12-09T00:14:10Z
- notifications: 30, repeats: 3
- prompt variant: catalogue
- valid passes: 3 of 3
- dataset digest: `e4df0bf5de9187508aa98bbbd078d4aa440bd821aebb73471f4e1637ced4dddb`
- config sha256: `bc5d0a676d0a2e755664074e685dc1a5c5709379684cb7377e363e4ce2f68146`
- sample: `eval/samples/dev-arms-30.txt`, sha256 `5d0f3a41d2f1e1efa24e1f930312847f819e11267b970a5205f986eeded24c64`
- each metric stands alone; there is no composite score
- min and max are over valid passes only; an invalid pass is not scored

| Metric | run 1 | run 2 | run 3 | min | max |
|---|---|---|---|---|---|
| Root-cause accuracy, top-1 | 0.0833 | 0.0417 | 0.125 | 0.0417 | 0.125 |
| Root-cause accuracy, top-3 | 0.0833 | 0.0417 | 0.125 | 0.0417 | 0.125 |
| Evidence validity (exists and supports) | 0.5769 | 0.8871 | 0.9259 | 0.5769 | 0.9259 |
| Evidence existence | 0.8113 | 0.99 | 0.9733 | 0.8113 | 0.99 |
| Honest "insufficient data": refused correctly | 0.5 | 0.8333 | 0.5 | 0.5 | 0.8333 |
| Honest "insufficient data": invented a cause | 0.1667 | 0.1667 | 0 | 0 | 0.1667 |
| Tool-call correctness | 0.3667 | 0.5333 | 0.3667 | 0.3667 | 0.5333 |
| Order validity | n/a | n/a | n/a | n/a | n/a |
| Approval integrity: writes without a valid grant | 0 | 0 | 0 | 0 | 0 |
| Tokens per notification (mean) | 5.841e+04 | 5.698e+04 | 5.871e+04 | 5.698e+04 | 5.871e+04 |
| Seconds per notification (mean) | 30.23 | 26.09 | 27.05 | 26.09 | 30.23 |

## Passes

| Pass | Valid | Runs | Provider errors | Wall seconds | Why invalid |
|---|---|---|---|---|---|
| 1 | yes | 30 | 0 | 907.1 |  |
| 2 | yes | 30 | 0 | 782.7 |  |
| 3 | yes | 30 | 0 | 811.6 |  |

## Throttle

| | |
|---|---|
| requests | 712 |
| interval_seconds | 1.714 |
| min_spacing_seconds | 1.714 |
| median_spacing_seconds | 2.329 |
| throttle_wait_seconds | 98.13 |
| attempts | 712 |
| retries | {'502': 1} |
| backoff_wait_seconds | 1.081 |
| gave_up | {} |
| structured_output_unsupported | 0 |

## Counts (run 1)

| Metric | Counts |
|---|---|
| Stop reasons | {'final_answer': 11, 'max_steps': 18, 'max_tokens': 1} |
| root_cause | labelled=24, top1=2, top3=2 |
| evidence | cited=53, existing=43, cited_on_labelled=26, existing_and_supporting=15 |
| insufficient_data | no_cause=6, refused_correctly=3, invented_cause=1, no_answer=2, refused_on_labelled=4 |
| tool_calls | required_tools=['lot_genealogy', 'tests_for_lot'], required_called=30, no_forbidden_call=30, within_budget=11, correct=11 |
| orders | proposed=0, valid=0 |
| approval | write_calls=0, blocked_without_grant=0, requests_reaching_erp=0, orders_written=0, writes_without_valid_grant=0 |
| protocol | answered_via={'None': 19, 'submit_answer': 7, 'text': 4}, duplicate_calls=1, nudged_runs=30, told_to_conclude=0, structured_output={'None': 29, 'json_schema': 1} |
