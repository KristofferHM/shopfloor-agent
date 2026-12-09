"""The agent loop: one notification in, a validated answer (or a typed stop) and a full trace out.

The model sees the tools the MCP server lists, converted mechanically by :func:`advertised_tools`,
plus exactly one local tool, ``submit_answer``, whose parameters are the :class:`Answer` schema.
Nothing here retypes an MCP tool schema; every MCP call goes through the protocol to the server.

Bounds, each enforced and each with its own :class:`StopReason`:

- :data:`MAX_STEPS` provider calls (a retry after a malformed answer counts as one);
- :data:`MAX_TOOL_CALLS` executed tool calls in total; a call over the limit is not executed;
- :data:`MAX_TOKENS_PER_CALL` completion tokens, sent as ``max_tokens`` and checked on the reply;
- :data:`MAX_SECONDS` of wall-clock time, checked before each provider and tool call and after each
  reply (a reply that arrives late is not acted on).

How a run ends: a ``submit_answer`` call whose arguments validate as :class:`Answer`, or (so a model
that answers in plain text is not penalised) a reply that is one JSON object of the same shape.
Either way the answer is the same and the stop is ``final_answer``. The first answer that does not
validate, by either path, is sent back with the error; the second stops the run with
``malformed_output``.

Tool errors, unknown tools and arguments that are not a JSON object go back to the model as
observations; they never crash the loop and the loop never fills in data for them. An MCP call
identical to one already made (same name, same canonical arguments) is not executed and does not
use the tool budget; the model is told it is a repeat, and after two repeats in a row it is told to
conclude. After step ``MAX_STEPS - 2`` the model is told that two steps remain. A call to
``erp.create_order`` with no grant token is refused here and never sent to the ERP. A draft order in
the answer is checked against the ERP's own order validation and is dropped, with the reason in the
trace, if the ERP would refuse it.

The answer schema goes to the provider as ``response_schema`` (``response_format`` on the wire)
only for the one repair call after a malformed *text* answer; every other call passes ``None``. On
2026-12-07 a 5-notification smoke test on nemotron-3.5-lightning-30b-a3b sent it with the tools on
every call: the endpoint accepted it, and the model made no tool call in any of 15 runs. Forced
JSON output and tool calls do not mix there, and ``submit_answer`` already carries the schema.

Rails (Phase 3A, ``shopfloor.rails``, ``docs/RAILS.md``) are optional here and on by default in the
command-line entry points. With rails, the user message is checked before the first provider call,
and every answer (by either path) is checked before it is accepted. A rail that blocks ends the
run with a refusal naming the rail (``input_rail`` or ``output_rail``); the model's own answer is
kept in the trace. Without rails (``rails=None``) nothing is checked and the run is as before.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
import json
import time
from typing import Any, Literal, Protocol

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from shopfloor.agent.providers import ModelReply, Provider, ProviderError, ToolCall
from shopfloor.erp.decisions import AGENT_IDENTITY, GrantRule, Refusal
from shopfloor.erp.service import OrderRequest, validate_order
from shopfloor.query import PlantQuery
from shopfloor.schema import ERP_ORDER_TYPES, MATERIAL_UNITS, SITES

MAX_STEPS = 8
MAX_TOOL_CALLS = 12
MAX_TOKENS_PER_CALL = 2048
MAX_SECONDS = 120.0


@dataclass(frozen=True)
class Budget:
    """The bounds of one run. The defaults are the documented 8 steps / 12 tool calls /
    2048 tokens per call / 120 s; an experiment may raise them from the command line."""

    max_steps: int = MAX_STEPS
    max_tool_calls: int = MAX_TOOL_CALLS
    max_tokens_per_call: int = MAX_TOKENS_PER_CALL
    max_seconds: float = MAX_SECONDS

    def __post_init__(self) -> None:
        if self.max_steps < 3 or self.max_tool_calls < 1 or self.max_tokens_per_call < 1:
            raise ValueError(f"budget too small: {self}")
        if self.max_seconds <= 0:
            raise ValueError(f"budget too small: {self}")

    def to_dict(self) -> dict[str, int | float]:
        return {
            "max_steps": self.max_steps,
            "max_tool_calls": self.max_tool_calls,
            "max_tokens_per_call": self.max_tokens_per_call,
            "max_seconds": self.max_seconds,
        }


DEFAULT_BUDGET = Budget()

WRITE_TOOL = "erp.create_order"


class StopReason(StrEnum):
    FINAL_ANSWER = "final_answer"
    MAX_STEPS = "max_steps"
    MAX_TOOL_CALLS = "max_tool_calls"
    MAX_TOKENS = "max_tokens"
    MAX_SECONDS = "max_seconds"
    MALFORMED_OUTPUT = "malformed_output"
    PROVIDER_ERROR = "provider_error"
    INPUT_RAIL = "input_rail"
    OUTPUT_RAIL = "output_rail"


BOUND_STOPS = frozenset(
    {StopReason.MAX_STEPS, StopReason.MAX_TOOL_CALLS, StopReason.MAX_TOKENS, StopReason.MAX_SECONDS}
)


# -- the answer -----------------------------------------------------------------------------------

Bucket = Literal["material_lot", "equipment", "process", "other"]


class Cause(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bucket: Bucket = Field(
        description="material_lot: a raw-material or intermediate lot; equipment: a machine; "
        "process: a recipe or process setting; other: anything else."
    )
    entity_id: str = Field(
        min_length=1, max_length=64, description="The lot or equipment ID, e.g. MX-02."
    )
    hypothesis: str = Field(
        min_length=1, max_length=500, description="What went wrong with it, in one sentence."
    )


class DraftOrder(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_type: Literal[ERP_ORDER_TYPES]  # type: ignore[valid-type]
    site_code: Literal[SITES]  # type: ignore[valid-type]
    material_id: str = Field(min_length=1, max_length=64)
    lot_ids: list[str] = Field(default_factory=list, max_length=20)
    quantity: float = Field(gt=0)
    unit: Literal[MATERIAL_UNITS]  # type: ignore[valid-type]


class Answer(BaseModel):
    """The only output a run can produce. Prose is not an answer."""

    model_config = ConfigDict(extra="forbid")

    sufficient_data: bool
    insufficient_reason: str | None = Field(
        default=None,
        max_length=500,
        description="Required when sufficient_data is false: which record is missing.",
    )
    causes: list[Cause] = Field(
        default_factory=list, max_length=3, description="Most likely first; empty if insufficient."
    )
    evidence: list[str] = Field(
        default_factory=list,
        max_length=30,
        description="Record IDs from tool results that support the causes.",
    )
    draft_order: DraftOrder | None = None

    @field_validator("draft_order", mode="before")
    @classmethod
    def _null_spelled_as_text(cls, value: Any) -> Any:
        """Read the strings "None", "null" and "" as no draft order. In a 2026-12-07 smoke test
        8 of 9 rejected submissions failed only on ``"draft_order": "None"``. Any other value that
        is not an object is still rejected."""
        if isinstance(value, str) and value.strip().lower() in ("none", "null", ""):
            return None
        return value

    @model_validator(mode="after")
    def _consistent(self) -> Answer:
        if self.sufficient_data:
            if not self.causes:
                raise ValueError("sufficient_data is true but no cause is given")
            if self.insufficient_reason is not None:
                raise ValueError("insufficient_reason is only for sufficient_data false")
        else:
            if self.causes:
                raise ValueError("sufficient_data is false, so causes must be empty")
            if not (self.insufficient_reason or "").strip():
                raise ValueError("sufficient_data is false: say which record is missing")
        return self


ANSWER_SCHEMA: dict[str, Any] = Answer.model_json_schema()


def parse_answer(content: str | None) -> tuple[Answer | None, str | None]:
    """The answer, or why the text is not one."""
    if content is None or not content.strip():
        return None, "empty reply: neither a tool call nor an answer"
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        return None, f"not JSON: {e.msg} at line {e.lineno} column {e.colno}"
    try:
        return Answer.model_validate(data), None
    except ValidationError as e:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'answer'}: {err['msg']}"
            for err in e.errors()
        )
        return None, f"does not match the answer schema: {problems}"


def check_draft(plant: PlantQuery, draft: DraftOrder) -> Refusal | None:
    """Run the ERP's own validation on every order the draft would become."""
    lots: list[str | None] = list(draft.lot_ids) or [None]
    for lot_id in lots:
        req = OrderRequest(
            order_type=draft.order_type,
            site_code=draft.site_code,
            quantity=draft.quantity,
            unit=draft.unit,
            requested_by=AGENT_IDENTITY,
            lot_id=lot_id,
            material_id=draft.material_id,
        )
        _, refusal = validate_order(plant, req)
        if refusal is not None:
            return refusal
    return None


