"""The provider seam: one small protocol between the agent loop and whatever produces model replies.

``complete(messages, tools, response_schema, *, max_tokens) -> ModelReply``

- :class:`ScriptedProvider` replays replies from a script. Every test and every evaluation run so
  far uses it; it makes no network call and spends no tokens.
- :class:`NvidiaProvider` talks to NVIDIA's OpenAI-compatible endpoint with ``httpx``. It refuses to
  construct without ``NVIDIA_API_KEY`` and ``NVIDIA_MODEL``, never logs or prints the key, sends
  temperature 0 and a fixed seed, and raises instead of accepting a reply from a model other than
  the one it asked for. No test calls it.

Messages use the OpenAI chat shape (``system``/``user``/``assistant``/``tool`` roles, assistant
``tool_calls`` with JSON-string ``arguments``); tool names are the MCP server's own names.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
from typing import Any, Protocol

import httpx

NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
KEY_ENV = "NVIDIA_API_KEY"
MODEL_ENV = "NVIDIA_MODEL"
DEFAULT_SEED = 7

Message = dict[str, Any]


class ProviderError(RuntimeError):
    """The provider could not produce a reply; the loop stops with ``provider_error``."""


class ScriptExhausted(ProviderError):
    """A scripted provider was asked for more replies than its script holds."""


class ScriptError(ValueError):
    """A script file or entry is not in the documented shape."""


class ProviderConfigError(RuntimeError):
    """A provider cannot be constructed from the environment it was given."""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str
    """The arguments exactly as the model produced them: a JSON object as text, or anything else."""


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass(frozen=True)
class ModelReply:
    provider: str
    model: str
    content: str | None
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage = field(default_factory=Usage)
    finish_reason: str = "stop"
    """``stop``, ``tool_calls`` or ``length`` (the reply was cut off at ``max_tokens``)."""
    response_id: str | None = None
    """The provider's own id for the reply; ``None`` for scripted replies."""


class Provider(Protocol):
    name: str
    model: str

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[Mapping[str, Any]],
        response_schema: Mapping[str, Any],
        *,
        max_tokens: int,
    ) -> ModelReply: ...


# -- scripted -------------------------------------------------------------------------------------

_REPLY_KINDS = ("tool_calls", "final", "content")


def _check_entry(i: int, entry: Any) -> None:
    if not isinstance(entry, Mapping):
        raise ScriptError(f"reply {i}: expected an object, got {type(entry).__name__}")
    kinds = [k for k in _REPLY_KINDS if k in entry]
    if len(kinds) != 1:
        raise ScriptError(f"reply {i}: needs exactly one of {', '.join(_REPLY_KINDS)}")
    unknown = set(entry) - {*_REPLY_KINDS, "usage", "finish_reason"}
    if unknown:
        raise ScriptError(f"reply {i}: unknown keys {sorted(unknown)}")
    if "tool_calls" in entry:
        calls = entry["tool_calls"]
        if not isinstance(calls, list) or not calls:
            raise ScriptError(f"reply {i}: tool_calls must be a non-empty list")
        for c in calls:
            if not isinstance(c, Mapping) or not isinstance(c.get("name"), str):
                raise ScriptError(f"reply {i}: every tool call needs a string name")
    if "content" in entry and not isinstance(entry["content"], str):
        raise ScriptError(f"reply {i}: content must be a string")
    usage = entry.get("usage", {})
    if not isinstance(usage, Mapping) or set(usage) - {"prompt_tokens", "completion_tokens"}:
        raise ScriptError(f"reply {i}: usage takes prompt_tokens and completion_tokens only")


class ScriptedProvider:
    """Replays a list of replies, one per ``complete`` call, and records what it was sent.

    Each reply is an object with exactly one of:

    - ``tool_calls``: ``[{"name": ..., "arguments": {...} or "raw text"}]``; a string is passed on
      verbatim, so a script can feed the loop arguments that are not JSON;
    - ``final``: an object, sent as the JSON text of a final answer;
    - ``content``: raw text, e.g. prose or broken JSON, to test the loop's validation;

    and optionally ``usage`` (``prompt_tokens``, ``completion_tokens``; default 0, because a script
    spends none) and ``finish_reason``. Asking for a reply after the last raises
    :class:`ScriptExhausted`.
    """

    name = "scripted"

    def __init__(self, script: Sequence[Mapping[str, Any]], model: str = "script") -> None:
        if isinstance(script, (str, bytes)) or not isinstance(script, Sequence):
            raise ScriptError("a script is a list of replies")
        for i, entry in enumerate(script):
            _check_entry(i, entry)
        self._script = list(script)
        self.model = model
        self.calls: list[dict[str, Any]] = []

    @classmethod
    def from_file(cls, path: str | Path) -> ScriptedProvider:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(data["replies"] if isinstance(data, dict) else data)

    @property
    def remaining(self) -> int:
        return len(self._script) - len(self.calls)

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[Mapping[str, Any]],
        response_schema: Mapping[str, Any],
        *,
        max_tokens: int,
    ) -> ModelReply:
        n = len(self.calls)
        if n >= len(self._script):
            raise ScriptExhausted(
                f"script has {len(self._script)} replies; reply {n + 1} asked for"
            )
        self.calls.append(
            {
                "messages": json.loads(json.dumps(list(messages))),
                "tools": [t["function"]["name"] for t in tools],
                "response_schema": response_schema,
                "max_tokens": max_tokens,
            }
        )
        entry = self._script[n]
        usage = Usage(**entry.get("usage", {}))
        if "tool_calls" in entry:
            calls = tuple(
                ToolCall(
                    id=str(c.get("id") or f"call_{n + 1}_{j + 1}"),
                    name=c["name"],
                    arguments=c["arguments"]
                    if isinstance(c.get("arguments"), str)
                    else json.dumps(c.get("arguments", {})),
                )
                for j, c in enumerate(entry["tool_calls"])
            )
            return ModelReply(
                self.name, self.model, None, calls, usage, entry.get("finish_reason", "tool_calls")
            )
        content = json.dumps(entry["final"]) if "final" in entry else entry["content"]
        return ModelReply(
            self.name, self.model, content, (), usage, entry.get("finish_reason", "stop")
        )


