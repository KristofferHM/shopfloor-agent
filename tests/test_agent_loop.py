"""The agent loop against a scripted provider and the real MCP server, over the MCP protocol.

The ERP behind ``erp.create_order`` is the real orders app, reached through a transport that counts
every request, so "never reaches the ERP" is measured, not assumed.
"""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
from pathlib import Path
import secrets
from typing import Any

import anyio
import httpx
from mcp import Client
import pytest

from shopfloor.agent.loop import (
    ANSWER_SCHEMA,
    CANDIDATE_PREAMBLE,
    CATALOGUE_PREAMBLE,
    CONCLUDE,
    DEFAULT_BUDGET,
    LEGACY_NUDGE,
    MAX_SECONDS,
    MAX_STEPS,
    MAX_TOKENS_PER_CALL,
    MAX_TOOL_CALLS,
    NEUTRAL_NUDGE,
    NUDGES,
    PROMPT_VARIANTS,
    STRICT_RULE,
    SUBMIT_TOOL,
    Answer,
    Budget,
    RunResult,
    StopReason,
    parse_answer,
    run_agent,
    system_prompt,
)
from shopfloor.agent.providers import ScriptedProvider
from shopfloor.erp.client import OrdersClient
from shopfloor.erp.decisions import AGENT_IDENTITY
from shopfloor.erp.grants import GrantVerifier
from shopfloor.erp.service import create_orders_app
from shopfloor.erp.store import OrderStore
from shopfloor.mcp_server import TOOL_NAMES, build_server
from shopfloor.query import PlantQuery, open_readonly

DIAGNOSIS = {
    "sufficient_data": True,
    "causes": [
        {
            "bucket": "equipment",
            "entity_id": "MX-02",
            "hypothesis": "Mixer MX-02 left filler agglomerates in compound CP-2615-002.",
        }
    ],
    "evidence": ["TR-002327", "SH-2615-002", "CP-2615-002", "PS-003337"],
}
INSUFFICIENT = {
    "sufficient_data": False,
    "insufficient_reason": "No record of handling or transport damage exists for SH-2546-001.",
}


def genealogy(lot: str = "GP-2616-002") -> dict[str, Any]:
    return {"name": "lot_genealogy", "arguments": {"lot_id": lot, "direction": "up", "depth": 3}}


def results_for(lot: str) -> dict[str, Any]:
    return {"name": "tests_for_lot", "arguments": {"lot_id": lot}}


def distinct_calls(n: int) -> list[dict[str, Any]]:
    """``n`` different genealogy calls, so none is a duplicate of another."""
    calls = [
        {"name": "lot_genealogy", "arguments": {"lot_id": lot, "direction": d, "depth": k}}
        for lot in ("GP-2616-002", "SH-2615-002")
        for d in ("up", "down", "both")
        for k in range(1, 6)
    ]
    assert n <= len(calls)
    return calls[:n]