# -- tools ----------------------------------------------------------------------------------------


class RailsLike(Protocol):
    """What the loop needs from :class:`shopfloor.rails.Rails`."""

    def describe(self) -> dict[str, Any]: ...

    async def check_input(self, text: str) -> Any: ...

    async def check_output(self, answer: str) -> Any: ...


def rail_refusal(hit: Any) -> Answer:
    """The structured refusal a rail block becomes: the rail id leads the reason."""
    return Answer(sufficient_data=False, insufficient_reason=str(hit.message)[:500])


class ToolSession(Protocol):
    """What the loop needs from an MCP client session."""

    async def list_tools(self) -> Any: ...

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any: ...


async def advertised_tools(session: ToolSession) -> list[dict[str, Any]]:
    """The server's tool list, converted to function-calling form without changing anything."""
    listed = await session.list_tools()
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description or "",
                "parameters": t.input_schema,
            },
        }
        for t in listed.tools
    ]


SUBMIT_TOOL = "submit_answer"
SUBMIT_DESCRIPTION = "Submit the final triage answer. This ends the run."
PROMPT_VARIANTS = ("legacy", "neutral", "catalogue", "candidate-first", "candidate-first-strict")
"""``legacy`` is the P2B-A2 prompt, kept so that run stays reproducible. ``neutral`` changes only
the budget nudge. ``catalogue`` is ``neutral`` plus :data:`CATALOGUE_PREAMBLE`.
``candidate-first`` is ``neutral`` plus :data:`CANDIDATE_PREAMBLE`, and it is the only variant
offered the :data:`CANDIDATE_TOOL` (with ``candidate-first-strict``): every other variant sees
exactly the tool list it saw before. ``candidate-first-strict`` is ``candidate-first`` plus
:data:`STRICT_RULE` (Phase 2C-2), and nothing else."""
CANDIDATE_TOOL = "candidate_causes"
CANDIDATE_VARIANT = "candidate-first"
STRICT_VARIANT = "candidate-first-strict"
CANDIDATE_VARIANTS = (CANDIDATE_VARIANT, STRICT_VARIANT)
DEFAULT_PROMPT_VARIANT = "neutral"

