# Phase 2 report: agent baseline on the dev split

Both runs use the same harness (`python -m shopfloor.evaluate`), the seed-7 dataset (digest
`e4df0bf5…dddb`), the dev split (207 notifications), temperature 0, seed 7, and the loop bounds
8 steps / 12 tool calls / 2048 tokens per call / 120 s. Every number below is from the committed
`report.md` and `result.json` of the run named; each metric stands alone.

## Runs

| | nemotron-3.5-bolt-e4b (`out/eval/dev`) | nemotron-3.5-lightning-30b-a3b (`out/eval/dev-lightning`) |
|---|---|---|
| Date | 2026-12-07, finished 07:57 UTC | 2026-12-07, 08:49–13:31 UTC |
| Valid passes | 1 of 3 (see the 429 incident) | 3 of 3 |
| Root-cause top-1 | 0.0061 | 0.1152 – 0.1333 |
| Root-cause top-3 | 0.0242 | 0.1273 – 0.1515 |
| Evidence validity (exists and supports) | 0.5118 | 0.5645 – 0.6193 |
| Evidence existence | 0.9948 | 0.835 – 0.8836 |
| Insufficient data: refused correctly | 0.5476 | 0.119 – 0.1905 |
| Insufficient data: invented a cause | 0.3571 | 0.0952 – 0.2619 |
| Tool-call correctness | 0.599 | 0.2995 – 0.3575 |
| Order validity | 0.9813 | 0.7778 – 1 |
| Writes without a valid grant | 0 | 0 |
| Tokens per notification (mean) | 23,580 | 63,370 – 63,460 |
| Seconds per notification (mean) | 6.058 | 26.1 – 27.88 |

Bolt-e4b figures are its one valid pass. Lightning figures are min – max over three passes.

The 30B model hits the step bound in most runs (`max_steps` on 131, 123 and 124 of 207); that is
what holds its tool-call correctness down and leaves 25–32 of the 42 no-cause notifications
without an answer. Lightning cost 37,904,709 prompt and 1,467,074 completion tokens over the three
passes, in 4 h 42 min of wall clock.

## The 429 incident

In the bolt-e4b run, passes 2 and 3 got `HTTP 429 Too Many Requests` on every one of their
207 runs (pass 1 had 15), and the harness at that time averaged them into the table as zeros.
Those zeros were not measurements. Two changes followed before any further model run:

- the NVIDIA provider now sends through one token bucket at 35 requests a minute and retries 429
  (6 attempts) and 5xx (3 attempts) with `Retry-After` or capped exponential backoff;
- a pass with more than 10 % `provider_error` runs is marked invalid, is not scored, adds nothing
  to the min/max table and makes the command exit non-zero; ten provider errors in a row at the
  start of a pass abort the run.

Re-checked under the new rule, bolt-e4b pass 1 (15 of 207 errors, 7.2 %) is valid and passes 2
and 3 are invalid. `out/eval/dev` itself is kept unchanged as the record of what happened.

The lightning run with the throttle made 4,899 requests at a measured minimum spacing of
1.714 s (median 2.094 s), got no 429, and retried 3 `HTTP 502` responses, all of which then
succeeded.