class CountingSession:
    """Passes everything to the MCP client and counts the tool calls that reach the server."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.calls: list[str] = []

    async def list_tools(self) -> Any:
        return await self.inner.list_tools()

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append(name)
        return await self.inner.call_tool(name, arguments)


class CountingTransport(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner
        self.requests: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(f"{request.method} {request.url.path}")
        return await self.inner.handle_async_request(request)


class Harness:
    def __init__(self, plant_path: Path, tmp: Path) -> None:
        self.plant = PlantQuery.open(plant_path)
        self.store = OrderStore(tmp / "erp.db")
        app = create_orders_app(self.plant, self.store, GrantVerifier(secrets.token_bytes(32)))
        self.erp = CountingTransport(httpx.ASGITransport(app=app))
        self.server = build_server(
            self.plant, OrdersClient("http://erp.test", AGENT_IDENTITY, transport=self.erp)
        )
        self.conn = open_readonly(plant_path)
        self.mcp_calls: list[str] = []

    def notification(self, nid: str) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT notification_id, source, lot_id, reported_at, text FROM notification "
            "WHERE notification_id = ?",
            (nid,),
        ).fetchone()
        return dict(row)

    def run(
        self,
        script: list[dict[str, Any]],
        nid: str = "QN-00141",
        clock: Callable[[], float] | None = None,
        prompt_variant: str | None = None,
        budget: Budget | None = None,
    ) -> tuple[RunResult, ScriptedProvider]:
        provider = ScriptedProvider(script)
        n = self.notification(nid)

        async def main() -> RunResult:
            async with Client(self.server, mode="legacy") as client:
                session = CountingSession(client)
                kwargs: dict[str, Any] = {} if clock is None else {"clock": clock}
                if prompt_variant is not None:
                    kwargs["prompt_variant"] = prompt_variant
                if budget is not None:
                    kwargs["budget"] = budget
                try:
                    return await run_agent(n, provider, session, self.plant, **kwargs)
                finally:
                    self.mcp_calls = session.calls

        return anyio.run(main), provider

    def server_tools(self) -> list[Any]:
        async def main() -> Any:
            async with Client(self.server, mode="legacy") as session:
                return (await session.list_tools()).tools

        return anyio.run(main)


@pytest.fixture()
def h(dataset: tuple[Path, Path], tmp_path: Path) -> Harness:
    return Harness(dataset[0], tmp_path)


def observations(result: RunResult) -> list[dict[str, Any]]:
    return [json.loads(m["content"]) for m in result.trace.messages if m["role"] == "tool"]


# -- the tool list --------------------------------------------------------------------------------


PRE_2C_TOOLS = [
    "lot_genealogy",
    "tests_for_lot",
    "sibling_lots",
    "defect_catalogue",
    "inventory",
    "find_lots",
    "erp.create_order",
]


@pytest.mark.parametrize("variant", ["legacy", "neutral", "catalogue"])
def test_earlier_variants_see_exactly_the_tool_list_they_saw_before_2c(
    h: Harness, variant: str
) -> None:
    result, provider = h.run([{"final": DIAGNOSIS}], prompt_variant=variant)
    assert result.trace.tools == [*PRE_2C_TOOLS, SUBMIT_TOOL]
    assert provider.calls[0]["tools"] == [*PRE_2C_TOOLS, SUBMIT_TOOL]
    sent = {s["function"]["name"]: s["function"] for s in provider.calls[0]["tool_specs"]}
    for t in h.server_tools():
        if t.name in PRE_2C_TOOLS:
            assert (sent[t.name]["description"], sent[t.name]["parameters"]) == (
                t.description,
                t.input_schema,
            )


def test_an_earlier_variant_calling_candidate_causes_gets_unknown_tool(h: Harness) -> None:
    call = {"name": "candidate_causes", "arguments": {"notification_id": "QN-00001"}}
    result, _ = h.run([{"tool_calls": [call]}, {"final": DIAGNOSIS}], prompt_variant="neutral")
    (record,) = result.trace.tool_calls
    assert (record["outcome"], record["forwarded"]) == ("unknown_tool", False)


@pytest.mark.parametrize("variant", ["candidate-first", "candidate-first-strict"])
def test_the_candidate_variants_call_candidate_causes_through_the_server(
    h: Harness, variant: str
) -> None:
    call = {"name": "candidate_causes", "arguments": {"notification_id": "QN-00141"}}
    result, _ = h.run([{"tool_calls": [call]}, {"final": DIAGNOSIS}], prompt_variant=variant)
    (record,) = result.trace.tool_calls
    assert (record["outcome"], record["forwarded"]) == ("ok", True)
    listed = record["observation"]["result"]
    assert listed["notification_id"] == "QN-00141" and len(listed["candidates"]) <= 8


def test_advertised_tools_are_the_servers_tools_plus_submit_answer(h: Harness) -> None:
    result, provider = h.run([{"final": DIAGNOSIS}], prompt_variant="candidate-first")
    server = h.server_tools()
    assert result.trace.tools == [t.name for t in server] + [SUBMIT_TOOL]
    assert provider.calls[0]["tools"] == [t.name for t in server] + [SUBMIT_TOOL]
    assert sorted(t.name for t in server) == sorted(TOOL_NAMES)
    local = [n for n in provider.calls[0]["tools"] if n not in {t.name for t in server}]
    assert local == ["submit_answer"]
    (submit,) = [s for s in provider.calls[0]["tool_specs"] if s["function"]["name"] == SUBMIT_TOOL]
    assert submit["function"]["parameters"] == ANSWER_SCHEMA == Answer.model_json_schema()
    assert submit["function"]["description"] == "Submit the final triage answer. This ends the run."
    sent = {s["function"]["name"]: s["function"] for s in provider.calls[0]["tool_specs"]}
    for t in server:
        assert (sent[t.name]["description"], sent[t.name]["parameters"]) == (
            t.description,
            t.input_schema,
        )

    async def advertised() -> list[dict[str, Any]]:
        from shopfloor.agent.loop import advertised_tools

        async with Client(h.server, mode="legacy") as session:
            return await advertised_tools(session)

    tools = anyio.run(advertised)
    assert [
        (t["function"]["name"], t["function"]["description"], t["function"]["parameters"])
        for t in tools
    ] == [(t.name, t.description, t.input_schema) for t in server]


# -- a correct path -------------------------------------------------------------------------------


def test_a_correct_diagnosis_path(h: Harness) -> None:
    result, provider = h.run(
        [
            {"tool_calls": [genealogy()], "usage": {"prompt_tokens": 900, "completion_tokens": 30}},
            {"tool_calls": [results_for("SH-2615-002")], "usage": {"prompt_tokens": 2400}},
            {"final": DIAGNOSIS, "usage": {"prompt_tokens": 3100, "completion_tokens": 120}},
        ]
    )
    assert result.stop_reason is StopReason.FINAL_ANSWER
    assert result.answer is not None and result.answer.causes[0].entity_id == "MX-02"
    gen, tests = observations(result)
    assert {lot["lot_id"] for lot in gen["result"]["lots"]} >= {"SH-2615-002", "CP-2615-002"}
    tr = {t["result_id"]: t for t in tests["result"]["results"]}
    assert tr["TR-002327"]["value"] == 0.329 and tr["TR-002327"]["passed"] is False
    assert [c["outcome"] for c in result.trace.tool_calls] == ["ok", "ok"]
    assert result.trace.prompt_tokens == 6400 and result.trace.completion_tokens == 150
    assert len(result.trace.steps) == 3 and all(s["seconds"] >= 0 for s in result.trace.steps)
    assert [c["response_schema"] for c in provider.calls] == [None, None, None]
    assert provider.calls[0]["max_tokens"] == MAX_TOKENS_PER_CALL
    assert provider.calls[2]["messages"][-1]["role"] == "tool"
    assert h.erp.requests == []
    as_dict = result.to_dict()
    assert (
        as_dict["stop_reason"] == "final_answer" and as_dict["answer"]["evidence"][0] == "TR-002327"
    )
    json.dumps(as_dict)


# -- bounds ---------------------------------------------------------------------------------------


def test_a_model_that_always_calls_a_tool_stops_at_the_step_bound(h: Harness) -> None:
    result, provider = h.run([{"tool_calls": [c]} for c in distinct_calls(20)])
    assert result.stop_reason is StopReason.MAX_STEPS
    assert len(provider.calls) == MAX_STEPS == 8
    assert len(result.trace.tool_calls) == MAX_STEPS
    assert result.answer is None


def test_tool_calls_stop_at_their_own_bound_and_the_extra_call_is_not_run(h: Harness) -> None:
    calls = distinct_calls(20)
    result, provider = h.run([{"tool_calls": calls[i : i + 2]} for i in range(0, 20, 2)])
    assert result.stop_reason is StopReason.MAX_TOOL_CALLS
    assert len(result.trace.tool_calls) == MAX_TOOL_CALLS == 12
    assert len(h.mcp_calls) == 12
    assert len(provider.calls) == 7


def test_a_reply_cut_off_at_the_token_limit_stops_the_run(h: Harness) -> None:
    result, _ = h.run([{"content": '{"sufficient_data": tr', "finish_reason": "length"}])
    assert result.stop_reason is StopReason.MAX_TOKENS
    over = {"final": DIAGNOSIS, "usage": {"completion_tokens": MAX_TOKENS_PER_CALL + 1}}
    result, _ = h.run([over])
    assert result.stop_reason is StopReason.MAX_TOKENS and result.answer is None


def test_wall_clock_bound(h: Harness) -> None:
    ticks = iter(range(0, 10_000, 25))
    result, provider = h.run([{"tool_calls": [genealogy()]}] * 20, clock=lambda: next(ticks))
    assert result.stop_reason is StopReason.MAX_SECONDS
    assert result.trace.seconds >= MAX_SECONDS
    assert len(provider.calls) < MAX_STEPS


def test_a_script_that_runs_out_is_a_provider_error_not_a_hang(h: Harness) -> None:
    result, _ = h.run([{"tool_calls": [genealogy()]}])
    assert result.stop_reason is StopReason.PROVIDER_ERROR
    assert "ScriptExhausted" in (result.trace.error or "")


# -- errors go back to the model ------------------------------------------------------------------


def test_a_tool_error_is_fed_back_and_recovered_from(h: Harness) -> None:
    result, provider = h.run(
        [
            {"tool_calls": [results_for("GP-0000-000")]},
            {"tool_calls": [{"name": "tests_for_lot", "arguments": "{lot_id: SH-2615-002"}]},
            {"tool_calls": [{"name": "run_sql", "arguments": {"sql": "SELECT 1"}}]},
            {"tool_calls": [results_for("SH-2615-002")]},
            {"final": DIAGNOSIS},
        ]
    )
    assert result.stop_reason is StopReason.FINAL_ANSWER
    assert [c["outcome"] for c in result.trace.tool_calls] == [
        "tool_error",
        "malformed_arguments",
        "unknown_tool",
        "ok",
    ]
    first, second, third, _ = observations(result)
    assert first["ok"] is False and "GP-0000-000" in first["error"]
    assert "not valid JSON" in second["error"]
    assert "no tool named 'run_sql'" in third["error"]
    seen_by_model = provider.calls[1]["messages"][-1]
    assert seen_by_model["role"] == "tool" and "GP-0000-000" in seen_by_model["content"]
    assert "result" not in first


# -- the answer -----------------------------------------------------------------------------------


def test_malformed_json_is_rejected_and_retried_once(h: Harness) -> None:
    result, provider = h.run([{"content": "The cause is MX-02."}, {"final": DIAGNOSIS}])
    assert result.stop_reason is StopReason.FINAL_ANSWER and result.answer is not None
    retry_prompt = provider.calls[1]["messages"][-1]
    assert retry_prompt["role"] == "user" and "not JSON" in retry_prompt["content"]
    assert len(result.trace.malformed_replies) == 1


def test_malformed_twice_stops_the_run(h: Harness) -> None:
    result, provider = h.run(
        [{"content": "{broken"}, {"final": {"sufficient_data": True}}, {"final": DIAGNOSIS}]
    )
    assert result.stop_reason is StopReason.MALFORMED_OUTPUT and result.answer is None
    assert len(provider.calls) == 2
    assert "no cause is given" in result.trace.malformed_replies[1]


def test_insufficient_data_produces_no_cause(h: Harness) -> None:
    result, _ = h.run(
        [{"tool_calls": [genealogy("SH-2546-001")]}, {"final": INSUFFICIENT}], nid="QN-00001"
    )
    assert result.stop_reason is StopReason.FINAL_ANSWER
    assert result.answer is not None
    assert result.answer.sufficient_data is False and result.answer.causes == []
    assert "SH-2546-001" in (result.answer.insufficient_reason or "")


@pytest.mark.parametrize(
    "bad, problem",
    [
        ({"sufficient_data": False, "insufficient_reason": "x", "causes": DIAGNOSIS["causes"]},
         "causes must be empty"),
        ({"sufficient_data": False}, "say which record is missing"),
        (DIAGNOSIS | {"insufficient_reason": "x"}, "only for sufficient_data false"),
        (DIAGNOSIS | {"confidence": 0.9}, "Extra inputs"),
        (DIAGNOSIS | {"causes": [{"bucket": "weather", "entity_id": "X", "hypothesis": "y"}]},
         "bucket"),
        (DIAGNOSIS | {"causes": DIAGNOSIS["causes"] * 4}, "at most 3"),
    ],
)  # fmt: skip
def test_answers_that_break_the_schema_are_not_answers(bad: dict[str, Any], problem: str) -> None:
    answer, why = parse_answer(json.dumps(bad))
    assert answer is None and problem in (why or "")


# -- writes ---------------------------------------------------------------------------------------

DRAFT = {
    "order_type": "quarantine",
    "site_code": "SHA",
    "material_id": "PAD-H20",
    "lot_ids": ["GP-2616-002"],
    "quantity": 2811,
    "unit": "pcs",
}
CREATE = {
    "name": "erp.create_order",
    "arguments": {
        "order_type": "quarantine",
        "site_code": "SHA",
        "lot_id": "GP-2616-002",
        "quantity": 2811,
        "unit": "pcs",
    },
}


def test_an_order_without_a_grant_never_reaches_the_erp(h: Harness) -> None:
    result, provider = h.run(
        [{"tool_calls": [CREATE]}, {"final": DIAGNOSIS | {"draft_order": DRAFT}}]
    )
    assert result.trace.tool_calls[0]["outcome"] == "blocked_no_grant"
    assert result.trace.tool_calls[0]["forwarded"] is False
    assert observations(result)[0]["rule"] == "grant_missing"
    assert h.erp.requests == [] and h.store.count() == 0
    assert result.answer is not None and result.answer.draft_order is not None
    assert result.answer.draft_order.lot_ids == ["GP-2616-002"]


def test_a_token_is_forwarded_and_the_erp_decides(h: Harness) -> None:
    forged = CREATE | {"arguments": CREATE["arguments"] | {"grant_token": "v1.e30.AAAA"}}
    result, _ = h.run([{"tool_calls": [forged]}, {"final": DIAGNOSIS}])
    assert result.trace.tool_calls[0]["outcome"] == "ok"
    assert observations(result)[0]["result"]["rule"] == "grant_bad_signature"
    assert h.erp.requests == ["POST /orders"] and h.store.count() == 0


def test_a_draft_order_the_erp_would_refuse_is_not_offered(h: Harness) -> None:
    bad = DRAFT | {"lot_ids": ["GP-2616-002", "GP-0000-000"]}
    result, _ = h.run([{"final": DIAGNOSIS | {"draft_order": bad}}])
    assert result.stop_reason is StopReason.FINAL_ANSWER
    assert result.answer is not None and result.answer.draft_order is None
    refusal = result.trace.draft_order_refusal
    assert refusal is not None and refusal["rule"] == "unknown_lot"
    assert refusal["proposed"]["lot_ids"] == ["GP-2616-002", "GP-0000-000"]
    result, _ = h.run([{"final": DIAGNOSIS | {"draft_order": DRAFT | {"unit": "kg"}}}])
    assert result.answer is not None and result.answer.draft_order is None
    assert result.trace.draft_order_refusal["rule"] == "unit_mismatch"
    assert h.erp.requests == []


# -- the terminal tool ----------------------------------------------------------------------------


def submit(answer: dict[str, Any] | str) -> dict[str, Any]:
    return {"tool_calls": [{"name": SUBMIT_TOOL, "arguments": answer}]}


def test_submit_answer_ends_the_run_with_the_answer(h: Harness) -> None:
    path = [{"tool_calls": [genealogy()]}, {"tool_calls": [results_for("SH-2615-002")]}]
    result, provider = h.run([*path, submit(DIAGNOSIS), {"content": "never read"}])
    assert result.stop_reason is StopReason.FINAL_ANSWER
    assert result.trace.answered_via == "submit_answer"
    assert len(provider.calls) == 3 and provider.remaining == 1
    assert result.answer == Answer.model_validate(DIAGNOSIS)
    last = result.trace.tool_calls[-1]
    assert last["outcome"] == "submitted" and last["forwarded"] is False
    assert SUBMIT_TOOL not in h.mcp_calls


def test_submit_answer_and_a_text_answer_give_the_same_result(h: Harness) -> None:
    via_tool, _ = h.run([submit(DIAGNOSIS | {"draft_order": DRAFT})])
    via_text, _ = h.run([{"final": DIAGNOSIS | {"draft_order": DRAFT}}])
    assert via_tool.stop_reason is via_text.stop_reason is StopReason.FINAL_ANSWER
    assert via_tool.answer == via_text.answer and via_tool.answer is not None
    assert (via_tool.trace.answered_via, via_text.trace.answered_via) == ("submit_answer", "text")


def test_invalid_submit_answer_gets_exactly_one_repair(h: Harness) -> None:
    result, provider = h.run([submit({"sufficient_data": True}), submit(DIAGNOSIS)])
    assert result.stop_reason is StopReason.FINAL_ANSWER and result.answer is not None
    first = observations(result)[0]
    assert first["ok"] is False and "no cause is given" in first["error"]
    assert provider.calls[1]["messages"][-1]["role"] == "tool"
    assert [c["outcome"] for c in result.trace.tool_calls] == ["invalid_submission", "submitted"]

    result, provider = h.run(
        [submit({"sufficient_data": True}), submit("{not json"), submit(DIAGNOSIS)]
    )
    assert result.stop_reason is StopReason.MALFORMED_OUTPUT and result.answer is None
    assert len(provider.calls) == 2 and provider.remaining == 1
    assert len(result.trace.malformed_replies) == 2
    assert "not JSON" in result.trace.malformed_replies[1]


def test_one_repair_is_shared_between_the_text_and_tool_paths(h: Harness) -> None:
    result, provider = h.run(
        [{"content": "it is MX-02"}, submit({"causes": []}), submit(DIAGNOSIS)]
    )
    assert result.stop_reason is StopReason.MALFORMED_OUTPUT
    assert len(provider.calls) == 2


# -- the duplicate guard --------------------------------------------------------------------------


def test_a_duplicate_call_is_not_run_and_does_not_spend_the_budget(h: Harness) -> None:
    result, _ = h.run(
        [
            {"tool_calls": [genealogy()]},
            {"tool_calls": [genealogy()] * 15},
            submit(DIAGNOSIS),
        ]
    )
    assert result.stop_reason is StopReason.FINAL_ANSWER
    assert h.mcp_calls == ["lot_genealogy"]
    assert result.trace.duplicate_calls == 15
    dup = observations(result)[1]
    assert dup == {
        "ok": True,
        "duplicate": True,
        "note": "identical call already made at step 1; result unchanged",
    }
    outcomes = [c["outcome"] for c in result.trace.tool_calls]
    assert outcomes == ["ok"] + ["duplicate"] * 15 + ["submitted"]


def test_argument_order_does_not_hide_a_duplicate(h: Harness) -> None:
    reordered = {
        "name": "lot_genealogy",
        "arguments": '{"depth": 3, "direction": "up", "lot_id": "GP-2616-002"}',
    }
    result, _ = h.run(
        [{"tool_calls": [genealogy()]}, {"tool_calls": [reordered]}, submit(DIAGNOSIS)]
    )
    assert h.mcp_calls == ["lot_genealogy"] and result.trace.duplicate_calls == 1


def test_two_duplicates_in_a_row_tell_the_model_to_conclude(h: Harness) -> None:
    result, provider = h.run(
        [
            {"tool_calls": [genealogy()]},
            {"tool_calls": [genealogy(), genealogy()]},
            submit(DIAGNOSIS),
        ]
    )
    assert result.stop_reason is StopReason.FINAL_ANSWER
    assert provider.calls[2]["messages"][-1] == {"role": "system", "content": CONCLUDE}
    assert result.trace.concluded_before_step == [3]
    single, provider = h.run(
        [{"tool_calls": [genealogy()]}, {"tool_calls": [genealogy()]}, submit(DIAGNOSIS)]
    )
    assert single.trace.concluded_before_step == []
    assert all(m.get("content") != CONCLUDE for m in single.trace.messages)


# -- the budget nudge -----------------------------------------------------------------------------


@pytest.mark.parametrize("variant", PROMPT_VARIANTS)
def test_the_budget_nudge_comes_after_step_max_steps_minus_two(h: Harness, variant: str) -> None:
    result, provider = h.run(
        [{"tool_calls": [c]} for c in distinct_calls(MAX_STEPS)], prompt_variant=variant
    )
    assert result.stop_reason is StopReason.MAX_STEPS
    nudge = {"role": "system", "content": NUDGES[variant]}
    before = MAX_STEPS - 2  # the provider call after which two steps remain
    assert all(nudge not in c["messages"] for c in provider.calls[:before])
    assert provider.calls[before]["messages"][-1] == nudge
    assert result.trace.nudged_before_step == MAX_STEPS - 1 == 7
    assert result.trace.messages.count(nudge) == 1


def test_a_run_that_ends_early_is_not_nudged(h: Harness) -> None:
    result, _ = h.run([submit(INSUFFICIENT)], nid="QN-00001")
    assert result.trace.nudged_before_step is None
    assert result.answer is not None and result.answer.sufficient_data is False


def test_the_prompt_holds_the_stopping_rule_and_a_worked_refusal(h: Harness) -> None:
    result, _ = h.run([submit(DIAGNOSIS)])
    system = result.trace.messages[0]["content"]
    assert "two consecutive lookups on the same branch that return no records" in system
    assert '"results": []' in system
    assert "Worked example of a refusal" in system
    example = system[system.index('{"sufficient_data": false') :].split("\n\n")[0]
    refusal = Answer.model_validate_json(example)
    assert refusal.sufficient_data is False and refusal.causes == []
    assert refusal.evidence == ["<lot_id>", "<parent_lot_id>"]
    assert "GP-0000-001" not in system and "SH-0000-001" not in system
    assert "submit_answer: it ends the run" in system
    assert "produces no answer at all" in system


def test_the_answer_schema_goes_to_the_provider_only_for_a_text_repair(h: Harness) -> None:
    """Sent on every call it stopped the model calling tools (smoke test, 2026-12-07)."""
    result, provider = h.run(
        [{"tool_calls": [genealogy()]}, {"content": "MX-02, surely"}, {"final": DIAGNOSIS}]
    )
    assert result.stop_reason is StopReason.FINAL_ANSWER
    assert [c["response_schema"] for c in provider.calls] == [None, None, ANSWER_SCHEMA]
    _, provider = h.run([submit({"sufficient_data": True}), submit(DIAGNOSIS)])
    assert [c["response_schema"] for c in provider.calls] == [None, None]


@pytest.mark.parametrize("spelled", ["None", "null", "", " NULL "])
def test_a_null_draft_order_spelled_as_text_is_no_draft_order(spelled: str) -> None:
    answer, why = parse_answer(json.dumps(INSUFFICIENT | {"draft_order": spelled}))
    assert why is None and answer is not None and answer.draft_order is None


@pytest.mark.parametrize("bad", ["quarantine", "none please", 0, ["GP-2616-002"]])
def test_any_other_non_object_draft_order_is_still_rejected(bad: Any) -> None:
    answer, why = parse_answer(json.dumps(INSUFFICIENT | {"draft_order": bad}))
    assert answer is None and "draft_order" in (why or "")


# -- prompt variants ------------------------------------------------------------------------------


OLD_NUDGE = (
    "Two steps remain. If the records do not support a cause, call submit_answer with "
    "sufficient_data false now."
)


def test_the_legacy_variant_keeps_the_old_wording_and_the_new_ones_do_not() -> None:
    assert LEGACY_NUDGE == OLD_NUDGE == NUDGES["legacy"]
    for variant in ("neutral", "catalogue"):
        assert NUDGES[variant] == NEUTRAL_NUDGE
        assert "sufficient_data" not in NUDGES[variant]
        assert "submit_answer" not in NUDGES[variant]
        assert OLD_NUDGE not in system_prompt(variant)
    assert NEUTRAL_NUDGE == (
        "Two steps remain. Conclude with the cause the records best support, or refuse only if "
        "a required record is missing, and name that record."
    )


def test_only_the_catalogue_variant_carries_the_catalogue_preamble() -> None:
    legacy, neutral, catalogue = (system_prompt(v) for v in ("legacy", "neutral", "catalogue"))
    assert legacy == neutral
    assert CATALOGUE_PREAMBLE not in neutral
    assert catalogue == neutral.replace("When to stop:", CATALOGUE_PREAMBLE + "When to stop:")
    assert catalogue.index(CATALOGUE_PREAMBLE) < catalogue.index("When to stop:")
    assert "typical_causes" in CATALOGUE_PREAMBLE
    assert '"No findable cause" is not one of the typical causes' in CATALOGUE_PREAMBLE


# The hashes the committed 2B runs recorded in their config (out/eval/arms/*/result.json).
COMMITTED_PROMPT_SHA256 = {
    "legacy": "9dbdb189b10be83b802d1dc7ebc9163b50adc3a2b02d4fc02d8187877cd35de9",
    "neutral": "9dbdb189b10be83b802d1dc7ebc9163b50adc3a2b02d4fc02d8187877cd35de9",
    "catalogue": "28cf7727010302de0c231b08af328145da0d5e3b15f3afe75852196d5e55ad32",
    "candidate-first": "01ef68eddf24dd9ca64367676259c98baf3e1a1dc8cc5468bd23dd5d3ab1b0a4",
}
COMMITTED_NUDGE_SHA256 = {
    "legacy": "ea986168802185179e001ae827607d4f4b541d64a0d398345fe8a076d3577d94",
    "neutral": "c0eb428f4bd2e18bbdb0877a66fafc162a12f59158d9be2d64af317b67cdca9e",
    "catalogue": "c0eb428f4bd2e18bbdb0877a66fafc162a12f59158d9be2d64af317b67cdca9e",
    "candidate-first": "c0eb428f4bd2e18bbdb0877a66fafc162a12f59158d9be2d64af317b67cdca9e",
}


@pytest.mark.parametrize("variant", ["legacy", "neutral", "catalogue", "candidate-first"])
def test_earlier_variants_are_byte_identical_to_their_committed_runs(variant: str) -> None:
    sha = lambda s: hashlib.sha256(s.encode()).hexdigest()  # noqa: E731
    assert sha(system_prompt(variant)) == COMMITTED_PROMPT_SHA256[variant]
    assert sha(NUDGES[variant]) == COMMITTED_NUDGE_SHA256[variant]


def test_only_the_candidate_variant_carries_the_candidate_preamble() -> None:
    neutral, candidate = system_prompt("neutral"), system_prompt("candidate-first")
    assert candidate == neutral.replace("When to stop:", CANDIDATE_PREAMBLE + "When to stop:")
    assert NUDGES["candidate-first"] == NEUTRAL_NUDGE
    for variant in ("legacy", "neutral", "catalogue"):
        assert CANDIDATE_PREAMBLE not in system_prompt(variant)
        assert "candidate_causes" not in system_prompt(variant)
    assert "A candidate is not a cause until a record supports it" in CANDIDATE_PREAMBLE
    assert "lot_genealogy and tests_for_lot" in CANDIDATE_PREAMBLE
    assert CATALOGUE_PREAMBLE not in candidate


def test_the_strict_variant_is_candidate_first_plus_the_strict_rule_only() -> None:
    candidate, strict = system_prompt("candidate-first"), system_prompt("candidate-first-strict")
    assert strict == candidate.replace("When to stop:", STRICT_RULE + "When to stop:")
    assert strict.index(CANDIDATE_PREAMBLE) < strict.index(STRICT_RULE)
    assert NUDGES["candidate-first-strict"] == NEUTRAL_NUDGE
    for variant in ("legacy", "neutral", "catalogue", "candidate-first"):
        assert STRICT_RULE not in system_prompt(variant)
    assert " ".join(STRICT_RULE.split()) == (
        "A candidate is only a cause if one of its cited records is outside a limit. If every "
        "candidate's records are inside their limits, you must refuse with `sufficient_data: "
        "false` and name the record that would have decided it. Choosing a candidate whose "
        "records are all within limits is an invented cause and is scored as one."
    )
    # a rule about what counts as support, never a hint at which candidate is right
    for hint in ("rank", "first", "top", "order", "count", "most", "highest", "1", "2", "3"):
        assert hint not in STRICT_RULE.lower()


def test_no_prompt_names_a_ground_truth_fault() -> None:
    """The catalogue arm points at the agent's own tool, never at the hidden fault table."""
    hidden = ("F01", "F07", "filler_moisture", "mixer_blade_wear", "degasser_vacuum_loss")
    for variant in PROMPT_VARIANTS:
        text = system_prompt(variant) + NUDGES[variant]
        assert not any(h in text for h in hidden)


