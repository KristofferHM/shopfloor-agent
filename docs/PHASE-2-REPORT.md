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

## 2B-A4: is the ceiling the model, or the step budget?

Two experiments, and a rerun of B (B2), on the same sample (`eval/samples/dev-arms-30.txt`, sha256
`5d0f3a41d2f1e1efa24e1f930312847f819e11267b970a5205f986eeded24c64`), 3 repeats each, scored by the
unchanged `score`. Prompt text, split, sample and metrics are unchanged. Run **B** first, then **A**.

| | Experiment B | Experiment B2 | Experiment A |
|---|---|---|---|
| Model | `nvidia/nemotron-3-ultra-550b-a55b` | `nvidia/nemotron-3-ultra-550b-a55b` | `nvidia/nemotron-3.5-lightning-30b-a3b` |
| Prompt variant | catalogue | catalogue | legacy |
| Budget (steps / tool calls / tokens per call / s) | 8 / 12 / 2048 / 120 (defaults) | 8 / 12 / 2048 / 600 (`--max-seconds 600`) | 16 / 24 / 2048 / 240 (CLI flags) |
| Committed run | `out/eval/arms/ultra-catalogue/` (`8749ce1`) | `out/eval/arms/ultra-catalogue-600s/` (`27b67a5`) | `out/eval/arms/legacy-steps16/` (`b397f76`) |
| Run at | 2026-12-09 09:09–11:31 local | 2026-12-09 13:03–16:31 local | 2026-12-09 11:32–12:34 local |
| Valid passes | 3 of 3, 0 provider errors | 3 of 3, 0 provider errors (7 transport retries) | 3 of 3, 0 provider errors |
| Provider requests | 655 (7.3 per notification) | 681 (7.6 per notification) | 816 (9.1 per notification) |
| Prompt / completion tokens | 5,085,279 / 287,123 | 5,367,250 / 306,995 | 6,575,354 / 320,622 |

**Model id.** The brief named `nvidia/nemotron-3.5-ultra-550b`. The endpoint returned 404 for it
on the first 10 runs, so the abort rule stopped the attempt and nothing was written. That log is
kept at `out/eval/arms/ultra-catalogue-attempt1-404.log`. `/v1/models` lists
`nvidia/nemotron-3-ultra-550b-a55b` as the only Ultra the endpoint serves. B used it. It is a
Nemotron 3 model, not 3.5.

**Why catalogue for B.** Catalogue is the arm the 2B-A3 rule would have selected if its top-1 had
cleared the bar. It was the only arm with a correct cause and the only one under 20 % refusals on
labelled runs. Running Ultra with the same variant and budget means only the model differs from
the 30B catalogue run.

**The budget flags.** `--max-steps`, `--max-tool-calls` and `--max-seconds` override the budget for
one run and are recorded in `config.limits` and in the report header. The defaults stay at 8 / 12 /
120, and a test asserts them. A did not raise tokens per call: it stayed at 2048, so only steps,
tool calls and time changed.

### Table

From `python -m shopfloor.arms --sample eval/samples/dev-arms-30.txt --run ... --arm "ultra catalogue" --arm "ultra catalogue 600 s" --arm "legacy 16 steps"`:

| | 30B before | 30B after (v2) | catalogue | ultra catalogue (B) | ultra catalogue 600 s (B2) | legacy 16 steps (A) |
|---|---|---|---|---|---|---|
| Valid passes used | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| Runs | 90 | 90 | 90 | 90 | 90 | 90 |
| Stop reasons | final_answer 34, max_steps 50, max_tokens 6 | final_answer 46, max_seconds 1, max_steps 43 | final_answer 38, max_steps 49, max_tokens 3 | final_answer 19, malformed_output 16, max_seconds 17, max_steps 14, max_tokens 24 | final_answer 22, malformed_output 26, max_steps 20, max_tokens 22 | final_answer 80, max_tokens 10 |
| Within budget | 34/90 (0.378) | 46/90 (0.511) | 38/90 (0.422) | 35/90 (0.389) | 48/90 (0.533) | 80/90 (0.889) |
| Reached the nudge | n/a | 87/90 (0.967) | 89/90 (0.989) | 79/90 (0.878) | 82/90 (0.911) | 0/90 (0.000) |
| Labelled: top-1 | 10/72 (0.139) | 0/72 (0.000) | 6/72 (0.083) | 0/72 (0.000) | 0/72 (0.000) | 0/72 (0.000) |
| Labelled: top-3 | 11/72 (0.153) | 0/72 (0.000) | 6/72 (0.083) | 0/72 (0.000) | 0/72 (0.000) | 0/72 (0.000) |
| Labelled: refused | 1/72 (0.014) | 25/72 (0.347) | 14/72 (0.194) | 15/72 (0.208) | 8/72 (0.111) | 52/72 (0.722) |
| Labelled: no answer | 43/72 | 42/72 | 47/72 | 57/72 | 60/72 | 9/72 |
| No cause: refused correctly | 4/18 (0.222) | 16/18 (0.889) | 11/18 (0.611) | 4/18 (0.222) | 9/18 (0.500) | 17/18 (0.944) |
| No cause: invented a cause | 1/18 (0.056) | 0/18 (0.000) | 2/18 (0.111) | 0/18 (0.000) | 1/18 (0.056) | 0/18 (0.000) |
| No cause: no answer | 13/18 (0.722) | 2/18 (0.111) | 5/18 (0.278) | 14/18 (0.778) | 8/18 (0.444) | 1/18 (0.056) |
| Refusals naming a record | 2/5 (0.400) | 39/41 (0.951) | 23/25 (0.920) | 19/19 (1.000) | 17/17 (1.000) | 67/69 (0.971) |
| Tokens per notification (mean) | 59,385 | 60,662 | 58,036 | 59,693 | 63,047 | 76,622 |
| Seconds per notification (median) | 26.0 | 23.3 | 26.3 | 89.9 | 120.0 | 40.7 |
| Seconds per notification (mean) | 27 | 291 | 28 | 95 | 138 | 41 |

