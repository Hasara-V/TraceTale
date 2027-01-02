"""The engine's HTTP API. Every request needs the per-start token."""

from __future__ import annotations

import hmac
import logging
import time
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from engine.agents.cleaner import explain_findings
from engine.agents.storyteller import MAX_QUESTION, Storyteller, check_question, schema_card
from engine.config import cache_dir, session_dir
from engine.data import drivers
from engine.data.query import QueryError
from engine.data.sandbox_output import SandboxOutputError, compare_columns, read_output
from engine.data.workspace import Workspace, WorkspaceError
from engine.jobs import JobManager
from engine.llm import LLM, KeyedCache, LLMError, get_llm

VERSION = "0.1.0"
TEST_PROMPT = "Reply with the single word OK."

log = logging.getLogger("tracetale.engine")


# Request bodies live at module level: FastAPI resolves type hints by name, and
# "from __future__ import annotations" makes classes inside create_app() unresolvable.
class AddFiles(BaseModel):
    paths: list[str]


class CleanRequest(BaseModel):
    findings: list[str]


class SavePath(BaseModel):
    path: str


class QueryRequest(BaseModel):
    sql: str


class Clarification(BaseModel):
    question: str
    answer: str
    family: str | None = None  # set when TraceTale's code asked about an unclear word (agents/meanings.py)
    word: str | None = None


class AskRequest(BaseModel):
    question: str
    clarifications: list[Clarification] = []
    remember: bool = False  # keep the meaning of an unclear word for this workspace


class DriverRequest(BaseModel):
    """4E: checked again by the engine against the options it lists (drivers.options)."""
    table: str
    measure: dict
    date: dict
    split: dict
    period_a: str
    period_b: str