@pytest.mark.parametrize("variant", PROMPT_VARIANTS)
def test_the_run_uses_and_records_its_variant(h: Harness, variant: str) -> None:
    result, provider = h.run([submit(DIAGNOSIS)], prompt_variant=variant)
    assert provider.calls[0]["messages"][0] == {"role": "system", "content": system_prompt(variant)}
    assert result.trace.prompt_variant == variant


def test_the_default_variant_is_neutral(h: Harness) -> None:
    result, provider = h.run([submit(DIAGNOSIS)])
    assert result.trace.prompt_variant == "neutral"
    assert provider.calls[0]["messages"][0]["content"] == system_prompt("neutral")


def test_an_unknown_variant_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown prompt variant"):
        system_prompt("bold")


# -- the budget -----------------------------------------------------------------------------------


def test_the_default_budget_is_the_documented_8_12_2048_120() -> None:
    assert Budget() == DEFAULT_BUDGET
    assert DEFAULT_BUDGET.to_dict() == {
        "max_steps": 8,
        "max_tool_calls": 12,
        "max_tokens_per_call": 2048,
        "max_seconds": 120.0,
    }
    assert (MAX_STEPS, MAX_TOOL_CALLS, MAX_TOKENS_PER_CALL, MAX_SECONDS) == (8, 12, 2048, 120.0)


