"""Gemini behind the LLM interface, using Google's official google-genai SDK.

Errors are turned into LLMError with a plain message. Rate limits and busy
servers are retried here (not by the SDK) so the server's suggested wait is
respected and the logic can be tested without the network.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable

import httpx
import httpx2
from google import genai
from google.genai import errors, types

from engine.config import env_file_hint
from engine.llm.base import LLMError

# google-genai sends requests with httpx2 (not httpx), so network errors can come from either.
CONNECT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx2.ConnectError, httpx2.ConnectTimeout)
TIMEOUT_ERRORS = (httpx.TimeoutException, httpx2.TimeoutException)
TRANSPORT_ERRORS = (httpx.TransportError, httpx2.TransportError)

MAX_RETRIES = 3
MAX_WAIT_SECONDS = 60.0
CALL_TIMEOUT_SECONDS = 60.0
# Total time for one generate() including retries. Electron waits 150 s, so this must stay below that.
DEADLINE_SECONDS = 120.0
RETRYABLE_CODES = {429, 500, 503, 504}


def _retry_delay(details: Any) -> float | None:
    """Read RetryInfo.retryDelay (for example "31s") from a Google error body."""
    try:
        items = details.get("error", {}).get("details", []) if isinstance(details, dict) else []
        for item in items:
            if str(item.get("@type", "")).endswith("RetryInfo"):
                match = re.match(r"([\d.]+)s", str(item.get("retryDelay", "")))
                if match:
                    return float(match.group(1))
    except AttributeError:
        pass
    return None


def translate_error(exc: Exception, model: str) -> LLMError:
    """Map SDK and network errors to messages a user can act on."""
    if isinstance(exc, LLMError):
        return exc
    if isinstance(exc, CONNECT_ERRORS):
        return LLMError("no_internet", "Can't reach Gemini. Check your internet connection.")
    if isinstance(exc, TIMEOUT_ERRORS):
        return LLMError("timeout", "Gemini took too long to reply. Try again in a moment.")
    if isinstance(exc, TRANSPORT_ERRORS):
        return LLMError("no_internet", "Can't reach Gemini. Check your internet connection.")
    if isinstance(exc, errors.APIError):
        code = exc.code
        text = f"{exc.status or ''} {exc.message or ''} {exc.details or ''}".upper()
        if code in (400, 401, 403) and ("API_KEY" in text or "API KEY" in text or code == 401):
            return LLMError("invalid_key", "Gemini rejected the API key. Check it in Google AI Studio.")
        if code == 404:
            return LLMError("unknown_model", f"Model '{model}' was not found. Check GEMINI_MODEL.")
        if code == 429:
            wait = _retry_delay(exc.details)
            when = f"in about {round(wait)} seconds" if wait else "in a minute"
            return LLMError("rate_limit", f"Gemini's free-tier limit was reached. Try again {when}.", wait)
        if code in (500, 503, 504):
            return LLMError("server_busy", "Gemini is busy right now. Try again in a minute.")
        return LLMError("api_error", f"Gemini returned an error ({code} {exc.status}). Try again later.")
    return LLMError("unexpected", f"Unexpected problem calling Gemini: {type(exc).__name__}.")


class GeminiLLM:
    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        client_factory: Callable[[str], Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        deadline_seconds: float = DEADLINE_SECONDS,
    ) -> None:
        if not api_key:
            raise LLMError("missing_key", f"No API key set. Add GEMINI_API_KEY to {env_file_hint()}.")
        if not model:
            raise LLMError("missing_model", f"No model name set. Add GEMINI_MODEL to {env_file_hint()}.")
        self.model = model
        self._sleep = sleep
        self._clock = clock
        self._deadline_seconds = deadline_seconds
        factory = client_factory or (lambda key: genai.Client(api_key=key))
        self._client = factory(api_key)

    def generate(self, prompt: str, *, temperature: float = 0.0, max_output_tokens: int = 1024) -> str:
        deadline = self._clock() + self._deadline_seconds
        attempt = 0
        while True:
            remaining = deadline - self._clock()
            if remaining <= 1:
                raise LLMError("timeout", "Gemini took too long to reply. Try again in a moment.")
            config = types.GenerateContentConfig(
                temperature=temperature,
                max_output_tokens=max_output_tokens,
                # Each attempt gets only the time that is left, so retries cannot overrun the deadline.
                http_options=types.HttpOptions(timeout=int(min(CALL_TIMEOUT_SECONDS, remaining) * 1000)),
            )
            try:
                response = self._client.models.generate_content(
                    model=self.model, contents=prompt, config=config
                )
            except Exception as exc:  # translated below; nothing is swallowed
                error = translate_error(exc, self.model)
                retryable = isinstance(exc, errors.APIError) and exc.code in RETRYABLE_CODES
                if not retryable or attempt >= MAX_RETRIES:
                    raise error from exc
                wait = min(error.retry_after if error.retry_after is not None else 2.0 ** attempt, MAX_WAIT_SECONDS)
                if self._clock() + wait >= deadline:
                    raise error from exc
                self._sleep(wait)
                attempt += 1
                continue
            text = response.text
            if not text:
                # Thinking models can use the whole token budget before writing any text.
                reason = _finish_reason(response)
                raise LLMError("empty_reply", f"Gemini returned no text (finish reason: {reason}). Try again.")
            return text


def _finish_reason(response: Any) -> str:
    try:
        reason = response.candidates[0].finish_reason
        return getattr(reason, "name", str(reason))
    except (AttributeError, IndexError, TypeError):
        return "unknown"