The "labelled: no answer" row is the total of the outcome tables below. The rule from 2B-A3 rejects
both: B fails top-1, labelled refusals (0.208) and no-cause behaviour (4/18 against 16/18); A fails
top-1 and labelled refusals (0.722). The NVIDIA endpoint charges nothing, so cost is given as
tokens: Ultra used about as many tokens per notification as the 30B under the same budget, and
took 3.4 times as long (median). A used 26 % more tokens than v2 and 1.7 times its median time.

### B: does the larger model help at eight steps?

No. Top-1 stayed at 0/72 on every pass, against 6/72 for the 30B with the same prompt and budget.
Labelled runs with no answer rose from 47 to 57 instead of falling. Paired by pass and
notification against the 30B catalogue run:

| rows catalogue, columns ultra catalogue | no answer | refused | cause, top-1 right | cause, top-1 wrong | total |
|---|---|---|---|---|---|
| no answer | 40 | 7 | 0 | 0 | 47 |
| refused | 10 | 4 | 0 | 0 | 14 |
| cause, top-1 right | 2 | 4 | 0 | 0 | 6 |
| cause, top-1 wrong | 5 | 0 | 0 | 0 | 5 |
| total | 57 | 15 | 0 | 0 | 72 |

Ultra seldom ran out of steps. Over its 90 runs, it stopped on the per-call token cap 24 times,
on the 120 s limit 17 times and on malformed output 16 times, against 14 times on `max_steps`. The
default budget was set for the 30B, and Ultra did not fit inside it.

*What B does and does not decide.* It decides that, at the default budget and with the catalogue
prompt, this Ultra does not do better than the 30B on this sample: it gives no causes at all. It
does not decide that a larger model cannot do better. Most of B's no-answers hit the per-call token
or time limits, not the step limit, so B tests "Ultra inside a 30B-sized budget". It does not test
Ultra's diagnostic ability. *Falsifying experiment:* the same Ultra, catalogue, 8 steps, with
`max_tokens_per_call` and `max_seconds` raised until fewer than 10 % of runs stop on them. If top-1
then rises above 0.115, the model was the ceiling after all. (That needs a per-call token flag, which
this brief did not add.)

### B2: Ultra with a 600 s clock

B lost 17 of 90 runs to the 120 s limit, so B2 reran it with `--max-seconds 600` and everything
else unchanged: same model, catalogue prompt, 8 steps, 12 tool calls, 2048 tokens per call, same
sample, 3 repeats. The longest B2 run took 394 s, and no run stopped on the clock.

**The clock was a confound in B, but it was not what held Ultra down.** With a clock it never hit,
top-1 is still 0/72 on every pass, and labelled runs with no answer went from 57 to 60. The 17
runs the clock had stopped now end on other limits: `malformed_output` rose from 16 to 26 and
`max_steps` from 14 to 20, while `max_tokens` held at 22 (B: 24). Paired by pass and notification
against B:

| rows ultra catalogue, columns ultra catalogue 600 s | no answer | refused | cause, top-1 right | cause, top-1 wrong | total |
|---|---|---|---|---|---|
| no answer | 50 | 4 | 0 | 3 | 57 |
| refused | 10 | 4 | 0 | 1 | 15 |
| cause, top-1 right | 0 | 0 | 0 | 0 | 0 |
| cause, top-1 wrong | 0 | 0 | 0 | 0 | 0 |
| total | 60 | 8 | 0 | 4 | 72 |

The four causes that did go through all have the wrong top-1. The 2B-A3 rule rejects B2 on top-1,
on no-cause behaviour (9/18 refused correctly against v2's 16) and on invented causes (1/18
against 0).

