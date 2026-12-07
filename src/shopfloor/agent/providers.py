"""The provider seam: one small protocol between the agent loop and whatever produces model replies.

``complete(messages, tools, response_schema, *, max_tokens) -> ModelReply``

- :class:`ScriptedProvider` replays replies from a script. Every loop and harness test uses it;
  it makes no network call and spends no tokens.
- :class:`NvidiaProvider` talks to NVIDIA's OpenAI-compatible endpoint with ``httpx``. It refuses to
  construct without ``NVIDIA_API_KEY`` and ``NVIDIA_MODEL``, never logs or prints the key, sends
  temperature 0 and a fixed seed, and raises instead of accepting a reply from a model other than
  the one it asked for. Tests drive it only through an in-memory transport, never the network.

Messages use the OpenAI chat shape (``system``/``user``/``assistant``/``tool`` roles, assistant
``tool_calls`` with JSON-string ``arguments``); tool names are the MCP server's own names.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
import email.utils
import json
import math
import os
from pathlib import Path
import random
import re
import statistics
import threading
import time
from typing import Any, Protocol

import anyio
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
    structured_output: str | None = None
    """``json_schema`` if the answer schema went as ``response_format``, ``unsupported`` if the
    endpoint refused it and the call was repeated without; ``None`` where it does not apply."""


class Provider(Protocol):
    name: str
    model: str

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[Mapping[str, Any]],
        response_schema: Mapping[str, Any] | None,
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
        response_schema: Mapping[str, Any] | None,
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
                "tool_specs": json.loads(json.dumps(list(tools))),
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


# -- throttling and retries -----------------------------------------------------------------------

REQUESTS_PER_MINUTE = 35.0
"""Below the hosted free tier's published ceiling of 40 requests a minute."""
ATTEMPTS_ON_429 = 6
ATTEMPTS_ON_5XX = 3
BACKOFF_CAP_SECONDS = 30.0

Sleep = Callable[[float], Awaitable[None]]


class ProviderRateLimited(ProviderError):
    """HTTP 429 on every attempt."""


class ProviderUnavailable(ProviderError):
    """HTTP 5xx or a transport failure on every attempt."""


class ProviderRejected(ProviderError):
    """A client error (4xx other than 429): the request itself is wrong, so it is not retried."""

    def __init__(self, message: str, status: int = 0, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


class RateLimiter:
    """A token bucket of one token, refilled every ``60 / per_minute`` seconds.

    With a capacity of one there are no bursts: consecutive requests are at least one interval
    apart, so no 60-second window ever holds more than ``per_minute`` of them. The interval is
    rounded up to the microsecond so float rounding can never squeeze an extra request in. A slot
    is reserved under a thread lock and waited for outside it, so the limiter works across event
    loops (the harness starts a new one per pass).
    """

    def __init__(
        self,
        per_minute: float = REQUESTS_PER_MINUTE,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Sleep = anyio.sleep,
    ) -> None:
        if per_minute <= 0:
            raise ValueError("per_minute must be positive")
        self.per_minute = per_minute
        self.interval = math.ceil(60_000_000 / per_minute) / 1_000_000
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next = -math.inf
        self.sent: list[float] = []
        self.waited = 0.0

    async def acquire(self) -> float:
        """Wait for the next free slot; return the clock time the request may go at."""
        with self._lock:
            now = self._clock()
            slot = max(now, self._next)
            self._next = slot + self.interval
            self.sent.append(slot)
            self.waited += slot - now
        if slot > now:
            await self._sleep(slot - now)
        return slot

    def spacing(self) -> dict[str, float | int | None]:
        gaps = [b - a for a, b in zip(self.sent, self.sent[1:], strict=False)]
        return {
            "requests": len(self.sent),
            "interval_seconds": self.interval,
            "min_spacing_seconds": round(min(gaps), 6) if gaps else None,
            "median_spacing_seconds": round(statistics.median(gaps), 6) if gaps else None,
            "throttle_wait_seconds": round(self.waited, 3),
        }


SHARED_LIMITER = RateLimiter()
"""One bucket for every NVIDIA call in the process."""


def retry_after_seconds(value: str | None, now: datetime | None = None) -> float | None:
    """``Retry-After`` as seconds: either a number of seconds or an HTTP date."""
    if value is None or not value.strip():
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - (now or datetime.now(UTC))).total_seconds())


def backoff_seconds(retry: int, rng: random.Random) -> float:
    """The wait before retry number ``retry`` (1, 2, 3, ...): 1 s, 2 s, 4 s, ... plus up to 25 %
    jitter, never more than :data:`BACKOFF_CAP_SECONDS`."""
    base = min(2.0 ** (retry - 1), BACKOFF_CAP_SECONDS)
    return min(BACKOFF_CAP_SECONDS, base + rng.uniform(0.0, 0.25 * base))


@dataclass
class RetryStats:
    attempts: int = 0
    retries: dict[str, int] = field(default_factory=dict)
    backoff_wait_seconds: float = 0.0
    gave_up: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempts": self.attempts,
            "retries": dict(sorted(self.retries.items())),
            "backoff_wait_seconds": round(self.backoff_wait_seconds, 3),
            "gave_up": dict(sorted(self.gave_up.items())),
        }


