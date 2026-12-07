"""Sarvam Token Factory transport and INR usage accounting for the text-only spike."""
import http.client
import json
import threading
import time
from decimal import Decimal as D

from eval_core import ConfigError

MAX_TOKENS = 512
GRADER_MAX_TOKENS = 4096
REASONING_EFFORT = "low"
CONTEXT_WINDOW = 1_048_576


class Interrupted(Exception):
    """An external cutoff leaves the evaluation incomplete."""


class InvalidOutput(Exception):
    pass


def billed(usage, rates):
    return sum((D(usage[k]) * rates[k] for k in rates), D(0)) / 1_000_000


def normalize_usage(raw, role):
    try:
        prompt = raw["prompt_tokens"]
        completion = raw["completion_tokens"]
        cached = raw["prompt_tokens_details"]["cached_tokens"]
        reasoning = raw["completion_tokens_details"]["reasoning_tokens"]
        total = raw["total_tokens"]
        if (any(type(n) is not int or n < 0 for n in (prompt, completion, cached, reasoning, total))
                or total != prompt + completion or cached > prompt or reasoning > completion):
            raise ValueError()
        return dict(role=role, input=prompt-cached, cached_input=cached,
                    output=completion-reasoning, reasoning=reasoning)
    except (ValueError, KeyError, TypeError) as exc:
        raise Interrupted("usage_unverified") from exc


class Provider:
    def __init__(self, key, cap, rates, deadline):
        self.key = key
        self.cap = cap
        self.remaining = cap
        self.peak_reserved = D(0)
        self._budget_lock = threading.Lock()
        self.rates = rates
        self.deadline = deadline

    def post(self, payload):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise Interrupted("ci_timeout")
        conn = http.client.HTTPSConnection("api.sarvam.ai", timeout=min(60, remaining))
        try:
            conn.request("POST", "/v2/chat/completions", json.dumps(payload).encode(),
                         {"api-subscription-key": self.key, "Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status in (401, 403, 404):
                raise ConfigError(f"Sarvam rejected the key, model, or endpoint (HTTP {response.status})")
            if response.status != 200:
                raise Interrupted("provider_error")
            return json.loads(response.read())
        except TimeoutError as exc:
            raise Interrupted("ci_timeout" if time.monotonic() >= self.deadline else "provider_error") from exc
        except (OSError, http.client.HTTPException, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise Interrupted("provider_error") from exc
        finally:
            conn.close()

    def request(self, role, model, messages, tools, usage, inspect_usage=None):
        # Only a documented hard bound can guarantee the cap before dispatch.
        limit = GRADER_MAX_TOKENS if role == "grader" else MAX_TOKENS
        reserve = ((CONTEXT_WINDOW - limit) * self.rates["input"] +
                   limit * self.rates["output"]) / 1_000_000
        with self._budget_lock:
            if reserve > self.remaining:
                raise Interrupted("budget_exhausted")
            self.remaining -= reserve
            self.peak_reserved = max(self.peak_reserved, self.cap - self.remaining)
        request = dict(model=model, messages=messages, max_tokens=limit,
                       reasoning_effort=REASONING_EFFORT, stream=False)
        if tools:
            request["tools"] = [{"type":"function", "function":{k:t[k] for k in ("name","description","parameters")}}
                                for t in tools]
        if role == "grader":
            request["response_format"] = {"type":"json_object"}
        raw = self.post(request)
        if inspect_usage:
            inspect_usage(raw.get("usage"))
        item = normalize_usage(raw.get("usage"), role)
        usage.append(item)
        with self._budget_lock:
            self.remaining += reserve - billed(item, self.rates)
            if raw.get("model") != model or self.remaining < 0:
                raise Interrupted("provider_error")
        return raw

    def probe(self, model, inspect_usage):
        usage = []
        self.request("probe", model, [{"role":"user","content":"Reply with OK."}], [], usage, inspect_usage)
        return usage[0]

    def generate(self, role, model, instructions, inputs, tools, usage):
        messages = [dict(role="system", content=instructions), *inputs]
        raw = self.request(role, model, messages, tools, usage)
        try:
            choice = raw["choices"][0]
            if choice["finish_reason"] not in ("tool_calls", "stop"):
                raise InvalidOutput("incomplete_model_response")
            msg = choice["message"]
            if msg["role"] != "assistant":
                raise Interrupted("provider_error")
            return {k:msg[k] for k in ("role", "content", "tool_calls", "reasoning_content") if k in msg}
        except (KeyError, IndexError, TypeError) as exc:
            raise Interrupted("provider_error") from exc
