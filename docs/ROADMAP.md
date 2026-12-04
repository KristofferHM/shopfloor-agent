# Roadmap

Each phase ends with something that runs and an evaluation result committed to `eval-runs/`. A phase is
not done because the code exists; it is done when its exit criteria pass.

Compute: Phases 0–3 need no GPU. Phases 4–5 use a rented cloud GPU for a few hours; check current
prices before renting and record the actual cost in the phase report.

---

## Phase 0 — Specification (this commit)

- README, roadmap, data model, evaluation plan, ADR-0001.
- **Exit:** the owner has reviewed and approved the spec; open questions below are answered or
  explicitly deferred.

## Phase 1 — Plant model and synthetic data

- SQLite schema implementing `docs/DATA-MODEL.md` (sites, areas, work centres, equipment, materials,
  lots, genealogy, test results, specifications, defect catalogue, inventory).
- Seeded generator: ~12 months of production, ~2,000 lots, raw-material lots from several suppliers,
  test results drawn from per-product distributions.
- **Injected faults** with known root causes (the ground truth for later evaluation), e.g. a filler lot
  with high moisture causing voids, an oven with drifting temperature causing under-cure, a mixer
  blade wear trend causing agglomerates.
- ~300 defect notifications written from those faults, in the terse style real ones have, plus ~50
  that have no findable cause (the agent must say so).
- **Exit:** `uv run python -m shopfloor.generate --seed 7` is deterministic (same hash twice); schema
  constraints and genealogy integrity tested; every notification links to a ground-truth label.

## Phase 2 — MCP tools and the agent

- MCP server with read tools (lot genealogy, tests for lot/sibling lots, defect catalogue lookup,
  inventory by material and site) and one write tool `erp.create_order`.
- Write tool refuses without a valid approval token issued by a different identity than the agent
  (same pattern as flightops-mcp's signed grants).
- Agent loop with deterministic tool-calling (fixed tool schema, temperature 0, bounded steps,
  structured final output) using a hosted Nemotron model.
- Simulated ERP order service.
- **Exit:** baseline evaluation run on the full notification set (see `docs/EVALUATION.md`); numbers
  committed, whatever they are.

## Phase 3 — Guardrails and decision records

- NeMo Guardrails configuration: input rails (off-topic, prompt injection inside notification text,
  unknown lot/material IDs), output rails (every cited ID exists in the plant model, every cause cites
  at least one record, order matches schema, no order without draft status).
- Decision record per run: inputs, tool calls and results, evidence, rails that fired, final output.
- `docs/AI-ACT-MAPPING.md`: which EU AI Act obligations a deployment like this could fall under and
  which of them the decision record and rails address. Quotes from the act verified with RegCite.
- **Exit:** evaluation with and without rails on the same set, including an adversarial subset
  (injection, fake IDs); the difference is reported both ways (what rails caught, what they blocked
  wrongly).

## Phase 4 — Domain adaptation (LoRA)

- Training set built from Phase 1 data (notification → structured triage), strictly separated from
  the evaluation set by fault and by time.
- LoRA fine-tune of a small Nemotron model with NeMo AutoModel (fallback: Hugging Face PEFT, recorded
  in an ADR if used).
- **Exit:** before/after evaluation on the held-out set with the same harness; cost and GPU hours
  recorded. A tuned model that does not beat the base model is still reported.

## Phase 5 — Serving

- Tuned model packaged and served in a container (NIM if the tuned model is supported, otherwise
  Triton; decided in an ADR).
- Agent switched to the self-served endpoint by configuration only.
- `docker compose up` brings up plant DB, MCP server, ERP stub and agent against a hosted model, so
  the demo runs without a GPU.
- **Exit:** full evaluation against the served model; latency per notification reported.

## Phase 6 — Optional

- Kubernetes manifests (kind) for the CPU-side services.
- Minimal demo page.

---

## Open questions for the owner

1. Repository public from the start, or private until Phase 2?
2. Licence (MIT like other projects, or none until public)?
3. Which TIM product families to model: gap pads, dispensable gap fillers, thermal greases, phase-change
   materials? Proposal: gap pads and gap fillers only (two process routes are enough).
4. Site layout: proposal is Gothenburg (compounding and casting) and a second site for converting
   (die-cutting, slitting, liners).
