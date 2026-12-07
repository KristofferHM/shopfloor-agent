"""The provider seam. The NVIDIA provider is constructed here but never called."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
import pytest

from shopfloor.agent.providers import (
    KEY_ENV,
    MODEL_ENV,
    NvidiaProvider,
    ProviderConfigError,
    ProviderError,
    ScriptedProvider,
    ScriptError,
    ScriptExhausted,
    load_script_book,
    wire_names,
)

TOOLS = [
    {"type": "function", "function": {"name": n, "description": "", "parameters": {}}}
    for n in ("lot_genealogy", "erp.create_order")
]
FAKE_KEY = "nvapi-not-a-real-key-0123456789abcdef"


def ask(provider: Any, messages: list[dict[str, Any]] | None = None) -> Any:
    async def main() -> Any:
        return await provider.complete(
            messages or [{"role": "user", "content": "hi"}], TOOLS, {"type": "object"}, max_tokens=7
        )

    return anyio.run(main)


def test_scripted_replays_tool_calls_final_answers_and_raw_text() -> None:
    p = ScriptedProvider(
        [
            {"tool_calls": [{"name": "lot_genealogy", "arguments": {"lot_id": "GP-2616-002"}}]},
            {"tool_calls": [{"name": "lot_genealogy", "arguments": "{not json"}]},
            {"content": "I think it is the mixer."},
            {"final": {"sufficient_data": False}, "usage": {"completion_tokens": 12}},
        ]
    )
    first = ask(p)
    assert first.provider == "scripted" and first.content is None
    assert first.tool_calls[0].name == "lot_genealogy"
    assert json.loads(first.tool_calls[0].arguments) == {"lot_id": "GP-2616-002"}
    assert first.finish_reason == "tool_calls" and first.usage.completion_tokens == 0
    assert ask(p).tool_calls[0].arguments == "{not json"
    assert ask(p).content == "I think it is the mixer."
    last = ask(p)
    assert json.loads(last.content) == {"sufficient_data": False}
    assert last.usage.completion_tokens == 12 and last.response_id is None
    assert p.remaining == 0
    assert p.calls[0]["tools"] == ["lot_genealogy", "erp.create_order"]
    assert p.calls[0]["max_tokens"] == 7


def test_a_script_that_runs_out_raises_a_typed_error() -> None:
    p = ScriptedProvider([{"content": "x"}])
    ask(p)
    with pytest.raises(ScriptExhausted, match="script has 1 replies; reply 2 asked for"):
        ask(p)
    assert issubclass(ScriptExhausted, ProviderError)


@pytest.mark.parametrize(
    "script, match",
    [
        ("not a list", "list of replies"),
        ([{}], "exactly one of"),
        ([{"final": {}, "content": "x"}], "exactly one of"),
        ([{"tool_calls": []}], "non-empty list"),
        ([{"tool_calls": [{"arguments": {}}]}], "string name"),
        ([{"content": 3}], "must be a string"),
        ([{"content": "x", "provider": "nvidia"}], "unknown keys"),
        ([{"content": "x", "usage": {"cost": 1}}], "usage takes"),
    ],
)
def test_a_badly_shaped_script_is_refused(script: Any, match: str) -> None:
    with pytest.raises(ScriptError, match=match):
        ScriptedProvider(script)


def test_script_files_load(tmp_path: Path) -> None:
    one = tmp_path / "one.json"
    one.write_text(json.dumps({"replies": [{"content": "x"}]}), encoding="utf-8")
    assert ask(ScriptedProvider.from_file(one)).content == "x"
    book = tmp_path / "book.json"
    book.write_text(json.dumps({"notifications": {"QN-1": [{"content": "x"}]}}), encoding="utf-8")
    assert load_script_book(book) == {"QN-1": [{"content": "x"}]}
    book.write_text(json.dumps({"notifications": {"QN-2": [{}]}}), encoding="utf-8")
    with pytest.raises(ScriptError, match="QN-2"):
        load_script_book(book)
    book.write_text(json.dumps([]), encoding="utf-8")
    with pytest.raises(ScriptError):
        load_script_book(book)


def test_nvidia_refuses_to_construct_without_a_key() -> None:
    with pytest.raises(ProviderConfigError, match=f"{KEY_ENV} is not set"):
        NvidiaProvider({MODEL_ENV: "some/model"})
    with pytest.raises(ProviderConfigError, match=f"{KEY_ENV} is not set"):
        NvidiaProvider({KEY_ENV: "   ", MODEL_ENV: "some/model"})


def test_nvidia_refuses_to_pick_a_model_itself() -> None:
    with pytest.raises(ProviderConfigError, match=f"{MODEL_ENV} is not set"):
        NvidiaProvider({KEY_ENV: FAKE_KEY})


def test_nvidia_never_shows_its_key() -> None:
    p = NvidiaProvider({KEY_ENV: FAKE_KEY, MODEL_ENV: "some/model"})
    assert FAKE_KEY not in repr(p) and FAKE_KEY not in str(p)
    body, _ = p.build_request([{"role": "user", "content": "hi"}], TOOLS, max_tokens=5)
    assert FAKE_KEY not in json.dumps(body)


def test_nvidia_request_is_deterministic_and_names_the_model() -> None:
    p = NvidiaProvider({KEY_ENV: FAKE_KEY, MODEL_ENV: "some/model"}, seed=11)
    history = [
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "erp.create_order", "arguments": "{}"},
                }
            ],
        },
    ]
    body, from_wire = p.build_request(history, TOOLS, max_tokens=5)
    assert body["temperature"] == 0 and body["seed"] == 11 and body["model"] == "some/model"
    assert body["max_tokens"] == 5
    assert [t["function"]["name"] for t in body["tools"]] == ["lot_genealogy", "erp_create_order"]
    assert body["messages"][1]["tool_calls"][0]["function"]["name"] == "erp_create_order"
    assert history[1]["tool_calls"][0]["function"]["name"] == "erp.create_order"
    assert from_wire == {"lot_genealogy": "lot_genealogy", "erp_create_order": "erp.create_order"}


def test_nvidia_reply_parsing_maps_names_back_and_refuses_a_substituted_model() -> None:
    p = NvidiaProvider({KEY_ENV: FAKE_KEY, MODEL_ENV: "some/model"})
    data = {
        "id": "chatcmpl-1",
        "model": "some/model",
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "content": None,
                    "tool_calls": [
                        {"id": "c1", "function": {"name": "erp_create_order", "arguments": "{}"}}
                    ],
                },
            }
        ],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20},
    }
    reply = p.parse_reply(data, {"erp_create_order": "erp.create_order"})
    assert reply.tool_calls[0].name == "erp.create_order"
    assert reply.usage.prompt_tokens == 100 and reply.response_id == "chatcmpl-1"
    with pytest.raises(ProviderError, match="other/model"):
        p.parse_reply(data | {"model": "other/model"}, {})


def test_wire_names_are_one_to_one() -> None:
    assert wire_names(["a.b", "c"]) == {"a.b": "a_b", "c": "c"}
    with pytest.raises(ProviderError, match="unambiguous"):
        wire_names(["a.b", "a_b"])


# -- structured output, through an in-memory transport (no network) -------------------------------

SCHEMA = {"type": "object", "properties": {"sufficient_data": {"type": "boolean"}}}
ANSWER_TEXT = json.dumps({"sufficient_data": False, "insufficient_reason": "nothing on record"})


def completion(content: str = ANSWER_TEXT) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "model": "some/model",
        "choices": [{"finish_reason": "stop", "message": {"content": content}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }


class Endpoint:
    """Answers each request with the next (status, json) pair and keeps every request body."""

    def __init__(self, *answers: tuple[int, Any]) -> None:
        self.answers = list(answers)
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, request: Any) -> Any:
        import httpx

        self.bodies.append(json.loads(request.content))
        status, payload = self.answers.pop(0)
        return httpx.Response(status, json=payload)


def offline_provider(endpoint: Endpoint) -> NvidiaProvider:
    import httpx

    from shopfloor.agent.providers import RateLimiter

    now = [0.0]

    async def fake_sleep(seconds: float) -> None:
        now[0] += seconds

    return NvidiaProvider(
        {KEY_ENV: FAKE_KEY, MODEL_ENV: "some/model"},
        transport=httpx.MockTransport(endpoint),
        limiter=RateLimiter(clock=lambda: now[0], sleep=fake_sleep),
    )


def complete_offline(provider: NvidiaProvider) -> Any:
    async def main() -> Any:
        return await provider.complete(
            [{"role": "user", "content": "hi"}], TOOLS, SCHEMA, max_tokens=50
        )

    return anyio.run(main)


def test_response_format_is_sent_with_the_tools() -> None:
    endpoint = Endpoint((200, completion()))
    reply = complete_offline(offline_provider(endpoint))
    (body,) = endpoint.bodies
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "triage_answer", "schema": SCHEMA},
    }
    assert [t["function"]["name"] for t in body["tools"]] == ["lot_genealogy", "erp_create_order"]
    assert reply.structured_output == "json_schema" and reply.content == ANSWER_TEXT


def test_a_400_naming_response_format_is_retried_once_without_it() -> None:
    refusal = {"error": "response_format json_schema is not supported with tools"}
    endpoint = Endpoint((400, refusal), (200, completion()))
    provider = offline_provider(endpoint)
    reply = complete_offline(provider)
    assert len(endpoint.bodies) == 2
    assert "response_format" in endpoint.bodies[0] and "response_format" not in endpoint.bodies[1]
    assert endpoint.bodies[1]["model"] == endpoint.bodies[0]["model"] == "some/model"
    assert endpoint.bodies[1]["tools"] == endpoint.bodies[0]["tools"]
    assert reply.structured_output == "unsupported"
    assert provider.throttle_report()["structured_output_unsupported"] == 1


def test_the_downgrade_is_tried_only_once() -> None:
    refusal = {"error": "bad response_format"}
    endpoint = Endpoint((400, refusal), (400, refusal), (200, completion()))
    with pytest.raises(ProviderError, match="HTTP 400"):
        complete_offline(offline_provider(endpoint))
    assert len(endpoint.bodies) == 2


def test_any_other_400_is_not_retried() -> None:
    endpoint = Endpoint((400, {"error": "messages: too long"}), (200, completion()))
    with pytest.raises(ProviderError, match="HTTP 400"):
        complete_offline(offline_provider(endpoint))
    assert len(endpoint.bodies) == 1


def test_the_downgrade_is_recorded_in_the_run_trace() -> None:
    from types import SimpleNamespace

    from shopfloor.agent.loop import StopReason, run_agent

    class NoTools:
        async def list_tools(self) -> Any:
            return SimpleNamespace(tools=[])

        async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
            raise AssertionError("no tool is called")

    notification = {
        "notification_id": "QN-TEST",
        "source": "qc",
        "lot_id": "GP-0000-001",
        "reported_at": "2026-01-01T00:00:00",
        "text": "scratches",
    }
    endpoint = Endpoint(
        (200, completion("not an answer")),  # malformed text: the next call is a repair
        (400, {"error": "response_format unsupported"}),
        (200, completion()),
    )
    provider = offline_provider(endpoint)

    async def main() -> Any:
        return await run_agent(notification, provider, NoTools(), None)  # type: ignore[arg-type]

    result = anyio.run(main)
    assert result.stop_reason is StopReason.FINAL_ANSWER
    assert len(endpoint.bodies) == 3
    assert "response_format" not in endpoint.bodies[0]
    assert endpoint.bodies[1]["response_format"]["json_schema"]["schema"]["title"] == "Answer"
    assert "response_format" not in endpoint.bodies[2]
    assert [s["structured_output"] for s in result.trace.steps] == [None, "unsupported"]
    assert result.trace.structured_output == "unsupported"


def test_no_schema_means_no_response_format() -> None:
    endpoint = Endpoint((200, completion()))
    provider = offline_provider(endpoint)

    async def main() -> Any:
        return await provider.complete(
            [{"role": "user", "content": "hi"}], TOOLS, None, max_tokens=50
        )

    reply = anyio.run(main)
    assert "response_format" not in endpoint.bodies[0]
    assert reply.structured_output is None
