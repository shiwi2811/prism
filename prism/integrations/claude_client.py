"""Claude API client (Anthropic Python SDK) with token accounting and retries."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

import anthropic

from prism.config import cost_usd
from prism.persistence.redact import redact_text

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class Completion:
    text: str
    input_tokens: int
    output_tokens: int
    model: str = ""
    stop_reason: str | None = None
    refused: bool = False
    attempts: int = 1


class ClaudeUnavailable(Exception):
    """The Claude API kept failing (429/5xx/network) after the allowed retries."""


@dataclass
class UsageMeter:
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, c: Completion) -> None:
        with self._lock:
            self.input_tokens += c.input_tokens
            self.output_tokens += c.output_tokens
            self.calls += 1

    @property
    def cost(self) -> float:
        return cost_usd(self.input_tokens, self.output_tokens)


class ClaudeClient:
    """complete(system, prompt) -> Completion. Model and temperature come from settings."""

    def __init__(self, api_key: str, model: str, temperature: float = 0.0, effort: str | None = "medium",
                 max_retries: int = 2, backoff: float = 2.0, sdk: anthropic.Anthropic | None = None):
        self.model = model
        self.temperature = temperature
        self.effort = effort
        self.max_retries = max_retries
        self.backoff = backoff
        self._sdk = sdk or anthropic.Anthropic(api_key=api_key, max_retries=0, timeout=300)
        self.send_temperature = True
        self.use_fallbacks = True
        self.notes: list[str] = []  # implementation problems discovered at runtime
        self.meter = UsageMeter()

    def _params(self, system: str, prompt: str, max_tokens: int) -> dict:
        params: dict = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
        }
        if self.effort:
            params["output_config"] = {"effort": self.effort}
        if self.send_temperature:
            params["extra_body"] = {"temperature": self.temperature}
        if self.use_fallbacks:
            params["betas"] = [FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    def _note(self, message: str) -> None:
        if message not in self.notes:
            self.notes.append(message)
            log.warning(message)

    def complete(self, system: str, prompt: str, max_tokens: int = 8000) -> Completion:
        attempt = 0
        while True:
            attempt += 1
            params = self._params(system, prompt, max_tokens)
            try:
                resp = self._sdk.beta.messages.create(**params)
            except anthropic.BadRequestError as exc:
                msg = str(exc).lower()
                # Decide from what *this* request sent: parallel agents may already have flipped the flag.
                if "extra_body" in params and "temperature" in msg:
                    first = self.send_temperature
                    self.send_temperature = False
                    if first:
                        self._note(f"API rejected temperature={self.temperature} for {self.model}; "
                                   f"temperature dropped from all calls ({redact_text(str(exc))[:200]})")
                    attempt -= 1
                    continue
                if "fallbacks" in params and "fallback" in msg:
                    self.use_fallbacks = False
                    self._note(f"API rejected server-side fallbacks; disabled ({redact_text(str(exc))[:200]})")
                    attempt -= 1
                    continue
                raise
            except (anthropic.RateLimitError, anthropic.InternalServerError, anthropic.APIConnectionError) as exc:
                retryable = True
                err = exc
            except anthropic.APIStatusError as exc:
                retryable = exc.status_code >= 500
                err = exc
                if not retryable:
                    raise
            else:
                text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
                completion = Completion(
                    text=text,
                    input_tokens=resp.usage.input_tokens + (getattr(resp.usage, "cache_creation_input_tokens", 0) or 0)
                    + (getattr(resp.usage, "cache_read_input_tokens", 0) or 0),
                    output_tokens=resp.usage.output_tokens,
                    model=getattr(resp, "model", self.model),
                    stop_reason=resp.stop_reason,
                    refused=resp.stop_reason == "refusal",
                    attempts=attempt,
                )
                self.meter.add(completion)
                return completion
            if retryable and attempt <= self.max_retries:
                delay = self.backoff * (2 ** (attempt - 1))
                log.warning("Claude call failed (%s); retry %d/%d in %.0fs", err.__class__.__name__, attempt, self.max_retries, delay)
                time.sleep(delay)
                continue
            raise ClaudeUnavailable(redact_text(f"Claude API failed after {attempt} attempts: {err.__class__.__name__}: {err}"))