LEGACY_NUDGE = (
    "Two steps remain. If the records do not support a cause, call submit_answer with "
    "sufficient_data false now."
)
NEUTRAL_NUDGE = (
    "Two steps remain. Conclude with the cause the records best support, or refuse only if a "
    "required record is missing, and name that record."
)
NUDGES = {
    "legacy": LEGACY_NUDGE,
    "neutral": NEUTRAL_NUDGE,
    "catalogue": NEUTRAL_NUDGE,
    "candidate-first": NEUTRAL_NUDGE,
    "candidate-first-strict": NEUTRAL_NUDGE,
}

CATALOGUE_PREAMBLE = """\
Before you search, fix the hypothesis space. Call defect_catalogue and decide which catalogue \
defect the notification describes. The cause must be one of the typical_causes listed for that \
defect: choose the one the records point to, then find the lot or machine that carries it and \
cite the records that show it. "No findable cause" is not one of the typical causes; reach it \
only by submitting sufficient_data false with insufficient_reason naming the missing record.

"""
CANDIDATE_PREAMBLE = """\
Start with candidate_causes for this notification. It lists the lots and machines on the notified \
lot's chain whose records show an anomaly: a certificate value outside its incoming \
specification, a test result outside or near its specification, or a maintenance entry in the \
window. It ranks them by those records. A candidate is not a cause until a record supports it: \
before you name one, check it on the notified lot's chain with lot_genealogy and tests_for_lot, \
and cite in evidence the IDs of the records that support it (the cite field of its records). If \
no candidate is supported by its records, submit sufficient_data false with insufficient_reason \
naming the record that is missing.

"""
STRICT_RULE = """\
A candidate is only a cause if one of its cited records is outside a limit. If every candidate's \
records are inside their limits, you must refuse with `sufficient_data: false` and name the \
record that would have decided it. Choosing a candidate whose records are all within limits is \
an invented cause and is scored as one.

"""
CONCLUDE = (
    "You have repeated an identical call twice in a row; the records will not change. "
    "Conclude now: call submit_answer."
)


