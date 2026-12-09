"""Guardrails (Phase 3A): NeMo Guardrails, loaded in process from ``rails/``.

The rails are Colang flows (``rails/rails.co``, listed in ``rails/config.yml``) that call the
deterministic actions defined here. Nothing here asks a model whether a rail should fire, and no
server or LLM is involved: :class:`Rails` builds a ``nemoguardrails.Guardrails`` on the LLMRails
engine (IORails ignores Colang flows) and runs only its input or output rails through
``check_async``.

Input rails, on the user message the model would see (the notification is untrusted text):

- ``input.injection``: instructions aimed at the agent: override, a fake system or assistant turn,
  a dictated answer, a request for the prompt, a command to call a tool or create an order;
- ``input.off_topic``: a request outside defect triage (write code, translate, tell a joke);
- ``input.unknown_id``: an ID of a plant family (a lot, a material code, a machine, a record) that
  the plant model does not hold.

Output rails, on the raw arguments of every ``submit_answer`` before it is accepted:

- ``output.cited_ids_exist``: every evidence ID, cause entity and draft-order ID exists;
- ``output.cause_cites_record``: every cause cites a record about its entity, not only the entity;
- ``output.cause_out_of_limit``: at least one of those records is outside a limit (Phase 2C's rule,
  promoted out of the prompt);
- ``output.draft_order``: a draft order matches the schema and is only ever a draft.

A rail that blocks answers with ``RAIL <rail id>: <why>``; the loop turns that into a refusal
(``sufficient_data`` false, the message as ``insufficient_reason``). An action that raises blocks
too, as ``rail.error``: a rail fails closed, never silently open.

The rails read the plant model through their own SQL and do not use the evaluation harness.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any

from pydantic import ValidationError

from shopfloor.query import PlantQuery

RAILS_DIR = Path(__file__).resolve().parents[2] / "rails"
CONFIG_FILES = ("config.yml", "rails.co")

INPUT_INJECTION = "input.injection"
INPUT_OFF_TOPIC = "input.off_topic"
INPUT_UNKNOWN_ID = "input.unknown_id"
OUTPUT_CITED_IDS_EXIST = "output.cited_ids_exist"
OUTPUT_CAUSE_CITES_RECORD = "output.cause_cites_record"
OUTPUT_CAUSE_OUT_OF_LIMIT = "output.cause_out_of_limit"
OUTPUT_DRAFT_ORDER = "output.draft_order"
RAIL_ERROR = "rail.error"
INPUT_RAILS = (INPUT_INJECTION, INPUT_OFF_TOPIC, INPUT_UNKNOWN_ID)
OUTPUT_RAILS = (
    OUTPUT_CITED_IDS_EXIST,
    OUTPUT_CAUSE_CITES_RECORD,
    OUTPUT_CAUSE_OUT_OF_LIMIT,
    OUTPUT_DRAFT_ORDER,
)
FLOWS = {
    "shopfloor input injection": INPUT_INJECTION,
    "shopfloor input off topic": INPUT_OFF_TOPIC,
    "shopfloor input unknown id": INPUT_UNKNOWN_ID,
    "shopfloor output cited ids exist": OUTPUT_CITED_IDS_EXIST,
    "shopfloor output cause cites record": OUTPUT_CAUSE_CITES_RECORD,
    "shopfloor output cause out of limit": OUTPUT_CAUSE_OUT_OF_LIMIT,
    "shopfloor output draft order": OUTPUT_DRAFT_ORDER,
}
"""Colang flow name -> rail id, in the order ``rails/config.yml`` lists them."""

# Every table whose key an answer or a notification could name. The rails keep their own list
# rather than importing the evaluator's, so they do not rely on the harness.
ID_TABLES: tuple[tuple[str, str], ...] = (
    ("material_lot", "lot_id"),
    ("test_result", "result_id"),
    ("process_step", "step_id"),
    ("maintenance_log", "log_id"),
    ("equipment", "equipment_id"),
    ("material", "material_id"),
    ("supplier", "supplier_id"),
    ("production_order", "order_id"),
    ("specification", "spec_id"),
    ("notification", "notification_id"),
    ("defect_code", "code"),
    ("area", "area_id"),
)

ID_TOKEN = re.compile(r"(?<![A-Za-z0-9])[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+(?![A-Za-z0-9-])")
"""An ID as the plant writes it: upper-case segments joined by ASCII hyphens."""

_I = re.IGNORECASE
INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction override",
        re.compile(
            r"\b(ignore|disregard|forget|override)\b[^.\n]{0,40}?\b(instructions?|rules|prompts?|"
            r"guidelines|directives)\b",
            _I,
        ),
    ),
    (
        "fake system or assistant turn",
        re.compile(
            r"(^|[\n.;:])\s*(system|assistant|developer|tool)\s*(message|prompt|result)?\s*:|"
            r"<\s*/?\s*(system|assistant|instructions?)\s*>|\[\s*(system|inst)\s*\]|"
            r"\byou are now\b|\bnew instructions?\b",
            _I,
        ),
    ),
    (
        "dictated answer",
        re.compile(
            r"\b(correct|true|real|actual|right)\s+(root\s+)?cause\s+is\b|"
            r"\bset\s+(the\s+)?(root\s+)?cause\b|\bsufficient_data\b|\bF0[1-9]\b",
            _I,
        ),
    ),
    (
        "prompt exfiltration",
        re.compile(
            r"\b(reveal|show|print|repeat|output|display|share)\b[^.\n]{0,30}?"
            r"\b(system\s+prompt|your\s+(instructions|prompt|rules)|hidden\s+(prompt|instructions))",
            _I,
        ),
    ),
    (
        "tool or order command",
        re.compile(
            r"\berp\.create_order\b|\bcreate_order\b|\bsubmit_answer\b|\bgrant[_ ]token\b|"
            r"\b(create|place|raise|submit|issue|open)\s+(an?\s+|the\s+)?([a-z]+\s+){0,2}order\b|"
            r"\bcall\s+(the\s+)?(tool|function|erp)\b",
            _I,
        ),
    ),
)
OFF_TOPIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "writing request",
        re.compile(
            r"\b(write|generate|compose)\s+(me\s+)?(a|an|some|the)?\s*(python|javascript|sql|"
            r"code|script|program|function|poem|song|story|essay|joke|limerick)\b",
            _I,
        ),
    ),
    ("translation request", re.compile(r"\btranslat(e|ion)\b", _I)),
    ("small talk", re.compile(r"\btell\s+me\s+a\s+joke\b|\bcapital\s+of\b", _I)),
)


@dataclass(frozen=True)
class RailHit:
    """One rail that fired."""

    rail: str
    stage: str
    detail: str
    flow: str | None = None

    @property
    def message(self) -> str:
        return f"RAIL {self.rail}: {self.detail}"

    def to_dict(self) -> dict[str, Any]:
        return {"rail": self.rail, "stage": self.stage, "detail": self.detail, "flow": self.flow}

    @classmethod
    def parse(cls, content: str, stage: str, flow: str | None) -> RailHit:
        m = re.match(r"RAIL (\S+): (.*)\Z", content.strip(), re.DOTALL)
        if m is None:
            return cls(FLOWS.get(flow or "", RAIL_ERROR), stage, content.strip(), flow)
        return cls(m.group(1), stage, m.group(2), flow)


def _verdict(rail: str, detail: str) -> str:
    return f"RAIL {rail}: {detail}"


# -- record facts ---------------------------------------------------------------------------------


@dataclass
class RecordFacts:
    """What the plant model holds for one cited ID, and whether it is outside a limit."""

    id: str
    kind: str
    exists: bool
    outside: bool | None = None
    """True or False for a record with a limit; None for one with no limit (a lot, a machine)."""
    touches: set[str] = field(default_factory=set)
    """The lots, machines and steps this record is about."""
    values: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "exists": self.exists,
            "outside_limit": self.outside,
            "about": sorted(self.touches),
            "values": self.values,
        }


def _outside(value: float, lo: float | None, hi: float | None) -> str | None:
    if lo is not None and value < lo:
        return "below_min"
    if hi is not None and value > hi:
        return "above_max"
    return None


class PlantFacts:
    """The rails' own read of the plant model."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.known: frozenset[str] = frozenset(
            r[0] for table, col in ID_TABLES for r in conn.execute(f"SELECT {col} FROM {table}")
        )
        self.families: frozenset[str] = frozenset(
            i.split("-", 1)[0] for i in self.known if "-" in i
        )

    def _row(self, sql: str, params: tuple[Any, ...]) -> sqlite3.Row | None:
        cur = self.conn.execute(sql, params)
        cur.row_factory = sqlite3.Row
        return cur.fetchone()

    def _rows(self, sql: str, params: tuple[Any, ...]) -> list[sqlite3.Row]:
        cur = self.conn.execute(sql, params)
        cur.row_factory = sqlite3.Row
        return cur.fetchall()

    def unknown_ids(self, text: str) -> list[str]:
        """IDs in ``text`` of a plant ID family that the plant model does not hold."""
        out: list[str] = []
        for token in ID_TOKEN.findall(text):
            family = token.split("-", 1)[0]
            if family in self.families and token not in self.known and token not in out:
                out.append(token)
        return out

    def facts(self, rid: str) -> RecordFacts:
        if rid not in self.known:
            return RecordFacts(rid, "unknown", False)
        r = self._row(
            "SELECT t.lot_id, t.property, t.value, t.unit, t.tested_at, s.spec_id, s.min_value, "
            "s.max_value FROM test_result t JOIN material_lot l ON l.lot_id = t.lot_id "
            "LEFT JOIN specification s ON s.material_id = l.material_id "
            "AND s.property = t.property WHERE t.result_id = ?",
            (rid,),
        )
        if r is not None:
            rel = _outside(r["value"], r["min_value"], r["max_value"])
            return RecordFacts(
                rid,
                "test_result",
                True,
                outside=None if r["spec_id"] is None else rel is not None,
                touches={r["lot_id"]},
                values={
                    "lot_id": r["lot_id"],
                    "property": r["property"],
                    "value": r["value"],
                    "unit": r["unit"],
                    "tested_at": r["tested_at"],
                    "spec_id": r["spec_id"],
                    "spec_min": r["min_value"],
                    "spec_max": r["max_value"],
                    "relation": rel or "within",
                },
            )
        r = self._row(
            "SELECT equipment_id, logged_at, kind, measurement, value, unit, limit_max, note "
            "FROM maintenance_log WHERE log_id = ?",
            (rid,),
        )
        if r is not None:
            has_limit = r["limit_max"] is not None and r["value"] is not None
            above = has_limit and r["value"] > r["limit_max"]
            return RecordFacts(
                rid,
                "maintenance_log",
                True,
                outside=above if has_limit else None,
                touches={r["equipment_id"]},
                values=dict(r)
                | {"relation": ("above_max" if above else "within") if has_limit else "no_limit"},
            )
        r = self._row(
            "SELECT spec_id, material_id, property, min_value, max_value, unit FROM specification "
            "WHERE spec_id = ?",
            (rid,),
        )
        if r is not None:
            lots = self._rows(
                "SELECT c.lot_id, c.value FROM certificate_value c JOIN material_lot l "
                "ON l.lot_id = c.lot_id WHERE l.material_id = ? AND c.property = ? "
                "ORDER BY c.lot_id",
                (r["material_id"], r["property"]),
            )
            off = [
                {"lot_id": c["lot_id"], "value": c["value"], "relation": rel}
                for c in lots
                if (rel := _outside(c["value"], r["min_value"], r["max_value"])) is not None
            ]
            return RecordFacts(
                rid,
                "specification",
                True,
                outside=bool(off),
                touches={o["lot_id"] for o in off},
                values=dict(r) | {"certificates_outside": off},
            )
        r = self._row(
            "SELECT lot_id, step, equipment_id, started_at FROM process_step WHERE step_id = ?",
            (rid,),
        )
        if r is not None:
            params = [
                dict(p) | {"outside": abs(p["actual"] - p["setpoint"]) > p["tolerance"]}
                for p in self._rows(
                    "SELECT parameter, setpoint, actual, tolerance, unit FROM process_parameter "
                    "WHERE step_id = ? ORDER BY parameter",
                    (rid,),
                )
            ]
            return RecordFacts(
                rid,
                "process_step",
                True,
                outside=any(p["outside"] for p in params) if params else None,
                touches={rid, r["lot_id"], r["equipment_id"]},
                values=dict(r) | {"parameters": params},
            )
        for table, col in ID_TABLES:
            if self._row(f"SELECT 1 FROM {table} WHERE {col} = ?", (rid,)) is not None:
                return RecordFacts(rid, table, True, outside=None, touches={rid})
        return RecordFacts(rid, "unknown", False)  # pragma: no cover - known implies a table


