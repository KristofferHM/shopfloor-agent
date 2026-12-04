# Working notes for AI coding agents

Keep this file short: it is read on every session.

## What this project is

An agent that triages defect notifications for a fictional TIM plant, using an ISA-95-style plant model,
MCP tools, NeMo Guardrails and (later) a LoRA-adapted Nemotron model. Spec: `README.md`,
`docs/ROADMAP.md`, `docs/DATA-MODEL.md`, `docs/EVALUATION.md`.

## Rules that are not negotiable

1. **Run it, do not describe it.** A change is finished when tests are green and the entry point has
   been executed.
2. **One phase at a time.** Do not start the next phase; stop and report when a phase's exit criteria
   pass or fail.
3. **Synthetic data only** (ADR-0001). No real company, product, supplier, customer or formulation data.
4. **Never invent a data result.** Missing records are reported as missing, never filled in.
5. **No writes without approval.** `erp.create_order` refuses without a valid grant from a different
   identity than the agent; a test proves it.
6. **No secrets in code, fixtures or commits.** API keys come from the environment.
7. **Pin the interpreter.** Always use `uv run`; Python 3.12.
8. **Every reported number comes from a committed eval run.**