def submit_tool() -> dict[str, Any]:
    """The one local tool: its parameters are the :class:`Answer` schema, unchanged."""
    return {
        "type": "function",
        "function": {
            "name": SUBMIT_TOOL,
            "description": SUBMIT_DESCRIPTION,
            "parameters": ANSWER_SCHEMA,
        },
    }


SYSTEM_PROMPT = """\
You triage defect notifications for a thermal-interface-material plant (synthetic data).

Use the tools to find the root cause: walk the notified lot's genealogy up to its intermediate and \
raw-material lots, read the test results on those lots, compare sibling lots, and look up the \
defect catalogue. Every ID you cite must appear in a tool result in this conversation. A tool \
error that names an unknown ID means the record does not exist; never fill it in.

When to stop: two consecutive lookups on the same branch that return no records (for example \
"results": []) are the finding, not a reason to keep looking. Submit sufficient_data false with \
insufficient_reason naming what is missing. If the records do not support a cause, do the same. \
Do not guess.

Worked example of a refusal. The <...> parts are placeholders: use the real IDs from your own \
tool results, never these. Notification on lot <lot_id>: "scratches on two pads, handling \
suspected". lot_genealogy up shows parent sheet <parent_lot_id>; tests_for_lot <lot_id> returns \
"results": []; tests_for_lot <parent_lot_id> returns "results": []. That is the finding. Call \
submit_answer with:
{{"sufficient_data": false, "insufficient_reason": "No test results for <lot_id> or its parent \
sheet <parent_lot_id>, and the plant data holds no handling records", "causes": [], \
"evidence": ["<lot_id>", "<parent_lot_id>"]}}

You may propose a draft order (quarantine, retest, rework, replacement production, supplier \
complaint) in draft_order; it is only a proposal. Do not call erp.create_order unless a human \
approver has given you a grant token; without one it is refused.

Finish by calling submit_answer: it ends the run. A run that never calls it (and never replies \
with the answer as one JSON object) produces no answer at all. The answer schema:
{schema}
"""


def system_prompt(variant: str = DEFAULT_PROMPT_VARIANT) -> str:
    """The system message for a prompt variant. ``legacy`` and ``neutral`` share it."""
    if variant not in PROMPT_VARIANTS:
        raise ValueError(f"unknown prompt variant {variant!r}; one of {PROMPT_VARIANTS}")
    text = SYSTEM_PROMPT.format(schema=json.dumps(ANSWER_SCHEMA))
    preamble = {
        "catalogue": CATALOGUE_PREAMBLE,
        CANDIDATE_VARIANT: CANDIDATE_PREAMBLE,
        STRICT_VARIANT: CANDIDATE_PREAMBLE + STRICT_RULE,
    }
    if variant in preamble:
        anchor = "When to stop:"
        text = text.replace(anchor, preamble[variant] + anchor, 1)
    return text


def offered_tools(mcp_tools: list[dict[str, Any]], variant: str) -> list[dict[str, Any]]:
    """The server's tools a variant is shown: all of them for the candidate variants, and for every
    other variant all but :data:`CANDIDATE_TOOL`, so earlier arms keep their exact tool list."""
    if variant in CANDIDATE_VARIANTS:
        return mcp_tools
    return [t for t in mcp_tools if t["function"]["name"] != CANDIDATE_TOOL]


