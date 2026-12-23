"""One small question-and-form call to each AI company, with what it cost. Prices were read on 22 December 2026."""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass

import anthropic
import httpx
import httpx2


@dataclass(frozen=True)
class Model:
    label: str
    model: str
    usd_in: float   # per million tokens
    usd_out: float
    key_page: str


MODELS = {
    "muse": Model("Muse Ember 1.1", "muse-ember-1.1", 0.07, 0.35, "https://dev.meta.ai"),
    "gpt": Model("GPT-6 Luna", "gpt-6-luna", 0.10, 0.50, "https://platform.openai.com/api-keys"),
    "claude": Model("Claude Haiku 5.5", "claude-haiku-5-5", 0.10, 0.50, "https://platform.claude.com/settings/keys"),
    "gemini": Model("Gemini 3.5 Flash-Lite", "gemini-3.5-flash-lite", 0.30, 2.50, "https://aistudio.google.com/apikey"),
}
MAX_OUT = 2000


@dataclass
class Reply:
    data: dict
    tokens_in: int
    tokens_out: int
    cost: float
    seconds: float


class CallFailed(Exception):
    def __init__(self, reason: str, cost: float = 0.0):
        super().__init__(reason)
        self.cost = cost


class Stopped(Exception):
    """The company refuses every request (wrong key, no credit), so there is no point in going on."""


def _raise_for(status: int) -> None:
    if status in (401, 402, 403, 404):
        raise Stopped({401: "المفتاح مرفوض", 402: "مفيش رصيد", 403: "الحساب مش مسموحله", 404: "الموديل مش متاح للحساب"}[status])
    if status >= 400:  # the company's own words can repeat part of the key, so only the number is kept
        raise CallFailed(f"HTTP {status}")


class _Http:
    """A company reached with plain web requests."""

    url = ""

    def __init__(self, spec: Model, key: str, transport: httpx.BaseTransport | None):
        self.spec = spec
        self.http = httpx.Client(headers=self.headers(key), timeout=60, transport=transport)

    def headers(self, key: str) -> dict:
        return {"Authorization": f"Bearer {key}"}

    def once(self, rules, text, schema, image) -> tuple[str, int, int]:
        response = self.http.post(self.url, json=self.body(rules, text, schema, image))
        _raise_for(response.status_code)
        return self.read(response.json())