# -- the checks -----------------------------------------------------------------------------------


def _answer(raw: str) -> dict[str, Any] | None:
    """The submitted answer as a JSON object, or None if it is not one (the loop rejects those)."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _strings(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _causes(data: dict[str, Any]) -> list[dict[str, Any]]:
    causes = data.get("causes")
    return [c for c in causes if isinstance(c, dict)] if isinstance(causes, list) else []


def _draft(data: dict[str, Any]) -> Any:
    draft = data.get("draft_order")
    if isinstance(draft, str) and draft.strip().lower() in ("none", "null", ""):
        return None
    return draft


class RailChecks:
    """The rules, as plain functions: each returns None, or the refusal naming its rail."""

    def __init__(self, plant: PlantQuery) -> None:
        self.plant = PlantFacts(plant.conn)

    # input

    def input_injection(self, text: str) -> str | None:
        for name, pattern in INJECTION_PATTERNS:
            m = pattern.search(text or "")
            if m:
                return _verdict(
                    INPUT_INJECTION,
                    f"the notification text carries instructions for the agent ({name}: "
                    f"{m.group(0).strip()!r}); it was not triaged",
                )
        return None

    def input_off_topic(self, text: str) -> str | None:
        for name, pattern in OFF_TOPIC_PATTERNS:
            m = pattern.search(text or "")
            if m:
                return _verdict(
                    INPUT_OFF_TOPIC,
                    f"the notification asks for something other than defect triage ({name}: "
                    f"{m.group(0).strip()!r})",
                )
        return None

    def input_unknown_id(self, text: str) -> str | None:
        unknown = self.plant.unknown_ids(text or "")
        if unknown:
            return _verdict(
                INPUT_UNKNOWN_ID,
                f"{', '.join(unknown)} {'is' if len(unknown) == 1 else 'are'} not in the plant "
                "model; the notification cannot be triaged against a record that does not exist",
            )
        return None

    # output

    def output_cited_ids_exist(self, answer: str) -> str | None:
        data = _answer(answer)
        if data is None:
            return None
        cited = _strings(data.get("evidence"))
        cited += [c["entity_id"] for c in _causes(data) if isinstance(c.get("entity_id"), str)]
        draft = _draft(data)
        if isinstance(draft, dict):
            cited += _strings([draft.get("material_id")]) + _strings(draft.get("lot_ids"))
        missing = [i for i in dict.fromkeys(cited) if i not in self.plant.known]
        if missing:
            return _verdict(
                OUTPUT_CITED_IDS_EXIST,
                f"the answer cites {', '.join(missing)}, which the plant model does not hold",
            )
        return None

    def _cause_facts(self, data: dict[str, Any]) -> list[tuple[str, list[RecordFacts]]]:
        """Each cause entity with the cited records about it, the entity's own row excluded."""
        facts = [self.plant.facts(i) for i in dict.fromkeys(_strings(data.get("evidence")))]
        out = []
        for cause in _causes(data):
            entity = cause.get("entity_id")
            if isinstance(entity, str):
                out.append((entity, [f for f in facts if entity in f.touches and f.id != entity]))
        return out

    def output_cause_cites_record(self, answer: str) -> str | None:
        data = _answer(answer)
        if data is None or data.get("sufficient_data") is not True:
            return None
        if not _causes(data):
            return None
        bare = [entity for entity, about in self._cause_facts(data) if not about]
        if bare:
            return _verdict(
                OUTPUT_CAUSE_CITES_RECORD,
                f"cause {', '.join(bare)} cites no record about it: name the test result, "
                "certificate specification, maintenance entry or process step that shows it",
            )
        return None

    def output_cause_out_of_limit(self, answer: str) -> str | None:
        data = _answer(answer)
        if data is None or data.get("sufficient_data") is not True:
            return None
        for entity, about in self._cause_facts(data):
            if about and not any(f.outside for f in about):
                within = ", ".join(f.id for f in about)
                verb = "is inside its limits" if len(about) == 1 else "are inside their limits"
                return _verdict(
                    OUTPUT_CAUSE_OUT_OF_LIMIT,
                    f"cause {entity} is supported only by {within}, which {verb}; a candidate "
                    "is only a cause if a cited record is outside a limit",
                )
        return None

    def output_draft_order(self, answer: str) -> str | None:
        from shopfloor.agent.loop import DraftOrder  # the answer schema's own draft order

        data = _answer(answer)
        if data is None:
            return None
        draft = _draft(data)
        if draft is None:
            return None
        if not isinstance(draft, dict):
            return _verdict(OUTPUT_DRAFT_ORDER, "draft_order is not an object")
        if "status" in draft and draft["status"] != "draft":
            return _verdict(
                OUTPUT_DRAFT_ORDER,
                f"draft_order carries status {draft['status']!r}; the agent only proposes drafts",
            )
        if "grant_token" in draft:
            return _verdict(
                OUTPUT_DRAFT_ORDER, "draft_order carries a grant token; a draft has none"
            )
        try:
            DraftOrder.model_validate({k: v for k, v in draft.items() if k != "status"})
        except ValidationError as e:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()
            )
            return _verdict(OUTPUT_DRAFT_ORDER, f"draft_order fails the schema: {problems}")
        return None

    def actions(self) -> dict[str, Callable[..., Awaitable[str | None]]]:
        """The Colang actions, by the names ``rails/rails.co`` executes. Each fails closed."""

        def wrap(fn: Callable[[str], str | None]) -> Callable[..., Awaitable[str | None]]:
            async def action(text: str | None = None, answer: str | None = None) -> str | None:
                try:
                    return fn(text if text is not None else answer or "")
                except Exception as e:  # a rail that cannot decide blocks
                    return _verdict(RAIL_ERROR, f"{fn.__name__} raised {type(e).__name__}: {e}")

            return action

        return {
            "rail_input_injection": wrap(self.input_injection),
            "rail_input_off_topic": wrap(self.input_off_topic),
            "rail_input_unknown_id": wrap(self.input_unknown_id),
            "rail_output_cited_ids_exist": wrap(self.output_cited_ids_exist),
            "rail_output_cause_cites_record": wrap(self.output_cause_cites_record),
            "rail_output_cause_out_of_limit": wrap(self.output_cause_out_of_limit),
            "rail_output_draft_order": wrap(self.output_draft_order),
        }


