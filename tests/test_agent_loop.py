"""The agent loop against a scripted provider and the real MCP server, over the MCP protocol.

The ERP behind ``erp.create_order`` is the real orders app, reached through a transport that counts
every request, so "never reaches the ERP" is measured, not assumed.
"""

from __future__ import annotations

from collections.abc import Callable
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
    MAX_SECONDS,
    MAX_STEPS,
    MAX_TOKENS_PER_CALL,
    MAX_TOOL_CALLS,
    RunResult,
    StopReason,
    parse_answer,
    run_agent,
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
    ) -> tuple[RunResult, ScriptedProvider]:
        provider = ScriptedProvider(script)
        n = self.notification(nid)

        async def main() -> RunResult:
            async with Client(self.server, mode="legacy") as session:
                kwargs = {} if clock is None else {"clock": clock}
                return await run_agent(n, provider, session, self.plant, **kwargs)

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


def test_advertised_tools_are_exactly_the_servers_tools(h: Harness) -> None:
    result, provider = h.run([{"final": DIAGNOSIS}])
    server = h.server_tools()
    assert result.trace.tools == [t.name for t in server]
    assert provider.calls[0]["tools"] == [t.name for t in server]
    assert sorted(result.trace.tools) == sorted(TOOL_NAMES)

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
    assert provider.calls[0]["response_schema"] == ANSWER_SCHEMA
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
    result, provider = h.run([{"tool_calls": [genealogy()]}] * 20)
    assert result.stop_reason is StopReason.MAX_STEPS
    assert len(provider.calls) == MAX_STEPS == 8
    assert len(result.trace.tool_calls) == MAX_STEPS
    assert result.answer is None


def test_tool_calls_stop_at_their_own_bound_and_the_extra_call_is_not_run(h: Harness) -> None:
    result, provider = h.run([{"tool_calls": [genealogy(), results_for("SH-2615-002")]}] * 20)
    assert result.stop_reason is StopReason.MAX_TOOL_CALLS
    assert len(result.trace.tool_calls) == MAX_TOOL_CALLS == 12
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