def create_app(
    token: str,
    *,
    llm_factory: Callable[..., LLM] = get_llm,
    on_shutdown: Callable[[], None] = lambda: None,
    workspace: Workspace | None = None,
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
    async def health():  # async: answered on the event loop, never queued behind busy worker threads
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

    ws = workspace or Workspace(session_dir())
    jobs = JobManager()
    app.state.workspace, app.state.jobs = ws, jobs

    @app.exception_handler(WorkspaceError)
    async def workspace_error(_request: Request, exc: WorkspaceError):
        return JSONResponse({"ok": False, "message": str(exc)}, status_code=400)

    @app.post("/workspace/files")
    def add_files(body: AddFiles):
        """Load files in the background. Each file is reported separately, so one bad file does not stop the rest."""
        paths = body.paths[:50]

        def work(job):
            added, errors = [], []
            for i, path in enumerate(paths, 1):
                job.set_step(f"Loading file {i} of {len(paths)}")
                cur = ws.cursor()
                job.on_cancel(cur.interrupt)
                try:
                    added += [t.to_dict() for t in ws.add_file(path, cur)]
                except WorkspaceError as e:
                    errors.append(str(e))
            return {"tables": added, "errors": errors}

        return {"job": jobs.start("load", work).view()}

    @app.get("/workspace")
    def workspace_tables():
        return {"tables": [t.to_dict() for t in ws.tables.values()]}

    @app.delete("/tables/{table_id}")
    def remove_table(table_id: str):
        ws.remove(table_id)
        return {"ok": True}

    @app.get("/tables/{table_id}/preview")
    def preview(table_id: str):
        return ws.preview(table_id)

    @app.post("/tables/{table_id}/profile")
    def profile(table_id: str):
        def work(job):
            job.set_step("Profiling columns")
            return ws.profile(table_id, job.check_cancel).to_dict()

        return {"job": jobs.start("profile", work, safe_errors=(WorkspaceError,)).view()}

    # Cleaning: ticked findings -> cleaned copy shown before and after -> Save (new file) or Discard.
    @app.post("/tables/{table_id}/clean")
    def clean(table_id: str, body: CleanRequest):
        findings = body.findings[:200]

        def work(job):
            job.set_step("Cleaning a copy of the table")
            return ws.clean(table_id, findings)

        return {"job": jobs.start("clean", work, safe_errors=(WorkspaceError,)).view()}

    @app.post("/tables/{table_id}/clean/discard")
    def clean_discard(table_id: str):
        ws.discard_clean(table_id)
        return {"ok": True}

    @app.post("/tables/{table_id}/clean/save")
    def clean_save(table_id: str, body: SavePath):
        # The path comes from the save dialog in Electron's main process, never from the window.
        return ws.save_clean(table_id, body.path)

    @app.post("/tables/{table_id}/clean/undo")
    def clean_undo(table_id: str):
        return ws.undo_clean(table_id)

    @app.post("/tables/{table_id}/explain")
    def explain(table_id: str):
        info = ws.tables.get(table_id)
        profile = ws.profiles.get(table_id)
        if not info or not profile:
            raise WorkspaceError("Profile the table first.")

        def work(job):
            job.set_step("Asking the AI to explain the findings")
            try:
                return {"explanations": explain_findings(llm_factory(), profile, info.display_name)}
            except LLMError as e:
                raise WorkspaceError(e.message) from e

        return {"job": jobs.start("explain", work, safe_errors=(WorkspaceError,)).view()}

    # Advanced: one read-only SELECT. Blocked or failed queries come back as a result with ok=False.
    @app.post("/workspace/query")
    def query(body: QueryRequest):
        sql = body.sql

        def work(job):
            job.set_step("Running the query")
            cur = ws.cursor()
            job.on_cancel(cur.interrupt)
            try:
                return {"ok": True, "query": ws.query(sql, cur).to_dict()}
            except QueryError as e:
                return {"ok": False, "kind": e.kind, "message": e.message}

        return {"job": jobs.start("query", work, safe_errors=(WorkspaceError,)).view()}

    # 4C/4D: a question becomes a plan, one SELECT and a traced summary. Rows left out wait for approval
    # (ask/{id}/run).
    def storyteller() -> Storyteller:
        """A Storyteller; without a working model it still asks about unclear words and writes plain summaries."""
        try:
            return Storyteller(ws, llm_factory(use_cache=False), KeyedCache(cache_dir() / "ask"))
        except LLMError as e:
            return Storyteller(ws, None, None, e)

    @app.get("/workspace/ask-context")
    def ask_context():
        return {"card": schema_card(ws), "max_question": MAX_QUESTION}

    @app.post("/workspace/ask")
    def ask(body: AskRequest):
        try:
            question = check_question(body.question)
        except ValueError as e:
            raise WorkspaceError(str(e)) from e
        clar = [{k: (v[:500] if isinstance(v, str) else v) for k, v in c.model_dump().items() if v is not None}
                for c in body.clarifications[:4]]

        def work(job):
            job.set_step("Asking the AI for a plan and SQL")
            cur = ws.cursor()
            job.on_cancel(cur.interrupt)
            try:
                return {"ok": True, "ask": storyteller().ask(question, clar, cur, remember=body.remember).to_dict()}
            except LLMError as e:
                return {"ok": False, "kind": "ai", "message": e.message}
            except QueryError as e:
                return {"ok": False, "kind": e.kind, "message": e.message}

        return {"job": jobs.start("ask", work, safe_errors=(WorkspaceError,)).view()}

    @app.post("/workspace/ask/{ask_id}/run")
    def ask_run(ask_id: str):
        rec = ws.asks.get(ask_id)
        if not rec:
            raise WorkspaceError("That question is not in this session.")

        def work(job):
            job.set_step("Running the approved plan")
            cur = ws.cursor()
            job.on_cancel(cur.interrupt)
            try:
                rec.approved = True
                return {"ok": True, "ask": storyteller().run(rec, cur).to_dict()}
            except QueryError as e:
                return {"ok": False, "kind": e.kind, "message": e.message}

        return {"job": jobs.start("query", work, safe_errors=(WorkspaceError,)).view()}

    @app.delete("/workspace/meanings/{family}")
    def forget_meaning(family: str):
        """'Change' on a kept meaning: forget it, so the next question asks again."""
        return {"ok": True, "forgotten": ws.meanings.pop(family, None) is not None}

    # 4E: explain a change. Code only, no AI: nothing is sent to Gemini.
    @app.get("/workspace/drivers/options")
    def driver_options():
        return {"options": drivers.options(schema_card(ws))}

    @app.post("/workspace/drivers")
    def driver_run(body: DriverRequest):
        request = body.model_dump()

        def work(job):
            job.set_step("Splitting the change by segment")
            cur = ws.cursor()
            job.on_cancel(cur.interrupt)
            try:
                return {"ok": True, "result": drivers.run(ws, request, cur)}
            except drivers.DriverError as e:
                return {"ok": False, "kind": "error", "message": e.message}
            except QueryError as e:
                return {"ok": False, "kind": e.kind, "message": e.message}

        return {"job": jobs.start("drivers", work, safe_errors=(WorkspaceError,)).view()}

    @app.get("/workspace/query-tables")
    def query_tables():
        return {"tables": ws.query_tables()}

    @app.post("/workspace/joins")
    def joins():
        def work(job):
            job.set_step("Comparing columns across tables")
            return {"joins": ws.joins()}

        return {"job": jobs.start("joins", work, safe_errors=(WorkspaceError,)).view()}

    @app.get("/jobs/{job_id}")
    async def job_status(job_id: str):
        job = jobs.get(job_id)
        if not job:
            return JSONResponse({"ok": False, "message": "Unknown job."}, status_code=404)
        return job.view()

    @app.post("/jobs/{job_id}/cancel")
    def job_cancel(job_id: str):
        return {"cancelled": jobs.cancel(job_id)}

    # Sandbox data: the main process moves these bytes between the engine and the sandbox window.
    @app.get("/tables/{table_id}/arrow")
    def table_arrow(table_id: str):
        return Response(ws.export_arrow(table_id), media_type="application/vnd.apache.arrow.stream")

    @app.post("/tables/{table_id}/sandbox-output")
    async def sandbox_output(table_id: str, request: Request):
        """Check an untrusted sandbox result against the table it came from."""
        info = ws.tables.get(table_id)
        if not info:
            raise WorkspaceError("That table is not in the workspace.")
        try:
            after = read_output(await request.body())
        except SandboxOutputError as e:
            return {"ok": False, "message": str(e)}
        changes = compare_columns(ws.arrow_table(table_id), after)
        return {
            "ok": True,
            "rows_before": info.rows,
            "rows_after": after.num_rows,
            "columns_before": len(info.columns),
            "columns_after": after.num_columns,
            "column_changes": changes.to_dict(),
            "column_summary": changes.summary(),
        }

    @app.post("/shutdown")
    def shutdown():
        jobs.shutdown()
        on_shutdown()
        return {"status": "stopping"}

    return app
