"""The engine's HTTP API. Every request needs the per-start token."""

from __future__ import annotations

import hmac
import logging
import time
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from engine.llm import LLM, LLMError, get_llm

VERSION = "0.1.0"
TEST_PROMPT = "Reply with the single word OK."

log = logging.getLogger("tracetale.engine")


def create_app(
    token: str,
    *,
    llm_factory: Callable[..., LLM] = get_llm,
    on_shutdown: Callable[[], None] = lambda: None,
) -> FastAPI:
    if len(token) < 32:
        raise ValueError("token is too short")
    expected = f"Bearer {token}".encode("utf-8")
    app = FastAPI(title="TraceTale engine", version=VERSION, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def require_token(request: Request, call_next):
        supplied = request.headers.get("authorization", "").encode("utf-8")
        if not hmac.compare_digest(supplied, expected):
            # Log only method, path and status. Never headers, so the token cannot leak.
            log.info("%s %s 401", request.method, request.url.path)
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        response = await call_next(request)
        log.info("%s %s %s", request.method, request.url.path, response.status_code)
        return response

    @app.get("/health")
    def health():
        return {"status": "ok", "version": VERSION}

    @app.post("/llm/test")
    def llm_test():
        # Skips the answer cache so the button always makes a real call.
        start = time.perf_counter()
        try:
            llm = llm_factory(use_cache=False)
            reply = llm.generate(TEST_PROMPT)
        except LLMError as e:
            return {"ok": False, "code": e.code, "message": e.message}
        ms = round((time.perf_counter() - start) * 1000)
        return {
            "ok": True,
            "model": llm.model,
            "reply": reply.strip()[:200],
            "message": f"Gemini replied in {ms} ms.",
        }

    @app.post("/shutdown")
    def shutdown():
        on_shutdown()
        return {"status": "stopping"}

    return app