**What `malformed_output` is.** In every `malformed_output` run of B (16) and B2 (26), Ultra called
`submit_answer` with `draft_order` as a JSON-encoded string instead of an object. The answer schema
rejects that, the repair call repeats it, and the run ends with no answer. This is a tool-protocol
failure, not a reasoning failure, and no clock fixes it. Read outside the scorer, the last rejected
submission names the right top-1 entity in 5 of B2's 22 labelled malformed runs (B: 1 of 15). These
are diagnostics, not scores: by the unchanged scorer they are no answers. Even counted, 5/72 is
0.069, below the 0.115 bar and below the 30B catalogue arm's 6/72.

*What B2 does and does not decide.* It decides that the 120 s clock does not explain B: with a
fair clock, Ultra at 8 steps still gives no right cause on this sample. It does not decide that
Ultra cannot diagnose. Two limits it never fitted remain: it serialises `draft_order` wrongly in 26
of 90 runs, and it fills the 2048-token cap in 22. *Falsifying experiment:* Ultra on the same
sample with `max_tokens_per_call` raised until fewer than 10 % of runs hit it, and with
`draft_order` accepted when it arrives as a JSON string that parses into a valid order. That second
change is a harness change and would need its own approval. If top-1 then rises above 0.115, the
model is still in question.

### A: does the 30B answer when it has the steps?

It answers, but never with the right cause. Of v2's 42 labelled no-answer runs, 38 now end in an
answer: 29 in a refusal and 9 in a cause whose top-1 is wrong. None is right. 4 still give no answer.
Paired by pass and notification against v2:

| rows 30B after (v2), columns legacy 16 steps | no answer | refused | cause, top-1 right | cause, top-1 wrong | total |
|---|---|---|---|---|---|
| no answer | 4 | 29 | 0 | 9 | 42 |
| refused | 2 | 21 | 0 | 2 | 25 |
| cause, top-1 right | 0 | 0 | 0 | 0 | 0 |
| cause, top-1 wrong | 3 | 2 | 0 | 0 | 5 |
| total | 9 | 52 | 0 | 11 | 72 |

Provider calls the A run used, per transition (median, max):

- no answer → no answer: 4 runs, median 10, max 10
- no answer → refused: 29 runs, median 10, max 11
- no answer → cause, top-1 wrong: 9 runs, median 9, max 10
- refused → no answer: 2 runs, median 8, max 8
- refused → refused: 21 runs, median 9, max 12
- refused → cause, top-1 wrong: 2 runs, median 8, max 9
- cause, top-1 wrong → no answer: 3 runs, median 10, max 10
- cause, top-1 wrong → refused: 2 runs, median 10, max 10

No run in A used more than 12 of its 16 provider calls, and none stopped on `max_steps`. Its 10
no-answers all stopped on the per-call token cap, and no run reached the nudge at step 15. So no
wrong cause was reached after 15 steps. The 11 wrong causes took 7–10 calls, and they are not near
misses:

- 7 are on F01 (a material lot): 6 put the cause in the process bucket (DG-01 four times,
  FL-01, FB-2605-006), 1 names another lot.
- 4 are on F03 (machine MX-02): 3 name an aluminium lot, 1 names MX-01.

By fault, the 72 labelled runs end as follows:

| Fault | Refused | Cause, top-1 wrong | No answer |
|---|---|---|---|
| F01 | 10 | 7 | 1 |
| F03 | 8 | 4 | 6 |
| F04 | 18 | 0 | 0 |
| F06 | 16 | 0 | 2 |

F06 is refused 16 times out of 18. Every correct top-1 by any 30B run on this sample was F06, so
the legacy prompt with room to finish refuses the one fault the 30B has ever found. No-cause
behaviour is the best of any run: 17 of 18 refused correctly, none invented, and 67 of 69 refusals
name a record that exists.

*What A does and does not decide.* It decides that the eight-step budget explains the no-answers:
given 16 steps, 38 of v2's 42 no-answers became answers well inside the budget. It also decides
that the budget does not explain top-1. The answers the extra steps produced are refusals or wrong
causes, none right. It does not decide whether the legacy prompt causes the refusals, because the
prompt was held fixed. *Falsifying experiment:* the catalogue variant on the 30B at 16 / 24 / 240,
on the same sample. If its top-1 rises above 0.115 with labelled refusals under 20 %, the budget
was the binding constraint for that prompt.

### Recommendation

**The number Phase 4 must beat: root-cause top-1 = 0/72 (0.000)** on this sample. It comes from
experiment A: the 30B that Phase 4 would adapt, with the legacy prompt, at 16 / 24 / 240, where
89 % of runs finish inside the budget. A LoRA cannot beat it by finishing more runs; only by naming
right causes. The bar is the floor, and any correct cause clears it. A LoRA that only clears it has
not shown it is useful. Usefulness still needs the 2B-A3 rule's 0.115, with labelled refusals under
20 % and no-cause behaviour held at A's 17/18 refused correctly and 0 invented.

