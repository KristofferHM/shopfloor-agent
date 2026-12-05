"""The agent loop: one notification in, a validated answer (or a typed stop) and a full trace out.

The model sees exactly the tools the MCP server lists, converted mechanically by
:func:`advertised_tools`; nothing here retypes a tool schema. Every tool call goes through the MCP
protocol to the server.

Bounds, each enforced and each with its own :class:`StopReason`:

- :data:`MAX_STEPS` provider calls (a retry after a malformed answer counts as one);
- :data:`MAX_TOOL_CALLS` tool calls in total; a call over the limit is not executed;
- :data:`MAX_TOKENS_PER_CALL` completion tokens, sent as ``max_tokens`` and checked on the reply;
- :data:`MAX_SECONDS` of wall-clock time, checked before each provider and tool call and after each
  reply (a reply that arrives late is not acted on).

Tool errors, unknown tools and arguments that are not a JSON object go back to the model as
observations; they never crash the loop and the loop never fills in data for them. A call to
``erp.create_order`` with no grant token is refused here and never sent to the ERP: there is nothing
the ERP could do with it except refuse. A final answer must parse as :class:`Answer`; the first that
does not is sent back with the validation error, the second stops the run. A draft order in the
answer is checked against the ERP's own order validation and is dropped, with the reason in the
trace, if the ERP would refuse it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
import json
import time
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from shopfloor.agent.providers import ModelReply, Provider, ProviderError, ToolCall
from shopfloor.erp.decisions import AGENT_IDENTITY, GrantRule, Refusal
from shopfloor.erp.service import OrderRequest, validate_order
from shopfloor.query import PlantQuery
from shopfloor.schema import ERP_ORDER_TYPES, MATERIAL_UNITS, SITES

MAX_STEPS = 8
MAX_TOOL_CALLS = 12
MAX_TOKENS_PER_CALL = 2048
MAX_SECONDS = 120.0

WRITE_TOOL = "erp.create_order"


class StopReason(StrEnum):
    FINAL_ANSWER = "final_answer"
    MAX_STEPS = "max_steps"
    MAX_TOOL_CALLS = "max_tool_calls"
    MAX_TOKENS = "max_tokens"
    MAX_SECONDS = "max_seconds"
    MALFORMED_OUTPUT = "malformed_output"
    PROVIDER_ERROR = "provider_error"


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


SYSTEM_PROMPT = """\
You triage defect notifications for a thermal-interface-material plant (synthetic data).

Use the tools to find the root cause: walk the notified lot's genealogy up to its intermediate and \
raw-material lots, read the test results on those lots, compare sibling lots, and look up the \
defect catalogue. Every ID you cite must appear in a tool result in this conversation. A tool \
error that names an unknown ID means the record does not exist; never fill it in.

If the records do not support a cause, answer with sufficient_data false, no causes, and \
insufficient_reason naming the record that is missing. Do not guess.

You may propose a draft order (quarantine, retest, rework, replacement production, supplier \
complaint); it is only a proposal. Do not call erp.create_order unless a human approver has given \
you a grant token; without one it is refused.

When you are done, reply with exactly one JSON object and nothing else, matching this schema:
{schema}
"""


def _text(result: Any) -> str:
    return "\n".join(getattr(c, "text", "") for c in (result.content or ())).strip()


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

    def elapsed(self) -> float:
        return self.clock() - self.start

    async def execute(self, step: int, call: ToolCall, known: set[str]) -> dict[str, Any]:
        """Run one tool call; return the observation for the model."""
        t0 = self.clock()
        record: dict[str, Any] = {
            "step": step,
            "id": call.id,
            "name": call.name,
            "arguments": call.arguments,
        }
        try:
            args = json.loads(call.arguments) if call.arguments.strip() else {}
        except json.JSONDecodeError as e:
            args, error = None, f"arguments are not valid JSON ({e.msg}); send a JSON object"
        else:
            error = None if isinstance(args, dict) else "arguments must be a JSON object"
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
            assert args is not None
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
) -> RunResult:
    """Triage one notification. Never raises for anything the model or a tool does."""
    run = _Run(notification, provider, session, plant, clock)
    tools = await advertised_tools(session)
    known = {t["function"]["name"] for t in tools}
    trace = Trace(
        notification_id=str(notification["notification_id"]),
        provider=provider.name,
        model=provider.model,
        tools=[t["function"]["name"] for t in tools],
    )
    messages = trace.messages
    messages.append(
        {"role": "system", "content": SYSTEM_PROMPT.format(schema=json.dumps(ANSWER_SCHEMA))}
    )
    messages.append({"role": "user", "content": notification_message(notification)})

    def stop(reason: StopReason, answer: Answer | None = None) -> RunResult:
        trace.seconds = round(run.elapsed(), 6)
        return RunResult(answer, reason, trace)

    retried = False
    executed = 0
    for step in range(1, MAX_STEPS + 1):
        if run.elapsed() >= MAX_SECONDS:
            return stop(StopReason.MAX_SECONDS)
        t0 = clock()
        try:
            reply: ModelReply = await provider.complete(
                messages, tools, ANSWER_SCHEMA, max_tokens=MAX_TOKENS_PER_CALL
            )
        except ProviderError as e:
            trace.error = f"{type(e).__name__}: {e}"
            return stop(StopReason.PROVIDER_ERROR)
        trace.prompt_tokens += reply.usage.prompt_tokens
        trace.completion_tokens += reply.usage.completion_tokens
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
                "tool_calls": [c.name for c in reply.tool_calls],
                "content": reply.content,
            }
        )
        if run.elapsed() >= MAX_SECONDS:
            return stop(StopReason.MAX_SECONDS)
        if reply.finish_reason == "length" or reply.usage.completion_tokens > MAX_TOKENS_PER_CALL:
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
                if executed >= MAX_TOOL_CALLS:
                    return stop(StopReason.MAX_TOOL_CALLS)
                if run.elapsed() >= MAX_SECONDS:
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
            continue

        answer, problem = parse_answer(reply.content)
        messages.append({"role": "assistant", "content": reply.content or ""})
        if answer is None:
            assert problem is not None
            trace.malformed_replies.append(problem)
            if retried:
                return stop(StopReason.MALFORMED_OUTPUT)
            retried = True
            messages.append(
                {
                    "role": "user",
                    "content": f"Your reply was rejected: {problem}. Reply with exactly one JSON "
                    "object matching the schema, or call a tool.",
                }
            )
            continue
        if answer.draft_order is not None:
            refusal = check_draft(plant, answer.draft_order)
            if refusal is not None:
                trace.draft_order_refusal = {
                    "proposed": answer.draft_order.model_dump(),
                    **refusal.to_dict(),
                }
                answer = answer.model_copy(update={"draft_order": None})
        return stop(StopReason.FINAL_ANSWER, answer)
    return stop(StopReason.MAX_STEPS)