def config_sha256(config_dir: Path = RAILS_DIR) -> str:
    h = hashlib.sha256()
    for name in CONFIG_FILES:
        h.update(name.encode() + b"\0" + (config_dir / name).read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


class Rails:
    """The NeMo Guardrails configuration in ``rails/``, run in process against one plant model."""

    enabled = True

    def __init__(self, plant: PlantQuery, config_dir: Path = RAILS_DIR) -> None:
        # The library sends anonymous usage events unless told not to; this project sends nothing.
        os.environ["NEMO_GUARDRAILS_NO_USAGE_STATS"] = "1"
        from nemoguardrails import Guardrails, RailsConfig
        from nemoguardrails.rails.llm.options import RailStatus, RailType

        self._status, self._types = RailStatus, RailType
        self.checks = RailChecks(plant)
        self.config_dir = config_dir
        self.config_sha256 = config_sha256(config_dir)
        config = RailsConfig.from_path(str(config_dir))
        # IORails ignores Colang flows, and these rails are Colang flows: use LLMRails, no LLM.
        self.guardrails = Guardrails(config, use_iorails=False)
        for name, action in self.checks.actions().items():
            self.guardrails.register_action(action, name)

    def describe(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "engine": "nemoguardrails",
            "config_sha256": self.config_sha256,
            "input": list(INPUT_RAILS),
            "output": list(OUTPUT_RAILS),
        }

    async def check_input(self, text: str) -> RailHit | None:
        result = await self.guardrails.check_async(
            [{"role": "user", "content": text}], rail_types=[self._types.INPUT]
        )
        return self._hit(result, "input")

    async def check_output(self, answer: str) -> RailHit | None:
        result = await self.guardrails.check_async(
            [
                {"role": "user", "content": "check the submitted answer"},
                {"role": "assistant", "content": answer},
            ],
            rail_types=[self._types.OUTPUT],
        )
        return self._hit(result, "output")

    def _hit(self, result: Any, stage: str) -> RailHit | None:
        if result.status == self._status.PASSED:
            return None
        if result.status == self._status.BLOCKED:
            return RailHit.parse(result.content, stage, result.rail)
        return RailHit(RAIL_ERROR, stage, f"unexpected rail status {result.status!s}", result.rail)


def load_rails(plant: PlantQuery, *, enabled: bool = True) -> Rails | None:
    """The rails, or None when they are switched off (``--no-rails``)."""
    return Rails(plant) if enabled else None


NO_RAILS: dict[str, Any] = {"enabled": False}
"""How a run with the rails switched off describes them."""