async def send_with_retries(
    send: Callable[[], Awaitable[httpx.Response]],
    *,
    limiter: RateLimiter,
    sleep: Sleep = anyio.sleep,
    rng: random.Random | None = None,
    stats: RetryStats | None = None,
) -> httpx.Response:
    """Send through the limiter, retrying what may succeed later.

    429 is tried up to :data:`ATTEMPTS_ON_429` times, 5xx and transport failures up to
    :data:`ATTEMPTS_ON_5XX`; the wait is ``Retry-After`` when the server sends one, otherwise
    :func:`backoff_seconds`. Any other status of 400 or more raises :class:`ProviderRejected` at
    once. Every attempt, retries included, takes a slot from the limiter.
    """
    rng = rng or random.Random()
    stats = stats if stats is not None else RetryStats()
    attempt = 0
    while True:
        attempt += 1
        stats.attempts += 1
        await limiter.acquire()
        response: httpx.Response | None = None
        try:
            response = await send()
        except httpx.HTTPError as e:
            kind, detail = "transport", f"NVIDIA API request failed: {type(e).__name__}"
        else:
            if response.status_code < 400:
                return response
            kind = str(response.status_code)
            detail = f"NVIDIA API answered HTTP {response.status_code}: {response.text[:300]}"
        error: type[ProviderError]
        if kind == "429":
            limit, error = ATTEMPTS_ON_429, ProviderRateLimited
        elif kind == "transport" or int(kind) >= 500:
            limit, error = ATTEMPTS_ON_5XX, ProviderUnavailable
        else:
            assert response is not None
            raise ProviderRejected(detail, response.status_code, response.text)
        if attempt >= limit:
            stats.gave_up[kind] = stats.gave_up.get(kind, 0) + 1
            raise error(f"{detail} (gave up after {attempt} attempts)")
        header = None if response is None else response.headers.get("retry-after")
        delay = retry_after_seconds(header)
        if delay is None:
            delay = backoff_seconds(attempt, rng)
        stats.retries[kind] = stats.retries.get(kind, 0) + 1
        stats.backoff_wait_seconds += delay
        await sleep(delay)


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
    """NVIDIA's hosted OpenAI-compatible chat completions API. Tests reach it only through an
    in-memory ``httpx.MockTransport``; no test opens a network connection.

    Every request goes through :data:`SHARED_LIMITER` (35 a minute for the whole process) and
    :func:`send_with_retries`; only exhausted retries or a client error raise.

    A ``response_schema`` the caller passes is sent as ``response_format`` (``json_schema``)
    together with the tools; ``None`` sends none. The endpoint accepted both in one request on
    2026-12-07 (HTTP 200 with a body that matched the schema), but with it the model then made no
    tool calls, so the loop passes one only for a repair call (see :mod:`shopfloor.agent.loop`).
    If the endpoint answers HTTP 400 naming ``response_format``, that one call is repeated once
    without it and the reply is marked ``structured_output="unsupported"``, so the downgrade shows
    in the trace. Nothing here falls back to another model or endpoint.
    """

    name = "nvidia"

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        *,
        base_url: str = NVIDIA_BASE_URL,
        seed: int = DEFAULT_SEED,
        timeout: float = 120.0,
        limiter: RateLimiter | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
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
        self.limiter = SHARED_LIMITER if limiter is None else limiter
        self.retry_stats = RetryStats()
        self._rng = random.Random(seed)
        self._transport = transport
        self.structured_output_unsupported = 0

    def throttle_report(self) -> dict[str, Any]:
        """How the throttle behaved: request spacing, waits, retries. Holds no credential."""
        return {
            **self.limiter.spacing(),
            **self.retry_stats.to_dict(),
            "structured_output_unsupported": self.structured_output_unsupported,
        }

    def __repr__(self) -> str:
        return f"NvidiaProvider(model={self.model!r}, base_url={self.base_url!r})"

    def build_request(
        self,
        messages: Sequence[Message],
        tools: Sequence[Mapping[str, Any]],
        *,
        max_tokens: int,
        response_schema: Mapping[str, Any] | None = None,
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
        if response_schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "triage_answer", "schema": dict(response_schema)},
            }
        return body, {w: n for n, w in to_wire.items()}

    def parse_reply(
        self,
        data: Mapping[str, Any],
        from_wire: Mapping[str, str],
        structured_output: str | None = None,
    ) -> ModelReply:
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
            structured_output=structured_output,
        )

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[Mapping[str, Any]],
        response_schema: Mapping[str, Any] | None,
        *,
        max_tokens: int,
    ) -> ModelReply:
        body, from_wire = self.build_request(
            messages, tools, max_tokens=max_tokens, response_schema=response_schema
        )
        mode = None if response_schema is None else "json_schema"
        async with httpx.AsyncClient(
            base_url=self.base_url, timeout=self.timeout, transport=self._transport
        ) as http:

            async def send() -> httpx.Response:
                return await http.post(
                    "/chat/completions",
                    json=body,
                    headers={"Authorization": f"Bearer {self.__key}"},
                )

            async def attempt() -> httpx.Response:
                return await send_with_retries(
                    send, limiter=self.limiter, rng=self._rng, stats=self.retry_stats
                )

            try:
                r = await attempt()
            except ProviderRejected as e:
                if e.status != 400 or "response_format" not in e.body:
                    raise
                body = {k: v for k, v in body.items() if k != "response_format"}
                mode = "unsupported"
                self.structured_output_unsupported += 1
                r = await attempt()
        return self.parse_reply(r.json(), from_wire, mode)
