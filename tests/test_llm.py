"""Gemini wrapper, error messages, retries and answer cache. No real API calls."""

import sys

import httpx
import pytest
from google.genai import errors

from engine import config
from engine.llm import CachedLLM, FakeLLM, GeminiLLM, LLMError


def google_error(code, status, message, details=None):
    body = {"error": {"code": code, "status": status, "message": message, "details": details or []}}
    cls = errors.ClientError if code < 500 else errors.ServerError
    return cls(code, body)


INVALID_KEY = google_error(
    400, "INVALID_ARGUMENT", "API key not valid. Please pass a valid API key.",
    [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID"}],
)
UNKNOWN_MODEL = google_error(404, "NOT_FOUND", "models/nope is not found for API version v1beta.")
RATE_LIMIT = google_error(
    429, "RESOURCE_EXHAUSTED", "You exceeded your current quota.",
    [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "31s"}],
)
BUSY = google_error(503, "UNAVAILABLE", "The model is overloaded.")


class FakeModels:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def generate_content(self, *, model, contents, config):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome

        class Response:
            text = outcome

        return Response()


class FakeClient:
    def __init__(self, outcomes):
        self.models = FakeModels(outcomes)


def make(outcomes, sleeps=None):
    client = FakeClient(outcomes)
    llm = GeminiLLM(
        "test-key", "test-model",
        client_factory=lambda key: client,
        sleep=(sleeps.append if sleeps is not None else lambda s: None),
    )
    return llm, client


def test_success_returns_text():
    llm, _ = make(["OK"])
    assert llm.generate("hi") == "OK"


@pytest.mark.parametrize("installed, where", [(False, "project .env file"), (True, "%APPDATA%\\TraceTale\\.env")])
def test_missing_key_names_the_right_env_file(monkeypatch, installed, where):
    monkeypatch.setattr(sys, "frozen", installed, raising=False)
    with pytest.raises(LLMError) as e:
        GeminiLLM("", "test-model", client_factory=lambda k: None)
    assert e.value.code == "missing_key"
    assert e.value.message.startswith("No API key set.")
    assert where in e.value.message


def test_missing_model():
    with pytest.raises(LLMError) as e:
        GeminiLLM("test-key", "", client_factory=lambda k: None)
    assert e.value.code == "missing_model"


@pytest.mark.parametrize(
    "exc, code, text",
    [
        (INVALID_KEY, "invalid_key", "Gemini rejected the API key"),
        (UNKNOWN_MODEL, "unknown_model", "Model 'test-model' was not found"),
        (httpx.ConnectError("getaddrinfo failed"), "no_internet", "Check your internet connection"),
    ],
)
def test_errors_become_plain_messages_without_retry(exc, code, text):
    llm, client = make([exc])
    with pytest.raises(LLMError) as e:
        llm.generate("hi")
    assert e.value.code == code
    assert text in e.value.message
    assert client.models.calls == 1


def test_rate_limit_retries_with_server_delay_then_succeeds():
    sleeps = []
    llm, client = make([RATE_LIMIT, RATE_LIMIT, "OK"], sleeps)
    assert llm.generate("hi") == "OK"
    assert sleeps == [31.0, 31.0]
    assert client.models.calls == 3


def test_rate_limit_gives_up_with_wait_time():
    sleeps = []
    llm, client = make([RATE_LIMIT] * 4, sleeps)
    with pytest.raises(LLMError) as e:
        llm.generate("hi")
    assert e.value.code == "rate_limit"
    assert "about 31 seconds" in e.value.message
    assert client.models.calls == 4


def test_busy_server_uses_backoff():
    sleeps = []
    llm, _ = make([BUSY, BUSY, "OK"], sleeps)
    assert llm.generate("hi") == "OK"
    assert sleeps == [1.0, 2.0]


def test_error_messages_never_contain_the_key():
    client = FakeClient([INVALID_KEY])
    llm = GeminiLLM("secret-key-123", "m", client_factory=lambda k: client, sleep=lambda s: None)
    with pytest.raises(LLMError) as e:
        llm.generate("hi")
    assert "secret-key-123" not in e.value.message


def test_cache_reuses_identical_requests(tmp_path):
    fake = FakeLLM(["first", "second"])
    cached = CachedLLM(fake, tmp_path)
    assert cached.generate("q") == "first"
    assert cached.generate("q") == "first"
    assert cached.hits == 1
    assert len(fake.prompts) == 1
    assert cached.generate("other q") == "second"


def test_cache_key_includes_settings(tmp_path):
    fake = FakeLLM(["a", "b"])
    cached = CachedLLM(fake, tmp_path)
    cached.generate("q", temperature=0.0)
    cached.generate("q", temperature=0.5)
    assert len(fake.prompts) == 2


def test_settings_read_from_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEY=abc\nGEMINI_MODEL=some-model\n", encoding="utf-8")
    s = config.load_settings(env)
    assert (s.gemini_api_key, s.gemini_model) == ("abc", "some-model")


def test_installed_app_uses_appdata(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert config.env_file() == tmp_path / "Roaming" / "TraceTale" / ".env"


def test_empty_reply_is_an_error_not_a_success():
    llm, _ = make([""])
    with pytest.raises(LLMError) as e:
        llm.generate("hi")
    assert e.value.code == "empty_reply"


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_retries_stop_at_the_deadline():
    clock = FakeClock()
    client = FakeClient([RATE_LIMIT] * 4)
    llm = GeminiLLM("k", "m", client_factory=lambda k: client, sleep=clock.sleep, clock=clock, deadline_seconds=50)
    with pytest.raises(LLMError) as e:
        llm.generate("hi")
    # Waits 31 s once; a second 31 s wait would pass the 50 s deadline, so it stops.
    assert e.value.code == "rate_limit"
    assert client.models.calls == 2
    assert clock.now == 31


def test_each_attempt_gets_only_the_remaining_time():
    clock = FakeClock()
    seen = []

    class Models:
        def generate_content(self, *, model, contents, config):
            seen.append(config.http_options.timeout)
            clock.now += min(50, config.http_options.timeout / 1000)  # slow server, cut off at the timeout
            raise BUSY

    class Client:
        models = Models()

    llm = GeminiLLM("k", "m", client_factory=lambda k: Client(), sleep=clock.sleep, clock=clock, deadline_seconds=120)
    with pytest.raises(LLMError):
        llm.generate("hi")
    assert seen[0] == 60_000
    assert all(t <= 60_000 for t in seen)
    assert clock.now <= 120 + 1


def test_real_sdk_connection_failure_says_no_internet():
    """Uses the real google-genai client (which sends with httpx2) against a closed local port."""
    from google import genai
    from google.genai import types

    def factory(key):
        return genai.Client(api_key=key, http_options=types.HttpOptions(base_url="http://127.0.0.1:1/"))

    llm = GeminiLLM("not-a-real-key", "test-model", client_factory=factory, sleep=lambda s: None)
    with pytest.raises(LLMError) as e:
        llm.generate("hi")
    assert e.value.code == "no_internet"


def test_httpx2_errors_are_mapped():
    import httpx2

    from engine.llm.gemini import translate_error

    assert translate_error(httpx2.ConnectError("x"), "m").code == "no_internet"
    assert translate_error(httpx2.ReadTimeout("x"), "m").code == "timeout"
