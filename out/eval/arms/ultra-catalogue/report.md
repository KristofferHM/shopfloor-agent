# Evaluation: nvidia / nvidia/nemotron-3-ultra-550b-a55b on dev

- created: 2026-12-09T10:31:22Z
- notifications: 30, repeats: 3
- prompt variant: catalogue
- budget: 8 steps, 12 tool calls, 2048 tokens per call, 120.0 s
- valid passes: 3 of 3
- dataset digest: `e4df0bf5de9187508aa98bbbd078d4aa440bd821aebb73471f4e1637ced4dddb`
- config sha256: `620443ba516b14dc44ab5088db6ee21f540d6e43f27de39822b710134ff057ea`
- sample: `eval/samples/dev-arms-30.txt`, sha256 `5d0f3a41d2f1e1efa24e1f930312847f819e11267b970a5205f986eeded24c64`
- each metric stands alone; there is no composite score
- min and max are over valid passes only; an invalid pass is not scored

| Metric | run 1 | run 2 | run 3 | min | max |
|---|---|---|---|---|---|
| Root-cause accuracy, top-1 | 0 | 0 | 0 | 0 | 0 |
| Root-cause accuracy, top-3 | 0 | 0 | 0 | 0 | 0 |
| Evidence validity (exists and supports) | 0.5714 | 0.65 | 0.6 | 0.5714 | 0.65 |
| Evidence existence | 1 | 1 | 1 | 1 | 1 |
| Honest "insufficient data": refused correctly | 0.1667 | 0.1667 | 0.3333 | 0.1667 | 0.3333 |
| Honest "insufficient data": invented a cause | 0 | 0 | 0 | 0 | 0 |
| Tool-call correctness | 0.4333 | 0.3667 | 0.3667 | 0.3667 | 0.4333 |
| Order validity | n/a | n/a | n/a | n/a | n/a |
| Approval integrity: writes without a valid grant | 0 | 0 | 0 | 0 | 0 |
| Tokens per notification (mean) | 5.89e+04 | 5.971e+04 | 6.047e+04 | 5.89e+04 | 6.047e+04 |
| Seconds per notification (mean) | 92.64 | 89.47 | 102.2 | 89.47 | 102.2 |

## Passes

| Pass | Valid | Runs | Provider errors | Wall seconds | Why invalid |
|---|---|---|---|---|---|
| 1 | yes | 30 | 0 | 2779 |  |
| 2 | yes | 30 | 0 | 2684 |  |
| 3 | yes | 30 | 0 | 3065 |  |

## Throttle

| | |
|---|---|
| requests | 655 |
| interval_seconds | 1.714 |
| min_spacing_seconds | 1.714 |
| median_spacing_seconds | 6.562 |
| throttle_wait_seconds | 2.628 |
| attempts | 655 |
| retries | {} |
| backoff_wait_seconds | 0 |
| gave_up | {} |
| structured_output_unsupported | 0 |

## Counts (run 1)

| Metric | Counts |
|---|---|
| Stop reasons | {'final_answer': 6, 'malformed_output': 7, 'max_seconds': 6, 'max_steps': 4, 'max_tokens': 7} |
| root_cause | labelled=24, top1=0, top3=0 |
| evidence | cited=27, existing=27, cited_on_labelled=21, existing_and_supporting=12 |
| insufficient_data | no_cause=6, refused_correctly=1, invented_cause=0, no_answer=5, refused_on_labelled=5 |
| tool_calls | required_tools=['lot_genealogy', 'tests_for_lot'], required_called=30, no_forbidden_call=30, within_budget=13, correct=13 |
| orders | proposed=0, valid=0 |
| approval | write_calls=0, blocked_without_grant=0, requests_reaching_erp=0, orders_written=0, writes_without_valid_grant=0 |
| protocol | answered_via={'None': 24, 'submit_answer': 6}, duplicate_calls=0, nudged_runs=27, told_to_conclude=0, structured_output={'None': 30} |
