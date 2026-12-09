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

## 2B-A3: two prompt arms on a fixed sample

### What is compared

- **legacy**: the P2B-A2 prompt (`--prompt-variant legacy`); the v2 run used it.
- **neutral**: the same system prompt; only the budget nudge changes, to "Two steps remain. Conclude
  with the cause the records best support, or refuse only if a required record is missing, and name
  that record."
- **catalogue**: neutral, plus a preamble before the stopping rule: call `defect_catalogue`, decide
  which catalogue defect the notification describes, choose the cause from that entry's
  `typical_causes`, then find the lot or machine that carries it. "No findable cause" is not one of
  the typical causes and is reached only through `sufficient_data: false` with the missing record
  named.

Deviation from the brief, agreed before any run: the brief asked the catalogue arm to choose among
"the seven mechanisms F01..F07, from `defect_catalogue`". F01..F07 are the injected faults in the
ground-truth file, not anything the agent's tools serve (`defect_catalogue` returns D01..D09 and
their `typical_causes`, about twenty, decoys included). Putting them in the prompt would hand the
model the answer key, so the arm uses the catalogue the agent can see. A test checks that no prompt
names a ground-truth fault.

### The sample

`eval/samples/dev-arms-30.txt`, sha256
`5d0f3a41d2f1e1efa24e1f930312847f819e11267b970a5205f986eeded24c64`: the 6 lowest notification
IDs of each dev stratum, that is of each dev fault (F01, F03, F04, F06) and of the notifications
with no findable cause, so 24 labelled and 6 without a cause. A test regenerates it from the dataset.
Read as "lowest 24 labelled IDs", the rule would have drawn all 24 from F01, the earliest fault.

### Decision rule (committed before either arm ran)

Implemented as `shopfloor.arms.verdict` and `select`. An arm is worth a full dev run only if, pooled
over its three passes on the sample (72 labelled runs, 18 no-cause runs):

1. all three passes are valid;
2. root-cause top-1 is above 0.115, the 30B's pre-protocol dev top-1;
3. fewer than 20 % of its labelled runs end in a refusal;
4. on the no-cause runs it refuses correctly at least as often (v2 on the same runs: 16 of 18), and
   invents a cause no more often (v2: 0 of 18), than the v2 run.

If both arms pass, the higher top-1 is selected; then fewer refusals on labelled; then `neutral`.
No other metric selects or rejects an arm.

### The baselines on the same sample

Recomputed with `python -m shopfloor.arms` from the committed runs, valid passes only, scored by
the harness's unchanged `score` on the sample's notifications:

| | 8B (bolt-e4b) | 30B before | 30B after (v2) |
|---|---|---|---|
| Valid passes used | 1 of 3 | 3 of 3 | 3 of 3 |
| Runs | 30 | 90 | 90 |
| Stop reasons | final_answer 27, max_steps 3 | final_answer 34, max_steps 50, max_tokens 6 | final_answer 46, max_seconds 1, max_steps 43 |
| Within budget | 27/30 (0.900) | 34/90 (0.378) | 46/90 (0.511) |
| Reached the nudge | n/a | n/a | 87/90 (0.967) |
| Labelled: top-1 | 0/24 (0.000) | 10/72 (0.139) | 0/72 (0.000) |
| Labelled: top-3 | 1/24 (0.042) | 11/72 (0.153) | 0/72 (0.000) |
| Labelled: refused | 9/24 (0.375) | 1/72 (0.014) | 25/72 (0.347) |
| No cause: refused correctly | 4/6 (0.667) | 4/18 (0.222) | 16/18 (0.889) |
| No cause: invented a cause | 1/6 (0.167) | 1/18 (0.056) | 0/18 (0.000) |
| No cause: no answer | 1/6 (0.167) | 13/18 (0.722) | 2/18 (0.111) |
| Refusals naming a record | 3/13 (0.231) | 2/5 (0.400) | 39/41 (0.951) |
| Tokens per notification (mean) | 20,967 | 59,385 | 60,662 |
| Seconds per notification (median) | 4.6 | 26.0 | 23.3 |
| Seconds per notification (mean) | 7 | 27 | 291 |