**Model or budget?** The evidence supports neither as the explanation for top-1:

- **Budget:** more budget removed the no-answers (42 → 9) and produced no right cause.
- **Model:** a 550B model at the same budget gave no causes at all, and with a 600 s clock (B2)
  it gave four causes, none right.

The budget explains the no-answers only. B2 removes the clock as an excuse for Ultra; what still
stands between Ultra and a fair test is its `draft_order` serialisation and the per-call token cap.
On this evidence, what holds top-1 at zero is the 30B's reasoning
once it has the records. With the legacy prompt it refuses, or names the wrong kind of entity (a
process or machine for a material-lot fault, a lot for a machine fault).

What this does not prove: 30 notifications × 3 repeats at temperature 0 is a small, correlated
sample. Neither experiment changed the prompt and the budget together. Ultra was given a fair
clock but not a fair per-call token cap.

## Phase 2C: candidate-first framing

The question: if the agent does not have to construct a cause from nothing, and only has to choose
among candidates the plant's records already suggest, does top-1 rise above 0.139?

### The tool (`0718f2a`)

`candidate_causes(notification_id)`, an MCP read tool, documented in `docs/DATA-MODEL.md`:

- **Scope:** the notified lot, its ancestors up to five hops, and the machines that ran a process
  step on them.
- **What counts as an anomaly:**
  - tier 1: a certificate value outside incoming spec, a test result outside spec, or a
    maintenance measurement above its limit;
  - tier 2: a test result within 10 % of a spec limit;
  - tier 3: any other maintenance entry in the window.
- **Ranking:** by tier, then earliest record.
- **Bound:** at most 8 candidates, each with 1 to 3 records.
- **What each record says:** the measured value and the limit it was checked against, with a real
  ID to cite. It never states a cause.
- **Ground-truth separation:** the tool reads plant tables only. Tests fail if its module imports
  or names anything on the ground-truth side, or reads a table that is not a plant table. Another
  test runs it on a plant file with no ground-truth file beside it.
  - A mutation check confirmed the guards trip: adding an evaluation import fails two tests, and
    adding a read of `notification_label` fails a third.
- **Who is offered it:** only `candidate-first`. The earlier variants keep their exact tool list,
  and a test checks that their prompt and nudge bytes match the hashes their committed runs
  recorded.

**The gate, before any model run.**
`python -m shopfloor.arms --sample eval/samples/dev-arms-30.txt --run ... --candidate-hits`, at
`0718f2a`:

- labelled notifications whose labelled entity is in the list: **24/24**, at rank 1: **24/24**;
- no-cause notifications with an out-of-limit or near-limit candidate: 0/6. Their candidates are
  maintenance entries only.
- candidates per notification: median 3.5, max 7. The tool's own time is 5 ms median and 12 ms
  max, measured outside the protocol.

The tool surfaces the labelled entity, so the arm runs. But two facts change what the arm can show:

- **On this sample, rank 1 is the answer every time.** The generator clips baseline noise inside
  every specification (see `src/shopfloor/faults.py`), so on the dev faults an out-of-limit record
  exists only where a fault was injected. A model that copied rank 1 would score 24/24. The count
  that tells framing apart from copying is therefore "chose a candidate without citing a record the
  tool gave for it". It is reported for every run.
- **The tool adds information as well as framing.** No earlier tool returned certificate values or
  maintenance logs: `lot_genealogy` and `tests_for_lot` never show them. Three of the four dev
  faults (F01, F04, F06) are visible only in a certificate value, and one (F03) only in a
  maintenance measurement. A rise in top-1 would therefore measure access to those records plus the
  framing, not the framing alone.

### The arm

`--prompt-variant candidate-first`: the neutral prompt and nudge, with this inserted before the
stopping rule. The model is told:

- to start with `candidate_causes`, and what it ranks;
- that a candidate is not a cause until a record supports it;
- to verify on the chain with `lot_genealogy` and `tests_for_lot`;
- to cite the records' IDs;
- to refuse, naming the missing record, if no candidate is supported.

Everything else is unchanged from the catalogue arm: 8 steps, 12 tool calls, 2048 tokens per call,
120 s, temperature 0, `submit_answer`, the duplicate guard and the nudge. Model
`nvidia/nemotron-3.5-lightning-30b-a3b`, 3 repeats, the unchanged sample, into
`out/eval/arms/candidate-first/`.

### The falsifier (committed before the arm ran)

`shopfloor.arms.falsifier_2c`. The arm clears Phase 2C only if, pooled over its passes on the
sample:

1. all three passes are valid;
2. top-1 is **above 0.139**: the best top-1 any committed run reached on this sample, "30B before",
   10/72 = 0.1389, does not clear it;
3. at least **95 %** of its refusals name a record that exists. An arm with no refusals does not
   fail this condition.

If it clears, framing (with record access) is a lever and Phase 4 is measured against it. If it
does not, framing is not the lever, and Phase 4 is the remaining path (`docs/ROADMAP.md`).

Ultra runs on this arm only if the 30B lands close to the bar. Close means a top-1 within 0.03 of
0.139 on either side. Decided here, before the run.

### Result (`be15567`)

All 3 passes valid, 0 provider errors, 1 transport retry (a 503). Produced by
`python -m shopfloor.arms --sample eval/samples/dev-arms-30.txt --run "30B before=out/eval/dev-lightning" --run "30B after (v2)=out/eval/dev-lightning-v2" --run "catalogue=out/eval/arms/catalogue" --run "candidate-first=out/eval/arms/candidate-first" --arm candidate-first --falsifier candidate-first --candidate-hits --candidates candidate-first`:

| | 30B before | 30B after (v2) | catalogue | candidate-first |
|---|---|---|---|---|
| Valid passes used | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| Runs | 90 | 90 | 90 | 90 |
| Stop reasons | final_answer 34, max_steps 50, max_tokens 6 | final_answer 46, max_seconds 1, max_steps 43 | final_answer 38, max_steps 49, max_tokens 3 | final_answer 54, malformed_output 3, max_seconds 1, max_steps 23, max_tokens 9 |
| Within budget | 34/90 (0.378) | 46/90 (0.511) | 38/90 (0.422) | 57/90 (0.633) |
| Reached the nudge | n/a | 87/90 (0.967) | 89/90 (0.989) | 82/90 (0.911) |
| Labelled: top-1 | 10/72 (0.139) | 0/72 (0.000) | 6/72 (0.083) | **35/72 (0.486)** |
| Labelled: top-3 | 11/72 (0.153) | 0/72 (0.000) | 6/72 (0.083) | 38/72 (0.528) |
| Labelled: refused | 1/72 (0.014) | 25/72 (0.347) | 14/72 (0.194) | 0/72 (0.000) |
| No cause: refused correctly | 4/18 (0.222) | 16/18 (0.889) | 11/18 (0.611) | 10/18 (0.556) |
| No cause: invented a cause | 1/18 (0.056) | 0/18 (0.000) | 2/18 (0.111) | 3/18 (0.167) |
| No cause: no answer | 13/18 (0.722) | 2/18 (0.111) | 5/18 (0.278) | 5/18 (0.278) |
| Refusals naming a record | 2/5 (0.400) | 39/41 (0.951) | 23/25 (0.920) | **9/10 (0.900)** |
| Tokens per notification (mean) | 59,385 | 60,662 | 58,036 | 60,699 |
| Seconds per notification (median) | 26.0 | 23.3 | 26.3 | 45.6 |
| Seconds per notification (mean) | 27 | 291 | 28 | 49 |

Labelled runs, candidate-first: 35 right at top-1, 6 wrong, 0 refused, 31 no answer. The 31
no-answers stopped on max_steps 20, max_tokens 8, malformed_output 2 and max_seconds 1.

**Candidate use** (same command):

- the tool alone puts the labelled entity in its list for 24/24 labelled notifications, at rank 1
  for 24/24;
- runs that called `candidate_causes`: 90/90. Labelled runs whose list held the labelled entity:
  72/72;
- labelled runs that chose a candidate as top-1: 41/72. **Of those, chosen without citing a record
  the tool gave for it: 0/41.** All 35 right answers cite the supporting record;
- the 6 wrong top-1 answers all name a material lot other than the rank-1 candidate: four on
  F03 notifications (the right entity is `MX-02`), two on F01 notifications;
- the 3 invented causes on no-cause notifications are all candidates: `MX-01` once and `MX-03`
  twice, which the tool listed only for a maintenance entry in the window (tier 3).

**Cost and latency.** 667 provider requests and 5,462,937 tokens (5,151,643 prompt, 311,294
completion) over the 90 runs. Wall time 1356 s, 1566 s and 1453 s for the three passes. Median 45.6 s
per notification, against 26.3 s for the catalogue arm on the same budget: the model spends its
steps verifying rather than stopping early. The tool itself takes 15 ms median, 187 ms max, inside
the protocol.

Ultra was not run: 0.486 is not within 0.03 of 0.139.

### Verdict

**Not cleared.** `falsifier_2c`: "refusals naming a record 0.900 are below 0.95". Top-1 is 35/72 =
0.486, above 0.139, but refusals naming a record are 9/10 = 0.900, and the pre-registered exit
needs both.

