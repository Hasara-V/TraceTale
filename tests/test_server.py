"""Engine HTTP API: token check, test button, shutdown. Uses a fake model."""

import logging

import pytest
from fastapi.testclient import TestClient

from engine.llm import FakeLLM, LLMError
from engine.server import create_app

TOKEN = "t" * 43


@pytest.fixture(autouse=True)
def _tmp_workspace(tmp_path, monkeypatch):
    # Keep session databases out of the real %LOCALAPPDATA% during tests.
    monkeypatch.setattr("engine.server.session_dir", lambda: tmp_path / "sessions")


def client_for(**kwargs):
    return TestClient(create_app(TOKEN, **kwargs))


def auth(token=TOKEN):
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("headers", [{}, auth("wrong" * 10), {"Authorization": TOKEN}])
def test_requests_without_valid_token_are_rejected(headers):
    c = client_for()
    for method, path in [("get", "/health"), ("post", "/llm/test"), ("post", "/shutdown")]:
        assert getattr(c, method)(path, headers=headers).status_code == 401


def test_health_with_token():
    r = client_for().get("/health", headers=auth())
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_short_token_refused():
    with pytest.raises(ValueError):
        create_app("short")


def test_llm_test_skips_cache_and_reports_reply():
    calls = []

    def factory(**kwargs):
        calls.append(kwargs)
        return FakeLLM(["OK"])

    r = client_for(llm_factory=factory).post("/llm/test", headers=auth())
    assert r.json()["ok"] is True
    assert r.json()["reply"] == "OK"
    assert calls == [{"use_cache": False}]


def test_llm_test_returns_plain_error():
    def factory(**kwargs):
        raise LLMError("missing_key", "No API key set. Add GEMINI_API_KEY to the project .env file.")

    body = client_for(llm_factory=factory).post("/llm/test", headers=auth()).json()
    assert body == {
        "ok": False,
        "code": "missing_key",
        "message": "No API key set. Add GEMINI_API_KEY to the project .env file.",
    }


def test_shutdown_calls_hook():
    stopped = []
    r = client_for(on_shutdown=lambda: stopped.append(True)).post("/shutdown", headers=auth())
    assert r.status_code == 200 and stopped == [True]


def test_token_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    c = client_for()
    c.get("/health", headers=auth())
    c.get("/health", headers=auth("x" * 40))
    assert caplog.records, "expected request log lines"
    assert TOKEN not in caplog.text