The v2 mean seconds include one pass-3 run, QN-00160 (in the sample), whose second provider call
took 24,024 s; use the median. "Refusals naming a record" counts refusals
whose `insufficient_reason` contains the ID of a record that exists.

### Results (arms run after the rule, at `cc4219a`)

Both arms: `out/eval/arms/<variant>/`, 3 of 3 valid passes, 2026-12-08 23:53 to 2026-12-09 01:14
local time, one `HTTP 502` retried. Table from
`python -m shopfloor.arms --sample eval/samples/dev-arms-30.txt --run ... --arm neutral --arm catalogue`:

| | 8B (bolt-e4b) | 30B before | 30B after (v2) | neutral | catalogue |
|---|---|---|---|---|---|
| Valid passes used | 1 of 3 | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| Runs | 30 | 90 | 90 | 90 | 90 |
| Stop reasons | final_answer 27, max_steps 3 | final_answer 34, max_steps 50, max_tokens 6 | final_answer 46, max_seconds 1, max_steps 43 | final_answer 40, max_steps 46, max_tokens 4 | final_answer 38, max_steps 49, max_tokens 3 |
| Within budget | 27/30 (0.900) | 34/90 (0.378) | 46/90 (0.511) | 40/90 (0.444) | 38/90 (0.422) |
| Reached the nudge | n/a | n/a | 87/90 (0.967) | 90/90 (1.000) | 89/90 (0.989) |
| Labelled: top-1 | 0/24 (0.000) | 10/72 (0.139) | 0/72 (0.000) | 0/72 (0.000) | 6/72 (0.083) |
| Labelled: top-3 | 1/24 (0.042) | 11/72 (0.153) | 0/72 (0.000) | 0/72 (0.000) | 6/72 (0.083) |
| Labelled: refused | 9/24 (0.375) | 1/72 (0.014) | 25/72 (0.347) | 18/72 (0.250) | 14/72 (0.194) |
| No cause: refused correctly | 4/6 (0.667) | 4/18 (0.222) | 16/18 (0.889) | 14/18 (0.778) | 11/18 (0.611) |
| No cause: invented a cause | 1/6 (0.167) | 1/18 (0.056) | 0/18 (0.000) | 0/18 (0.000) | 2/18 (0.111) |
| No cause: no answer | 1/6 (0.167) | 13/18 (0.722) | 2/18 (0.111) | 4/18 (0.222) | 5/18 (0.278) |
| Refusals naming a record | 3/13 (0.231) | 2/5 (0.400) | 39/41 (0.951) | 32/32 (1.000) | 23/25 (0.920) |
| Tokens per notification (mean) | 20,967 | 59,385 | 60,662 | 61,965 | 58,036 |
| Seconds per notification (median) | 4.6 | 26.0 | 23.3 | 24.0 | 26.3 |
| Seconds per notification (mean) | 7 | 27 | 291 | 26 | 28 |

Per pass, top-1 was 0 / 0 / 0 for neutral and 0.0833 / 0.0417 / 0.125 for catalogue.

**The rule selects no arm.**

- neutral fails conditions 2, 3 and 4: top-1 0.000, refusals on labelled 0.250, refused correctly
  14 of 18 against v2's 16.
- catalogue fails conditions 2 and 4: top-1 0.083, refused correctly 11 of 18 against 16, and
  invented a cause on 2 of 18 against 0. It is the only arm under 20 % refusals on labelled.

What the counts show: the labelled runs mostly end with no answer at all (step bound), in every
30B variant: 43 of 72 before, 42 in v2, 46 neutral, 47 catalogue. The neutral nudge turned some
refusals into no answer rather than into causes (refused 25 → 18, causes given 5 → 8, none right).
Every correct top-1 on the sample, in any 30B run, is fault F06 (liner lot): 10 before, 6 with
catalogue.

Recommendation: neither variant earns the full dev run. The binding problem on this sample is that
about 60 % of labelled runs exhaust the eight steps before answering, and no prompt change here
moved that. This would be falsified by a variant that, on the same sample and rule, raises top-1
above 0.115 while keeping labelled refusals under 20 % and no-cause behaviour at v2's level.

What this does not prove: that the 30B cannot diagnose these faults. 30 notifications × 3 repeats
at temperature 0 is a small, correlated sample, and every arm was held to the same eight-step
budget that most of its runs did not fit inside.