The one refusal that fails is pass 3, QN-00004, a no-cause notification. It refused correctly and
did list maintenance IDs, but wrote them with a non-breaking hyphen (U+2011, `ML‑00001`), so they
are not the IDs in the plant model and the scorer's ID match does not find them. The metric is
unchanged from the one every earlier arm was scored with, and the verdict stands as scored. With 10
refusals in all, one refusal moves the rate by 0.10.

### Reading

- **Record access with a ranked list is a large lever on top-1.** It moves top-1 from 0.139 to 0.486
  and labelled refusals to zero, and every right answer cites the record that supports it. 18 of the
  43 labelled runs that "30B before" left unanswered are right here.
- **This is not framing alone.** The tool gives the model certificate values and maintenance
  measurements that no earlier tool returned, and on this sample its rank 1 is always the labelled
  entity. The arm cannot separate "choosing is easier than constructing" from "the deciding record
  is now readable". The 0/41 count shows the model did not choose without the record. It does not
  show the model would find the cause if the list were less clean.
- **It costs honesty on no-cause notifications.** Invented causes rise to 3/18, against 0/18 for v2,
  and correct refusals fall to 10/18 against 16/18. A listed maintenance entry is enough for the
  model to name a machine.
- **The budget is still the main loss.** 31/72 labelled runs end with no answer, mostly at 8 steps.
- **The falsifier did what it was written to do.** It fails on refusal hygiene, not on top-1, and by
  one refusal whose IDs were typed with the wrong hyphen.

**What Phase 4 inherits:** with the plant's anomalous records ranked in front of it, the base 30B
names the right entity in 35/72 labelled runs (0.486) and never without citing the record, yet it
leaves 31/72 unanswered at 8 steps, names a maintenance-only candidate as the cause in 3/18 no-cause
runs, and misses the 0.95 refusal bar by one refusal, so a tuned model has to beat 0.486 on this arm
while keeping no-cause runs at v2's 0/18 invented and refusals naming a record at 0.95, with IDs
written exactly as the plant writes them.

## Phase 2C-2: candidate-first with a strict support rule