def load_script_book(path: str | Path) -> dict[str, list[dict[str, Any]]]:
    """Read an evaluation script: ``{"notifications": {notification_id: [reply, ...]}}``."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("notifications"), dict):
        raise ScriptError('an evaluation script is {"notifications": {id: [replies]}}')
    book = data["notifications"]
    for nid, replies in book.items():
        try:
            ScriptedProvider(replies)
        except ScriptError as e:
            raise ScriptError(f"{nid}: {e}") from e
    return book


# -- NVIDIA ---------------------------------------------------------------------------------------

_WIRE_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def wire_names(names: Sequence[str]) -> dict[str, str]:
    """Map MCP tool names to names an OpenAI-style API accepts (no dots), one to one.

    ``erp.create_order`` becomes ``erp_create_order``. A collision raises rather than guessing.
    """
    out: dict[str, str] = {}
    for name in names:
        wire = re.sub(r"[^A-Za-z0-9_-]", "_", name)
        if not _WIRE_NAME.match(wire) or wire in out.values():
            raise ProviderError(f"tool name {name!r} has no unambiguous wire name")
        out[name] = wire
    return out


class NvidiaProvider:
    """NVIDIA's hosted OpenAI-compatible chat completions API. Not called by any test.

    ``response_schema`` is not sent as ``response_format``: whether the endpoint accepts a JSON
    schema together with tools is unverified, so the schema travels in the system prompt and the
    loop validates the answer. Nothing here falls back to another model or endpoint.
    """

    name = "nvidia"

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        *,
        base_url: str = NVIDIA_BASE_URL,
        seed: int = DEFAULT_SEED,
        timeout: float = 120.0,
    ) -> None:
        env = os.environ if env is None else env
        key = env.get(KEY_ENV, "").strip()
        if not key:
            raise ProviderConfigError(
                f"{KEY_ENV} is not set; the NVIDIA provider needs a key from the environment "
                "(use the scripted provider to run without one)"
            )
        model = env.get(MODEL_ENV, "").strip()
        if not model:
            raise ProviderConfigError(
                f"{MODEL_ENV} is not set; name the model explicitly, there is no default"
            )
        self.__key = key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.seed = seed
        self.timeout = timeout

    def __repr__(self) -> str:
        return f"NvidiaProvider(model={self.model!r}, base_url={self.base_url!r})"

    def build_request(
        self,
        messages: Sequence[Message],
        tools: Sequence[Mapping[str, Any]],
        *,
        max_tokens: int,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """The request body and the wire-name -> MCP-name map. Holds no credential."""
        to_wire = wire_names([t["function"]["name"] for t in tools])
        wire_tools = [
            {**t, "function": {**t["function"], "name": to_wire[t["function"]["name"]]}}
            for t in tools
        ]
        wire_messages = []
        for m in messages:
            if m.get("tool_calls"):
                m = {
                    **m,
                    "tool_calls": [
                        {
                            **c,
                            "function": {
                                **c["function"],
                                "name": to_wire.get(c["function"]["name"], c["function"]["name"]),
                            },
                        }
                        for c in m["tool_calls"]
                    ],
                }
            wire_messages.append(m)
        body = {
            "model": self.model,
            "messages": wire_messages,
            "tools": wire_tools,
            "tool_choice": "auto",
            "temperature": 0,
            "seed": self.seed,
            "max_tokens": max_tokens,
        }
        return body, {w: n for n, w in to_wire.items()}

    def parse_reply(self, data: Mapping[str, Any], from_wire: Mapping[str, str]) -> ModelReply:
        served = data.get("model")
        if served is not None and served != self.model:
            raise ProviderError(f"asked for model {self.model!r} but {served!r} replied")
        try:
            choice = data["choices"][0]
            message = choice["message"]
        except (KeyError, IndexError, TypeError) as e:
            raise ProviderError(f"reply has no choices[0].message: {e!r}") from e
        calls = tuple(
            ToolCall(
                id=str(c.get("id", "")),
                name=from_wire.get(c["function"]["name"], c["function"]["name"]),
                arguments=c["function"].get("arguments") or "",
            )
            for c in message.get("tool_calls") or ()
        )
        usage = data.get("usage") or {}
        return ModelReply(
            provider=self.name,
            model=self.model,
            content=message.get("content"),
            tool_calls=calls,
            usage=Usage(
                int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
            ),
            finish_reason=str(choice.get("finish_reason") or "stop"),
            response_id=data.get("id"),
        )

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[Mapping[str, Any]],
        response_schema: Mapping[str, Any],
        *,
        max_tokens: int,
    ) -> ModelReply:
        body, from_wire = self.build_request(messages, tools, max_tokens=max_tokens)
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout) as http:
                r = await http.post(
                    "/chat/completions",
                    json=body,
                    headers={"Authorization": f"Bearer {self.__key}"},
                )
        except httpx.HTTPError as e:
            raise ProviderError(f"NVIDIA API request failed: {type(e).__name__}") from None
        if r.status_code != 200:
            raise ProviderError(f"NVIDIA API answered HTTP {r.status_code}: {r.text[:300]}")
        return self.parse_reply(r.json(), from_wire)
