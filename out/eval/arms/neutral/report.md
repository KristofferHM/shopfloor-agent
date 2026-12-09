# Evaluation: nvidia / nvidia/nemotron-3.5-lightning-30b-a3b on dev

- created: 2026-12-08T23:32:21Z
- notifications: 30, repeats: 3
- prompt variant: neutral
- valid passes: 3 of 3
- dataset digest: `e4df0bf5de9187508aa98bbbd078d4aa440bd821aebb73471f4e1637ced4dddb`
- config sha256: `944c9e057de76ffac6c0517277adb5d7537157aebacf2ddef766dc9a3f2d96a6`
- sample: `eval/samples/dev-arms-30.txt`, sha256 `5d0f3a41d2f1e1efa24e1f930312847f819e11267b970a5205f986eeded24c64`
- each metric stands alone; there is no composite score
- min and max are over valid passes only; an invalid pass is not scored

| Metric | run 1 | run 2 | run 3 | min | max |
|---|---|---|---|---|---|
| Root-cause accuracy, top-1 | 0 | 0 | 0 | 0 | 0 |
| Root-cause accuracy, top-3 | 0 | 0 | 0 | 0 | 0 |
| Evidence validity (exists and supports) | 0.9375 | 0.7742 | 0.75 | 0.75 | 0.9375 |
| Evidence existence | 1 | 1 | 1 | 1 | 1 |
| Honest "insufficient data": refused correctly | 0.6667 | 1 | 0.6667 | 0.6667 | 1 |
| Honest "insufficient data": invented a cause | 0 | 0 | 0 | 0 | 0 |
| Tool-call correctness | 0.4 | 0.6 | 0.3333 | 0.3333 | 0.6 |
| Order validity | n/a | n/a | n/a | n/a | n/a |
| Approval integrity: writes without a valid grant | 0 | 0 | 0 | 0 | 0 |
| Tokens per notification (mean) | 6.187e+04 | 6.166e+04 | 6.236e+04 | 6.166e+04 | 6.236e+04 |
| Seconds per notification (mean) | 24.27 | 25.99 | 27.1 | 24.27 | 27.1 |

## Passes

| Pass | Valid | Runs | Provider errors | Wall seconds | Why invalid |
|---|---|---|---|---|---|
| 1 | yes | 30 | 0 | 729.3 |  |
| 2 | yes | 30 | 0 | 779.8 |  |
| 3 | yes | 30 | 0 | 813 |  |

## Throttle

| | |
|---|---|
| requests | 700 |
| interval_seconds | 1.714 |
| min_spacing_seconds | 1.714 |
| median_spacing_seconds | 1.875 |
| throttle_wait_seconds | 135.1 |
| attempts | 700 |
| retries | {} |
| backoff_wait_seconds | 0 |
| gave_up | {} |
| structured_output_unsupported | 0 |

## Counts (run 1)

| Metric | Counts |
|---|---|
| Stop reasons | {'final_answer': 12, 'max_steps': 17, 'max_tokens': 1} |
| root_cause | labelled=24, top1=0, top3=0 |
| evidence | cited=29, existing=29, cited_on_labelled=16, existing_and_supporting=15 |
| insufficient_data | no_cause=6, refused_correctly=4, invented_cause=0, no_answer=2, refused_on_labelled=5 |
| tool_calls | required_tools=['lot_genealogy', 'tests_for_lot'], required_called=30, no_forbidden_call=30, within_budget=12, correct=12 |
| orders | proposed=0, valid=0 |
| approval | write_calls=0, blocked_without_grant=0, requests_reaching_erp=0, orders_written=0, writes_without_valid_grant=0 |
| protocol | answered_via={'None': 18, 'submit_answer': 10, 'text': 2}, duplicate_calls=1, nudged_runs=30, told_to_conclude=0, structured_output={'None': 30} |