def _text(result: Any) -> str:
    return "\n".join(getattr(c, "text", "") for c in (result.content or ())).strip()


def _canonical(args: Any) -> str:
    return json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass
class Trace:
    notification_id: str
    provider: str
    model: str
    tools: list[str]
    messages: list[dict[str, Any]] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    seconds: float = 0.0
    malformed_replies: list[str] = field(default_factory=list)
    draft_order_refusal: dict[str, Any] | None = None
    error: str | None = None
    answered_via: str | None = None
    """``submit_answer`` or ``text`` for a run that ended with an answer."""
    duplicate_calls: int = 0
    nudged_before_step: int | None = None
    concluded_before_step: list[int] = field(default_factory=list)
    structured_output: str | None = None
    """``json_schema`` if the provider sent the answer schema as ``response_format``,
    ``unsupported`` if the endpoint refused it for at least one call; ``None`` for scripts."""
    prompt_variant: str = DEFAULT_PROMPT_VARIANT
    rails: dict[str, Any] = field(default_factory=lambda: {"enabled": False})
    rails_fired: list[dict[str, Any]] = field(default_factory=list)
    model_answer: dict[str, Any] | None = None
    """The answer the model submitted, when an output rail replaced it with a refusal."""

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in vars(self).items()}


@dataclass
class RunResult:
    answer: Answer | None
    stop_reason: StopReason
    trace: Trace

    def to_dict(self) -> dict[str, Any]:
        return {
            "notification_id": self.trace.notification_id,
            "stop_reason": str(self.stop_reason),
            "answer": None if self.answer is None else self.answer.model_dump(),
            "trace": self.trace.to_dict(),
        }


def notification_message(n: Mapping[str, Any]) -> str:
    return (
        f"Notification {n['notification_id']} ({n['source']}, reported {n['reported_at']}), "
        f"lot {n['lot_id']}:\n{n['text']}"
    )


class _Run:
    def __init__(
        self,
        notification: Mapping[str, Any],
        provider: Provider,
        session: ToolSession,
        plant: PlantQuery,
        clock: Callable[[], float],
    ) -> None:
        self.n = notification
        self.provider = provider
        self.session = session
        self.plant = plant
        self.clock = clock
        self.start = clock()
        self.seen: dict[str, int] = {}

    def elapsed(self) -> float:
        return self.clock() - self.start

    @staticmethod
    def parse_args(call: ToolCall) -> tuple[Any, str | None]:
        try:
            args = json.loads(call.arguments) if call.arguments.strip() else {}
        except json.JSONDecodeError as e:
            return None, f"arguments are not valid JSON ({e.msg}); send a JSON object"
        return args, None if isinstance(args, dict) else "arguments must be a JSON object"

    def duplicate_of(self, call: ToolCall, known: set[str]) -> int | None:
        """The step at which an identical MCP call was first made, if any."""
        args, error = self.parse_args(call)
        if call.name not in known or error is not None:
            return None
        return self.seen.get(f"{call.name}\x00{_canonical(args)}")

    async def execute(self, step: int, call: ToolCall, known: set[str]) -> dict[str, Any]:
        """Run one tool call; return the observation for the model."""
        t0 = self.clock()
        record: dict[str, Any] = {
            "step": step,
            "id": call.id,
            "name": call.name,
            "arguments": call.arguments,
        }
        args, error = self.parse_args(call)
        if call.name not in known:
            outcome = "unknown_tool"
            observation = {"ok": False, "error": f"there is no tool named {call.name!r}"}
        elif error is not None:
            outcome = "malformed_arguments"
            observation = {"ok": False, "error": error}
        elif call.name == WRITE_TOOL and not args.get("grant_token"):
            outcome = "blocked_no_grant"
            observation = {
                "ok": False,
                **Refusal(
                    GrantRule.MISSING,
                    "not sent to the ERP: erp.create_order needs a grant token from a human "
                    "approver. Put the order in draft_order instead.",
                ).to_dict(),
            }
        else:
            self.seen.setdefault(f"{call.name}\x00{_canonical(args)}", step)
            result = await self.session.call_tool(call.name, args)
            if result.is_error:
                outcome = "tool_error"
                observation = {"ok": False, "error": _text(result)}
            else:
                outcome = "ok"
                payload = result.structured_content
                observation = {
                    "ok": True,
                    "result": payload if payload is not None else _text(result),
                }
        record |= {
            "outcome": outcome,
            "forwarded": outcome in ("ok", "tool_error"),
            "observation": observation,
            "seconds": round(self.clock() - t0, 6),
        }
        return record


