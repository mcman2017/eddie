"""$0 local backend: an OpenAI-compatible `/v1/chat/completions` server on the DGX.

On this host that is the shared llm-gateway (the only sanctioned path to Ollama), reached with
an `eddie` tenant token. Translates the canonical Responses body to chat-completions, and
normalizes the reply back to the Responses shape with Meta's usage names, so the shadow ledger
can price it.

It streams (`stream: true`): the gateway cuts a non-streaming request whose headers take more
than 120 s, and a full proof chapter takes longer than that to write. It also waits out the
gateway's polite refusals (503 `capacity`, `queue_timeout`, `private_active`, and a stream that
ends with a `preempted` frame), honouring Retry-After, within a bounded window, inside the one
reservation the governor already holds. A server that answers without streaming is accepted too.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from eddie.config import ConfigError, Settings
from eddie.llm.adapters.base import AdapterResult, parse_retry_after
from eddie.llm.errors import UnsupportedModalityError
from eddie.llm.governor import Reservation

_EFFORT_MAP = {"minimal": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "high"}
RETRY_STATUSES = frozenset({503})
RETRY_WINDOW_S = 240.0  # stays well inside the gateway's 600 s total per call
MIN_WAIT_S, MAX_WAIT_S = 2.0, 60.0
_RETRY_WORDS = ("preempt", "private_active", "capacity", "queue_timeout", "upstream_busy")


def _refuse_paid_hosts(url: str) -> None:
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        raise ConfigError(f"DGX base URL {url!r} has no host")
    if host == "meta.ai" or host.endswith(".meta.ai"):
        raise ConfigError("dgx backend may never point at a Meta host (that would be an unmetered paid call)")


def _read_token(path: Path | None) -> str | None:
    if path is None:
        return None
    token = path.read_text().strip()
    return token or None


def _usage(u: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(u, dict) or not isinstance(u.get("prompt_tokens"), int) or not isinstance(u.get("completion_tokens"), int):
        return None
    return {
        "input_tokens": u["prompt_tokens"],
        "input_tokens_details": {"cached_tokens": (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0},
        "output_tokens": u["completion_tokens"],
        "output_tokens_details": {"reasoning_tokens": (u.get("completion_tokens_details") or {}).get("reasoning_tokens", 0) or 0},
        "total_tokens": u["prompt_tokens"] + u["completion_tokens"],
    }


def _normalized(rid: Any, model: str, text: str, finish: str | None, usage: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "id": rid,
        "object": "response",
        "model": model,
        "status": "completed" if finish != "length" else "incomplete",
        "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}],
        "usage": _usage(usage),
    }


def _retryable_error(error: Any) -> bool:
    text = json.dumps(error).lower() if not isinstance(error, str) else error.lower()
    return any(w in text for w in _RETRY_WORDS)


class DgxAdapter:
    name = "dgx"
    billable = False

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        if not settings.dgx_text_base_url:
            raise ConfigError("dgx backend needs DGX_TEXT_BASE_URL (an OpenAI-compatible /v1 endpoint)")
        self.text_base = settings.dgx_text_base_url.rstrip("/")
        self.vision_base = (settings.dgx_vision_base_url or settings.dgx_text_base_url).rstrip("/")
        _refuse_paid_hosts(self.text_base)
        _refuse_paid_hosts(self.vision_base)
        self.text_model = settings.dgx_text_model
        self.vision_model = settings.dgx_vision_model
        self.effort_override = settings.dgx_reasoning_effort
        self._sleep = sleep
        token = _read_token(settings.dgx_api_key_file)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._client = httpx.AsyncClient(
            transport=transport, headers=headers, timeout=httpx.Timeout(600.0, connect=10.0)
        )
        self.retries = 0

    def check_body(self, body: dict[str, Any]) -> None:
        for msg in body["input"]:
            for part in msg["content"]:
                if part["type"] in ("input_audio", "input_file"):
                    raise UnsupportedModalityError(f"dgx backend cannot carry {part['type']} parts")

    @staticmethod
    def _messages(body: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
        messages: list[dict[str, Any]] = []
        has_images = False
        if body.get("instructions"):
            messages.append({"role": "system", "content": body["instructions"]})
        for msg in body["input"]:
            parts = []
            for part in msg["content"]:
                if part["type"] == "input_text":
                    parts.append({"type": "text", "text": part["text"]})
                elif part["type"] == "input_image":
                    has_images = True
                    parts.append({"type": "image_url", "image_url": {"url": part["image_url"]}})
            role = "system" if msg["role"] == "developer" else msg["role"]
            messages.append({"role": role, "content": parts})
        return messages, has_images

    async def send(self, data: bytes, body: dict[str, Any], res: Reservation) -> AdapterResult:
        self.check_body(body)
        messages, has_images = self._messages(body)
        base, model = (self.vision_base, self.vision_model) if has_images else (self.text_base, self.text_model)
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": body["max_output_tokens"],
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        # Measured on the gateway's gemma4 (2026-11-27): low, medium and high all think at length; only "none"
        # turns thinking off. "omit" sends no field at all.
        effort = self.effort_override or _EFFORT_MAP[body["reasoning"]["effort"]]
        if effort != "omit":
            payload["reasoning_effort"] = effort
        if "temperature" in body:
            payload["temperature"] = body["temperature"]
        deadline = time.monotonic() + RETRY_WINDOW_S
        while True:
            result, retryable = await self._post(f"{base}/chat/completions", payload, model)
            if retryable:
                wait = min(MAX_WAIT_S, max(MIN_WAIT_S, result.retry_after if result.retry_after is not None else 5.0))
                if time.monotonic() + wait < deadline:
                    self.retries += 1
                    await self._sleep(wait)
                    continue
            return result

    async def _post(self, url: str, payload: dict[str, Any], model: str) -> tuple[AdapterResult, bool]:
        async with self._client.stream("POST", url, json=payload) as response:
            retry_after = parse_retry_after(response.headers.get("retry-after"))
            if response.status_code >= 300:
                raw = await _json(response)
                return (AdapterResult(response.status_code, raw if isinstance(raw, dict) else None, {}, retry_after),
                        response.status_code in RETRY_STATUSES)
            if "text/event-stream" not in response.headers.get("content-type", ""):
                raw = await _json(response)  # answered without streaming
                if not isinstance(raw, dict):
                    return AdapterResult(response.status_code, None, {}, retry_after), False
                choice = (raw.get("choices") or [{}])[0]
                text = (choice.get("message") or {}).get("content") or ""
                return AdapterResult(response.status_code, _normalized(raw.get("id"), raw.get("model", model), text,
                                                                       choice.get("finish_reason"), raw.get("usage")),
                                     {}, retry_after), False
            parts: list[str] = []
            finish = rid = rmodel = usage = error = None
            async for line in response.aiter_lines():
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                chunk_text = line[5:].strip()
                if chunk_text == "[DONE]":
                    break
                try:
                    chunk = json.loads(chunk_text)
                except ValueError:
                    continue
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("error"):
                    error = chunk["error"]
                    break
                rid = rid or chunk.get("id")
                rmodel = rmodel or chunk.get("model")
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        parts.append(delta["content"])
                    if choice.get("finish_reason"):
                        finish = choice["finish_reason"]
                if chunk.get("usage"):
                    usage = chunk["usage"]
            if error is not None:
                err = error if isinstance(error, dict) else {"message": str(error)}
                wait = err.get("retry_after_s")
                return (AdapterResult(503, {"error": err}, {}, float(wait) if isinstance(wait, (int, float)) else retry_after),
                        _retryable_error(error))
            return AdapterResult(200, _normalized(rid, rmodel or model, "".join(parts), finish, usage), {}, retry_after), False

    async def aclose(self) -> None:
        await self._client.aclose()


async def _json(response: httpx.Response) -> Any:
    await response.aread()
    try:
        return response.json()
    except ValueError:
        return None