def _data_url(image: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(image).decode()


class _Gpt(_Http):
    url = "https://api.openai.com/v1/responses"

    def body(self, rules, text, schema, image):
        content = [{"type": "input_text", "text": text}]
        if image:
            content.append({"type": "input_image", "image_url": _data_url(image), "detail": "high"})
        return {"model": self.spec.model, "instructions": rules, "input": [{"role": "user", "content": content}], "store": False,
                "reasoning": {"effort": "none"}, "max_output_tokens": MAX_OUT,
                "text": {"format": {"type": "json_schema", "name": "form", "schema": schema, "strict": True}}}

    def read(self, body):
        text = "".join(c.get("text", "") for item in body["output"] if item["type"] == "message" for c in item["content"])
        return text, body["usage"]["input_tokens"], body["usage"]["output_tokens"]


class _Muse(_Http):
    url = "https://api.meta.ai/v1/chat/completions"

    def body(self, rules, text, schema, image):
        content = [{"type": "text", "text": text}]
        if image:
            content.append({"type": "image_url", "image_url": {"url": _data_url(image)}})
        return {"model": self.spec.model, "messages": [{"role": "system", "content": rules}, {"role": "user", "content": content}],
                "reasoning_effort": "minimal", "max_completion_tokens": MAX_OUT,
                "response_format": {"type": "json_schema", "json_schema": {"name": "form", "schema": schema, "strict": True}}}

    def read(self, body):
        return body["choices"][0]["message"]["content"], body["usage"]["prompt_tokens"], body["usage"]["completion_tokens"]


class _Gemini(_Http):
    url = "https://generativelanguage.googleapis.com/v1beta/interactions"

    def headers(self, key):
        return {"x-goog-api-key": key, "Api-Revision": "2026-05-20"}

    def body(self, rules, text, schema, image):
        content = [{"type": "text", "text": text}]
        if image:
            content.append({"type": "image", "data": base64.b64encode(image).decode(), "mime_type": "image/jpeg"})
        return {"model": self.spec.model, "system_instruction": rules, "input": content, "store": False,
                "generation_config": {"thinking_level": "minimal", "max_output_tokens": MAX_OUT},
                "response_format": {"type": "text", "mime_type": "application/json", "schema": schema}}

    def read(self, body):
        text = "".join(c.get("text", "") for s in body["steps"] if s["type"] == "model_output" for c in s["content"])
        usage = body["usage"]
        return text, usage["total_input_tokens"], usage["total_output_tokens"] + usage.get("total_thought_tokens", 0)


class _Claude:
    def __init__(self, spec: Model, key: str, transport: httpx2.BaseTransport | None):
        self.spec = spec
        self.client = anthropic.Anthropic(api_key=key, timeout=60, max_retries=0,
                                          http_client=httpx2.Client(transport=transport) if transport else None)

    def once(self, rules, text, schema, image) -> tuple[str, int, int]:
        content = [{"type": "text", "text": text}]
        if image:
            content.insert(0, {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                           "data": base64.b64encode(image).decode()}})
        try:
            message = self.client.messages.create(
                model=self.spec.model, max_tokens=MAX_OUT, system=rules, messages=[{"role": "user", "content": content}],
                thinking={"type": "disabled"}, output_config={"format": {"type": "json_schema", "schema": schema}})
        except anthropic.APIStatusError as exc:
            _raise_for(exc.status_code)
            raise
        except anthropic.APIConnectionError as exc:
            raise CallFailed(type(exc).__name__) from None
        used = message.usage
        tokens_in = used.input_tokens + (used.cache_creation_input_tokens or 0) + (used.cache_read_input_tokens or 0)
        return "".join(b.text for b in message.content if b.type == "text"), tokens_in, used.output_tokens


class Provider:
    def __init__(self, adapter, spec: Model, wait: float):
        self.adapter, self.spec, self.wait = adapter, spec, wait

    def ask(self, rules: str, text: str, schema: dict, image: bytes | None = None) -> Reply:
        for attempt in range(8):
            started = time.monotonic()
            try:
                answer, tokens_in, tokens_out = self.adapter.once(rules, text, schema, image)
                break
            except (CallFailed, httpx.HTTPError) as exc:
                reason = str(exc) if isinstance(exc, CallFailed) else type(exc).__name__
                slow_down = reason == "HTTP 429"  # free keys allow only a few questions a minute
                if attempt == (7 if slow_down else 2) or reason in ("HTTP 400", "HTTP 413", "HTTP 422") or attempt > 2 and not slow_down:
                    raise CallFailed(reason) from None
                time.sleep(self.wait * (5 if slow_down else 2 ** attempt))
            except (KeyError, IndexError, TypeError, ValueError):
                raise CallFailed("رد شكله غير متوقع") from None
        cost = (tokens_in * self.spec.usd_in + tokens_out * self.spec.usd_out) / 1e6
        try:
            data = json.loads(answer)
            if not isinstance(data, dict) or set(schema["required"]) - set(data):
                raise ValueError
        except (ValueError, TypeError):
            raise CallFailed("مملاش الاستمارة", cost) from None
        return Reply(data, tokens_in, tokens_out, cost, time.monotonic() - started)


def make(name: str, key: str, transport: httpx.BaseTransport | None = None, wait: float = 3) -> Provider:
    spec = MODELS[name]
    kind = {"gpt": _Gpt, "muse": _Muse, "gemini": _Gemini, "claude": _Claude}[name]
    return Provider(kind(spec, key, transport), spec, wait)