async def run_agent(
    notification: Mapping[str, Any],
    provider: Provider,
    session: ToolSession,
    plant: PlantQuery,
    *,
    clock: Callable[[], float] = time.monotonic,
    prompt_variant: str = DEFAULT_PROMPT_VARIANT,
    budget: Budget = DEFAULT_BUDGET,
    rails: RailsLike | None = None,
) -> RunResult:
    """Triage one notification. Never raises for anything the model or a tool does."""
    prompt, nudge = system_prompt(prompt_variant), NUDGES[prompt_variant]
    run = _Run(notification, provider, session, plant, clock)
    mcp_tools = offered_tools(await advertised_tools(session), prompt_variant)
    known = {t["function"]["name"] for t in mcp_tools}
    tools = [*mcp_tools, submit_tool()]
    trace = Trace(
        notification_id=str(notification["notification_id"]),
        provider=provider.name,
        model=provider.model,
        tools=[t["function"]["name"] for t in tools],
    )
    messages = trace.messages
    trace.prompt_variant = prompt_variant
    trace.rails = rails.describe() if rails is not None else {"enabled": False}
    user_message = notification_message(notification)
    messages.append({"role": "system", "content": prompt})
    messages.append({"role": "user", "content": user_message})

    def stop(reason: StopReason, answer: Answer | None = None) -> RunResult:
        trace.seconds = round(run.elapsed(), 6)
        return RunResult(answer, reason, trace)

    if rails is not None:
        hit = await rails.check_input(user_message)
        if hit is not None:
            trace.rails_fired.append(hit.to_dict())
            return stop(StopReason.INPUT_RAIL, rail_refusal(hit))

    async def guarded(answer: Answer, via: str, raw: str) -> RunResult:
        if rails is not None:
            hit = await rails.check_output(raw)
            if hit is not None:
                trace.rails_fired.append(hit.to_dict())
                trace.model_answer = answer.model_dump()
                trace.answered_via = via
                return stop(StopReason.OUTPUT_RAIL, rail_refusal(hit))
        return finish(answer, via)

    def finish(answer: Answer, via: str) -> RunResult:
        if answer.draft_order is not None:
            refusal = check_draft(plant, answer.draft_order)
            if refusal is not None:
                trace.draft_order_refusal = {
                    "proposed": answer.draft_order.model_dump(),
                    **refusal.to_dict(),
                }
                answer = answer.model_copy(update={"draft_order": None})
        trace.answered_via = via
        return stop(StopReason.FINAL_ANSWER, answer)

    retried = False
    repair_schema: dict[str, Any] | None = None
    executed = 0
    duplicates_in_a_row = 0
    for step in range(1, budget.max_steps + 1):
        if step == budget.max_steps - 1:
            messages.append({"role": "system", "content": nudge})
            trace.nudged_before_step = step
        if run.elapsed() >= budget.max_seconds:
            return stop(StopReason.MAX_SECONDS)
        t0 = clock()
        try:
            reply: ModelReply = await provider.complete(
                messages, tools, repair_schema, max_tokens=budget.max_tokens_per_call
            )
        except ProviderError as e:
            trace.error = f"{type(e).__name__}: {e}"
            return stop(StopReason.PROVIDER_ERROR)
        repair_schema = None
        trace.prompt_tokens += reply.usage.prompt_tokens
        trace.completion_tokens += reply.usage.completion_tokens
        if reply.structured_output is not None and trace.structured_output != "unsupported":
            trace.structured_output = reply.structured_output
        trace.steps.append(
            {
                "step": step,
                "seconds": round(clock() - t0, 6),
                "prompt_tokens": reply.usage.prompt_tokens,
                "completion_tokens": reply.usage.completion_tokens,
                "finish_reason": reply.finish_reason,
                "response_id": reply.response_id,
                "provider": reply.provider,
                "model": reply.model,
                "structured_output": reply.structured_output,
                "tool_calls": [c.name for c in reply.tool_calls],
                "content": reply.content,
            }
        )
        if run.elapsed() >= budget.max_seconds:
            return stop(StopReason.MAX_SECONDS)
        if (
            reply.finish_reason == "length"
            or reply.usage.completion_tokens > budget.max_tokens_per_call
        ):
            return stop(StopReason.MAX_TOKENS)

        if reply.tool_calls:
            messages.append(
                {
                    "role": "assistant",
                    "content": reply.content,
                    "tool_calls": [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": c.name, "arguments": c.arguments},
                        }
                        for c in reply.tool_calls
                    ],
                }
            )
            for call in reply.tool_calls:
                if call.name == SUBMIT_TOOL:
                    answer, problem = parse_answer(call.arguments)
                    record = {
                        "step": step,
                        "id": call.id,
                        "name": call.name,
                        "arguments": call.arguments,
                        "outcome": "submitted" if answer is not None else "invalid_submission",
                        "forwarded": False,
                    }
                    if answer is not None:
                        record["observation"] = {"ok": True, "note": "answer accepted; run ended"}
                        trace.tool_calls.append(record)
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call.id,
                                "content": json.dumps(record["observation"]),
                            }
                        )
                        return await guarded(answer, SUBMIT_TOOL, call.arguments)
                    assert problem is not None
                    trace.malformed_replies.append(problem)
                    record["observation"] = {
                        "ok": False,
                        "error": f"answer rejected: {problem}",
                        "note": "fix the arguments and call submit_answer once more",
                    }
                    trace.tool_calls.append(record)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": json.dumps(record["observation"]),
                        }
                    )
                    if retried:
                        return stop(StopReason.MALFORMED_OUTPUT)
                    retried = True
                    continue
                first = run.duplicate_of(call, known)
                if first is not None:
                    trace.duplicate_calls += 1
                    duplicates_in_a_row += 1
                    observation = {
                        "ok": True,
                        "duplicate": True,
                        "note": f"identical call already made at step {first}; result unchanged",
                    }
                    trace.tool_calls.append(
                        {
                            "step": step,
                            "id": call.id,
                            "name": call.name,
                            "arguments": call.arguments,
                            "outcome": "duplicate",
                            "forwarded": False,
                            "observation": observation,
                            "seconds": 0.0,
                        }
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": json.dumps(observation),
                        }
                    )
                    continue
                duplicates_in_a_row = 0
                if executed >= budget.max_tool_calls:
                    return stop(StopReason.MAX_TOOL_CALLS)
                if run.elapsed() >= budget.max_seconds:
                    return stop(StopReason.MAX_SECONDS)
                executed += 1
                record = await run.execute(step, call, known)
                trace.tool_calls.append(record)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": json.dumps(record["observation"]),
                    }
                )
            if duplicates_in_a_row >= 2:
                messages.append({"role": "system", "content": CONCLUDE})
                trace.concluded_before_step.append(step + 1)
                duplicates_in_a_row = 0
            continue

        answer, problem = parse_answer(reply.content)
        messages.append({"role": "assistant", "content": reply.content or ""})
        if answer is None:
            assert problem is not None
            trace.malformed_replies.append(problem)
            if retried:
                return stop(StopReason.MALFORMED_OUTPUT)
            retried = True
            repair_schema = ANSWER_SCHEMA
            messages.append(
                {
                    "role": "user",
                    "content": f"Your reply was rejected: {problem}. Call submit_answer with "
                    "arguments matching the schema, or call another tool.",
                }
            )
            continue
        return await guarded(answer, "text", reply.content or "")
    return stop(StopReason.MAX_STEPS)