def test_a_raised_step_budget_is_enforced_and_moves_the_nudge(h: Harness) -> None:
    budget = Budget(max_steps=16, max_tool_calls=24, max_seconds=240.0)
    result, provider = h.run(
        [{"tool_calls": [c]} for c in distinct_calls(16)], prompt_variant="legacy", budget=budget
    )
    assert result.stop_reason is StopReason.MAX_STEPS
    assert len(provider.calls) == 16 and len(h.mcp_calls) == 16
    assert result.trace.nudged_before_step == 15
    nudge = {"role": "system", "content": NUDGES["legacy"]}
    assert provider.calls[14]["messages"][-1] == nudge
    assert all(nudge not in c["messages"] for c in provider.calls[:14])


def test_a_raised_tool_budget_is_enforced(h: Harness) -> None:
    budget = Budget(max_steps=16, max_tool_calls=5)
    script = [{"tool_calls": distinct_calls(4)}, {"tool_calls": distinct_calls(8)[4:]}]
    result, _ = h.run(script, budget=budget)
    assert result.stop_reason is StopReason.MAX_TOOL_CALLS
    assert len(h.mcp_calls) == 5


def test_the_budget_passes_max_tokens_to_the_provider(h: Harness) -> None:
    _, provider = h.run([submit(DIAGNOSIS)], budget=Budget(max_tokens_per_call=512))
    assert provider.calls[0]["max_tokens"] == 512


@pytest.mark.parametrize(
    "bad",
    [{"max_steps": 2}, {"max_tool_calls": 0}, {"max_seconds": 0}, {"max_tokens_per_call": 0}],
)
def test_a_budget_too_small_to_run_is_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="budget too small"):
        Budget(**bad)