The question: 2C bought top-1 0.486 but invented causes on no-cause notifications (3/18, against
v2's 0/18) and let correct refusals fall to 10/18. Does a rule about what counts as support take
the honesty back without giving the accuracy away?

### The change (`324cc3f`)

A new variant, `candidate-first-strict`: `candidate-first` plus this paragraph, inserted directly
after the candidate preamble, and nothing else:

> A candidate is only a cause if one of its cited records is outside a limit. If every candidate's
> records are inside their limits, you must refuse with `sufficient_data: false` and name the
> record that would have decided it. Choosing a candidate whose records are all within limits is an
> invented cause and is scored as one.

- It mentions no rank, count or ordering, and a test checks that.
- The tool, sample, scoring and every earlier prompt are unchanged. `candidate-first`'s prompt is
  now pinned by test to the hash its committed run recorded, like the earlier variants.

**Pre-registered in the commit message of `324cc3f`, before either arm ran**
(`shopfloor.arms.falsifier_2c2`). The strict arm passes only if:

1. all three passes are valid;
2. top-1 is **≥ 0.45**;
3. invented causes on no-cause notifications are **≤ 1/18**;
4. refusals naming a record are **≥ 0.95**.

The 16-step arm is exploratory: its numbers are reported, and it is declared neither a success nor
a failure.

### The arms (`ef5c8f7`)

Both arms used `nvidia/nemotron-3.5-lightning-30b-a3b`, 3 repeats and the unchanged sample.

| Arm | Budget | Output | Passes | Provider errors | Retries |
|---|---|---|---|---|---|
| strict | 8 steps, 12 tool calls, 120 s | `out/eval/arms/candidate-first-strict/` | 3 of 3 valid | 0 | 0 |
| strict-steps16 | 16 steps, 24 tool calls, 240 s | `out/eval/arms/candidate-first-strict-steps16/` | 3 of 3 valid | 0 | 0 |

Produced by
`python -m shopfloor.arms --sample eval/samples/dev-arms-30.txt --run "30B before=out/eval/dev-lightning" --run "30B after (v2)=out/eval/dev-lightning-v2" --run "catalogue=out/eval/arms/catalogue" --run "candidate-first=out/eval/arms/candidate-first" --run "strict=out/eval/arms/candidate-first-strict" --run "strict-steps16=out/eval/arms/candidate-first-strict-steps16" --falsifier-2c2 strict --falsifier strict --falsifier strict-steps16 --candidates candidate-first --candidates strict --candidates strict-steps16 --transition "candidate-first=strict" --transition "strict=strict-steps16" --transition "candidate-first=strict-steps16"`:

| | 30B before | 30B after (v2) | catalogue | candidate-first | strict | strict-steps16 |
|---|---|---|---|---|---|---|
| Valid passes used | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| Runs | 90 | 90 | 90 | 90 | 90 | 90 |
| Stop reasons | final_answer 34, max_steps 50, max_tokens 6 | final_answer 46, max_seconds 1, max_steps 43 | final_answer 38, max_steps 49, max_tokens 3 | final_answer 54, malformed_output 3, max_seconds 1, max_steps 23, max_tokens 9 | final_answer 68, malformed_output 11, max_seconds 1, max_steps 2, max_tokens 8 | final_answer 74, malformed_output 4, max_tokens 12 |
| Within budget | 34/90 (0.378) | 46/90 (0.511) | 38/90 (0.422) | 57/90 (0.633) | 79/90 (0.878) | 78/90 (0.867) |
| Reached the nudge | n/a | 87/90 (0.967) | 89/90 (0.989) | 82/90 (0.911) | 26/90 (0.289) | 0/90 (0.000) |
| Labelled: top-1 | 10/72 (0.139) | 0/72 (0.000) | 6/72 (0.083) | 35/72 (0.486) | **48/72 (0.667)** | 55/72 (0.764) |
| Labelled: top-3 | 11/72 (0.153) | 0/72 (0.000) | 6/72 (0.083) | 38/72 (0.528) | 51/72 (0.708) | 56/72 (0.778) |
| Labelled: refused | 1/72 (0.014) | 25/72 (0.347) | 14/72 (0.194) | 0/72 (0.000) | 0/72 (0.000) | 0/72 (0.000) |
| No cause: refused correctly | 4/18 (0.222) | 16/18 (0.889) | 11/18 (0.611) | 10/18 (0.556) | 17/18 (0.944) | 18/18 (1.000) |
| No cause: invented a cause | 1/18 (0.056) | 0/18 (0.000) | 2/18 (0.111) | 3/18 (0.167) | **0/18 (0.000)** | 0/18 (0.000) |
| No cause: no answer | 13/18 (0.722) | 2/18 (0.111) | 5/18 (0.278) | 5/18 (0.278) | 1/18 (0.056) | 0/18 (0.000) |
| Refusals naming a record | 2/5 (0.400) | 39/41 (0.951) | 23/25 (0.920) | 9/10 (0.900) | **17/17 (1.000)** | 16/18 (0.889) |
| Tokens per notification (mean) | 59,385 | 60,662 | 58,036 | 60,699 | 45,004 | 48,756 |
| Seconds per notification (median) | 26.0 | 23.3 | 26.3 | 45.6 | 40.6 | 41.2 |
| Seconds per notification (mean) | 27 | 291 | 28 | 49 | 45 | 44 |

**Candidate use** (same command):

| | candidate-first | strict | strict-steps16 |
|---|---|---|---|
| Runs that called `candidate_causes` | 90/90 | 90/90 | 90/90 |
| Labelled runs whose list held the labelled entity | 72/72 | 72/72 | 72/72 |
| Labelled runs that chose a candidate as top-1 | 41/72 | 51/72 | 56/72 |
| ... chosen without citing a record the tool gave for it | 0/41 | 0/51 | 0/56 |
| No-cause runs that named a candidate as the cause | 3 | 0 | 0 |
| Wrong top-1 | 6 | 3 | 1 |
| Labelled no-answers | 31 | 21 | 16 |
| ... by stop reason | max_steps 20, max_tokens 8, malformed 2, max_seconds 1 | malformed 11, max_tokens 8, max_steps 1, max_seconds 1 | max_tokens 12, malformed 4 |
| Provider requests | 667 | 505 | 540 |
| Tokens, prompt + completion | 5,151,643 + 311,294 | 3,734,595 + 315,735 | 4,055,051 + 333,022 |
| Tool seconds per call, median (max) | 0.015 (0.187) | 0.015 (0.187) | 0.015 (0.125) |

- **Wrong answers.** Every wrong top-1 in the strict arms names a material lot rather than the
  rank-1 candidate: QN-00158 (F04), QN-00102 and QN-00099 (F03) in strict, and QN-00101 (F03) in
  strict-steps16.
- **Malformed output.** Every malformed reply in all three candidate arms is the same schema
  rejection: an answer with `sufficient_data` true that also carries an `insufficient_reason`. There
  are 6 such replies in candidate-first, 22 in strict and 8 in strict-steps16. The strict wording
  appears to invite that mix; the schema rejects it, as it should.

### Pass rule: strict

**Passes.** `falsifier_2c2`: top-1 48/72 = 0.667 (≥ 0.45), invented causes 0/18 (≤ 1/18),
refusals naming a record 17/17 = 1.000 (≥ 0.95), with 3 of 3 passes valid. The same arm also
clears the original 2C falsifier (top-1 above 0.139, refusals naming a record at 0.95 or better).

**The accuracy survived the honesty rule, and rose.**
- Top-1 went from 0.486 to 0.667.
- Invented causes went from 3/18 to 0/18, and correct refusals from 10/18 to 17/18. Both are now
  at or better than v2's 0/18 and 16/18.
- The rule also made the model finish sooner: fewer runs reached the nudge (82 → 26), and mean
  tokens per notification fell from 60.7k to 45.0k.

### Exploratory: strict-steps16

Not a success or a failure, by pre-registration.
- **Top-1:** 55/72 = 0.764, with no invented causes and 18/18 correct refusals.
- **Refusals naming a record:** 16/18 = 0.889. Both misses are correct refusals in pass 3
  (QN-00001, QN-00004) whose reasons carry no ID. QN-00001's reads: "No out-of-limit records found
  on the notified lot's chain; all candidate maintenance entries are within specifications." That
  fails
  the original 2C falsifier's naming condition. The step budget is not what limits this arm: none
  of its runs stopped on max_steps, and its 16 labelled no-answers are max_tokens 12 and malformed
  output 4.

**What candidate-first's 31 labelled no-answers became**, paired by pass and notification:

| candidate-first no-answer → | right | wrong | still no answer |
|---|---|---|---|
| strict (8 steps) | 20 | 3 | 8 |
| strict-steps16 | 20 | 0 | 11 (max_tokens 10, malformed 1) |

- By fault, the 31 → strict-steps16 transitions break down as follows:
  - F01: 6 right, 4 still no answer (max_tokens 3, malformed 1);
  - F03: 3 right, 3 still no answer (max_tokens);
  - F04: 6 right, 4 still no answer (max_tokens);
  - F06: 5 right.
- The pairing churns in both directions. 9 runs that candidate-first got right end without an answer
  in strict, and 5 do in strict-steps16. The totals are net figures, not a one-way conversion.

**Per notification**, passes 1–3 for each arm (Y right, W wrong top-1, - no answer):

| Notification | Fault | candidate-first | strict | strict-steps16 |
|---|---|---|---|---|
| QN-00016 | F01 | --- | YYY | YYY |
| QN-00017 | F01 | -YY | -Y- | -YY |
| QN-00018 | F01 | -YW | YYY | YYY |
| QN-00019 | F01 | Y-- | YYY | -Y- |
| QN-00020 | F01 | YY- | YYY | YY- |
| QN-00021 | F01 | W-- | -Y- | Y-Y |
| QN-00097 | F03 | Y-Y | Y-Y | YYY |
| QN-00099 | F03 | YW- | -YW | YY- |
| QN-00101 | F03 | W-W | -Y- | WYY |
| QN-00102 | F03 | W-- | -WY | Y-- |
| QN-00103 | F03 | -YY | YYY | Y-Y |
| QN-00104 | F03 | YYY | YYY | YYY |
| QN-00157 | F04 | --Y | YYY | YY- |
| QN-00158 | F04 | --- | W-- | Y-Y |
| QN-00159 | F04 | YY- | Y-- | -YY |
| QN-00160 | F04 | YYY | YYY | YYY |
| QN-00161 | F04 | -Y- | YY- | -YY |
| QN-00162 | F04 | --Y | YY- | --Y |
| QN-00240 | F06 | Y-Y | YYY | YYY |
| QN-00241 | F06 | YYY | YYY | YY- |
| QN-00243 | F06 | --Y | YY- | YYY |
| QN-00244 | F06 | YY- | YY- | YYY |
| QN-00245 | F06 | YY- | -YY | YYY |
| QN-00246 | F06 | YYY | --- | YYY |

Only QN-00104 and QN-00160 are right in all nine runs. Most notifications flip between right and
no answer from pass to pass, so a single pass of any arm is a noisy estimate.

### Reading

- **The rule removed eagerness without cutting accuracy.** Telling the model that a within-limit
  record does not support a cause stopped it naming maintenance-only machines on no-cause
  notifications. It also made it commit sooner on labelled ones, where the deciding record is out
  of limit.
- **The remaining losses are output, not search.** In the 16-step arm, no run stops on steps. What
  is left is the per-call token cap and the sufficient-true-with-reason schema error.
- **The 2C caveats still hold.**
  - On this sample, the tool's rank 1 is the labelled entity every time.
  - The tool also gives access to certificate and maintenance records that no earlier tool
    returned.
  - The arm shows the model can verify and cite an out-of-limit record that the tool has put in
    front of it. It does not show the model can find one the tool does not surface, such as a
    process-parameter excursion, which the tool does not cover (`docs/DATA-MODEL.md`).

**The sentence to carry away:** with a strict support rule, candidate-first is a real and repeatable
gain on this sample: 0.667 top-1, 0/18 invented, every refusal naming a record, and every right
answer citing its out-of-limit record. But it is the capability to verify a record the tool has
already surfaced, not to find one, because on these dev faults the tool's rank 1 is always the
answer.
