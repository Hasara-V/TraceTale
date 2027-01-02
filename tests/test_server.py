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


# ------------------------------------------------------------------ cleaning routes


def wait(c, job):
    import time

    for _ in range(300):
        job = c.get(f"/jobs/{job['id']}", headers=auth()).json()
        if job["state"] != "running":
            return job
        time.sleep(0.05)
    pytest.fail("job did not finish")


@pytest.fixture
def loaded(tmp_path):
    src = tmp_path / "small.csv"
    src.write_bytes(b"id,qty\n" + b"".join(f"{i},{i % 4}\n".encode() for i in range(1, 41)) + b"41,lots\n")
    replies = []
    c = client_for(llm_factory=lambda **kw: FakeLLM(replies or ["{}"]))
    job = c.post("/workspace/files", json={"paths": [str(src)]}, headers=auth()).json()["job"]
    table = wait(c, job)["result"]["tables"][0]
    prof = wait(c, c.post(f"/tables/{table['id']}/profile", headers=auth()).json()["job"])["result"]
    return c, table, prof, src, replies


def test_clean_save_and_undo_over_http(loaded, tmp_path):
    c, table, prof, src, _ = loaded
    tid = table["id"]
    assert "wrong_type:qty" in [i["id"] for i in prof["issues"]]
    res = wait(c, c.post(f"/tables/{tid}/clean", json={"findings": ["wrong_type:qty"]}, headers=auth()).json()["job"])
    assert res["state"] == "done" and res["result"]["cells_changed"] == 1
    out = tmp_path / "small_cleaned.csv"
    saved = c.post(f"/tables/{tid}/clean/save", json={"path": str(out)}, headers=auth()).json()
    assert saved["ok"] and out.read_text(encoding="utf-8").splitlines()[-1] == "41,"
    assert c.post(f"/tables/{tid}/clean/undo", headers=auth()).json()["table"]["cleaned"] == 0
    refused = c.post(f"/tables/{tid}/clean/save", json={"path": str(src)}, headers=auth())
    assert refused.status_code == 400  # nothing to save, and never the original


def test_clean_refuses_unknown_findings_over_http(loaded):
    c, table, *_ = loaded
    job = c.post(f"/tables/{table['id']}/clean", json={"findings": ["nope:x"]}, headers=auth()).json()["job"]
    done = wait(c, job)
    assert done["state"] == "failed" and "Profile the table again" in done["error"]


def test_explain_uses_the_model_and_checks_numbers(loaded):
    import json

    c, table, prof, _, replies = loaded
    replies.append(json.dumps({"wrong_type:qty": "One value is text, not a number; check the source system."}))
    done = wait(c, c.post(f"/tables/{table['id']}/explain", headers=auth()).json()["job"])
    assert done["state"] == "done"
    assert done["result"]["explanations"]["wrong_type:qty"]["text"].startswith("One value is text")


def test_ask_shows_a_plan_waits_for_approval_then_runs(loaded, tmp_path, monkeypatch):
    import json

    monkeypatch.setattr("engine.server.cache_dir", lambda: tmp_path / "cache")
    c, table, _, _, replies = loaded
    ctx = c.get("/workspace/ask-context", headers=auth()).json()
    assert [t["name"] for t in ctx["card"]["tables"]] == ["small"]
    replies.append(json.dumps({"status": "plan", "plan": {
        "measure": {"name": "rows", "definition": "Rows with a quantity."},
        "filters": [], "excluded_rows": [{"description": "Rows without a whole-number qty", "table": "small",
                                          "keep": "qty IS NOT NULL"}],
        "assumptions": [], "sql": "SELECT count(*) AS n FROM small WHERE qty IS NOT NULL", "chart": "none"}}))
    done = wait(c, c.post("/workspace/ask", json={"question": "How many rows have a qty?"}, headers=auth()).json()["job"])
    ask = done["result"]["ask"]
    assert ask["needs_approval"] and ask["query"] is None
    assert (ask["left_out"][0]["rows_left_out"], ask["left_out"][0]["rows_total"]) == (1, 41)
    replies[:] = [json.dumps({"summary": "There are {r1.n} rows with a quantity."})]
    ran = wait(c, c.post(f"/workspace/ask/{ask['id']}/run", headers=auth()).json()["job"])["result"]
    assert ran["ok"] and ran["ask"]["query"]["rows"] == [[40]] and ran["ask"]["approved"]
    assert ran["ask"]["summary"]["by"] == "ai" and ran["ask"]["summary"]["text"] == "There are 40 rows with a quantity."
    assert [n["text"] for n in ran["ask"]["summary"]["notes"]] == ["1 of 41 rows in small are left out: rows with no qty."]
    assert c.post("/workspace/ask", json={"question": "  "}, headers=auth()).status_code == 400
    assert c.post("/workspace/ask/nope/run", headers=auth()).status_code == 400


def test_unclear_words_are_asked_by_code_and_a_kept_meaning_can_be_forgotten(loaded, tmp_path, monkeypatch):
    monkeypatch.setattr("engine.server.cache_dir", lambda: tmp_path / "cache")
    c = loaded[0]
    first = wait(c, c.post("/workspace/ask", json={"question": "What were total sales?"}, headers=auth()).json()["job"])
    ask = first["result"]["ask"]
    assert (ask["status"], ask["clarify_family"], ask["calls"]) == ("clarify", "money", 0)
    answer = {"family": "money", "word": "sales", "question": ask["clarify_question"], "answer": "Number of rows"}
    c.post("/workspace/ask", json={"question": "What were total sales?", "clarifications": [answer],
                                   "remember": True}, headers=auth())
    assert c.delete("/workspace/meanings/money", headers=auth()).json() == {"ok": True, "forgotten": True}
    assert c.delete("/workspace/meanings/money", headers=auth()).json() == {"ok": True, "forgotten": False}


def test_driver_analysis_routes_list_options_and_refuse_unlisted_requests(loaded):
    c = loaded[0]
    opts = c.get("/workspace/drivers/options", headers=auth()).json()["options"]
    assert [t["name"] for t in opts["tables"]] == ["small"] and opts["min_rows"] == 30
    bad = {"table": "small", "measure": {"kind": "count"}, "date": {"table": "small", "column": "id", "path": []},
           "split": {"table": "small", "column": "qty", "path": []}, "period_a": "2018-01", "period_b": "2018-03"}
    done = wait(c, c.post("/workspace/drivers", json=bad, headers=auth()).json()["job"])
    assert done["result"] == {"ok": False, "kind": "error", "message": "Pick the date that sets the month from the list."}
    assert c.post("/workspace/drivers", json={"table": "small"}, headers=auth()).status_code == 422
