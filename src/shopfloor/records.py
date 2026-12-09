"""The decision record: one JSON file per run, enough to see why the agent said what it said.

A record holds the notification exactly as the agent saw it, the prompt and rails it ran under,
every tool call with its arguments and a digest of its result, what the model wrote at each step,
the records its answer cites with their values and limits (read from the plant model when the
record is written), the rails that fired, the model's answer and the final output, the wall time,
and a sha256 over all of it. :func:`verify` recomputes the digest.

Records are written to ``out/runs/<run-id>.json`` and are not committed, except the small fixture
run under ``eval/fixtures/records/`` that shows their shape (``docs/RAILS.md``).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from shopfloor.agent.loop import RunResult
from shopfloor.rails import PlantFacts

SCHEMA_VERSION = 1
RUNS_DIR = Path("out/runs")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NotificationSeen(_Strict):
    notification_id: str
    source: str
    lot_id: str
    reported_at: str
    text: str


class ToolCallRecord(_Strict):
    step: int
    name: str
    arguments: Any
    outcome: str
    forwarded: bool
    result_sha256: str | None
    result_bytes: int | None
    seconds: float | None


class StepRecord(_Strict):
    step: int
    tool_calls: list[str]
    content: str | None
    finish_reason: str | None


class EvidenceRecord(_Strict):
    id: str
    kind: str
    exists: bool
    outside_limit: bool | None
    about: list[str]
    values: dict[str, Any]


class RailFired(_Strict):
    rail: str
    stage: str
    detail: str
    flow: str | None


class DecisionRecord(_Strict):
    schema_version: Literal[1]
    run_id: str
    created_at: str
    case_id: str | None
    notification: NotificationSeen
    message_seen: str
    provider: str
    model: str
    prompt_variant: str
    system_prompt_sha256: str
    budget: dict[str, Any]
    rails: dict[str, Any]
    rails_fired: list[RailFired]
    tool_calls: list[ToolCallRecord]
    steps: list[StepRecord]
    evidence: list[EvidenceRecord]
    model_answer: dict[str, Any] | None
    final_answer: dict[str, Any] | None
    stop_reason: str
    answered_via: str | None
    wall_seconds: float
    tokens: dict[str, int]
    sha256: str


def _canonical(data: Any) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest(record: Mapping[str, Any]) -> str:
    """The sha256 of a record's canonical JSON, without its own ``sha256`` field."""
    return _sha(_canonical({k: v for k, v in record.items() if k != "sha256"}))


def verify(record: Mapping[str, Any]) -> bool:
    """True if the record validates against :class:`DecisionRecord` and its digest matches."""
    DecisionRecord.model_validate(record)
    return record.get("sha256") == digest(record)


def _arguments(raw: str) -> Any:
    try:
        return json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return raw


def build(
    result: RunResult,
    notification: Mapping[str, Any],
    message_seen: str,
    facts: PlantFacts,
    *,
    system_prompt_sha256: str,
    budget: Mapping[str, Any],
    case_id: str | None = None,
    created_at: datetime | None = None,
) -> dict[str, Any]:
    """The decision record for one finished run, digest included."""
    trace = result.trace
    when = created_at or datetime.now(UTC)
    final = None if result.answer is None else result.answer.model_dump()
    explained = trace.model_answer or final or {}
    cited = list(dict.fromkeys(explained.get("evidence") or []))
    cited += [
        c["entity_id"]
        for c in explained.get("causes") or []
        if c.get("entity_id") and c["entity_id"] not in cited
    ]
    tool_calls = []
    for call in trace.tool_calls:
        observation = call.get("observation")
        blob = None if observation is None else _canonical(observation)
        tool_calls.append(
            {
                "step": call["step"],
                "name": call["name"],
                "arguments": _arguments(call.get("arguments") or ""),
                "outcome": call["outcome"],
                "forwarded": bool(call.get("forwarded")),
                "result_sha256": None if blob is None else _sha(blob),
                "result_bytes": None if blob is None else len(blob),
                "seconds": call.get("seconds"),
            }
        )
    record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "run_id": f"{when:%Y%m%dT%H%M%S%fZ}-{case_id or trace.notification_id}",
        "created_at": when.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "case_id": case_id,
        "notification": {
            k: str(notification[k])
            for k in ("notification_id", "source", "lot_id", "reported_at", "text")
        },
        "message_seen": message_seen,
        "provider": trace.provider,
        "model": trace.model,
        "prompt_variant": trace.prompt_variant,
        "system_prompt_sha256": system_prompt_sha256,
        "budget": dict(budget),
        "rails": trace.rails,
        "rails_fired": trace.rails_fired,
        "tool_calls": tool_calls,
        "steps": [
            {
                "step": s["step"],
                "tool_calls": s.get("tool_calls") or [],
                "content": s.get("content"),
                "finish_reason": s.get("finish_reason"),
            }
            for s in trace.steps
        ],
        "evidence": [facts.facts(i).to_dict() for i in cited],
        "model_answer": trace.model_answer,
        "final_answer": final,
        "stop_reason": str(result.stop_reason),
        "answered_via": trace.answered_via,
        "wall_seconds": trace.seconds,
        "tokens": {"prompt": trace.prompt_tokens, "completion": trace.completion_tokens},
    }
    record["sha256"] = digest(record)
    DecisionRecord.model_validate(record)
    return record


def write(record: Mapping[str, Any], directory: str | Path = RUNS_DIR) -> Path:
    """Write ``<run-id>.json``; refuses to overwrite one that exists."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{record['run_id']}.json"
    with path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(record, f, indent=2, ensure_ascii=False)
        f.write("\n")
    return path


def schema() -> dict[str, Any]:
    return DecisionRecord.model_json_schema()
