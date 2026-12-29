"""Background jobs, so long work never blocks the engine. The window polls for progress."""

from __future__ import annotations

import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

MAX_FINISHED_JOBS = 200


class Cancelled(Exception):
    pass


@dataclass
class Job:
    id: str
    kind: str
    state: str = "running"  # running, done, failed, cancelled
    step: str = "Starting…"
    started: float = field(default_factory=time.monotonic)
    finished: float | None = None
    result: Any = None
    error: str | None = None
    _cancel: threading.Event = field(default_factory=threading.Event)
    _on_cancel: list[Callable[[], None]] = field(default_factory=list)

    # Called by the work function.
    def set_step(self, step: str) -> None:
        self.check_cancel()
        self.step = step

    def check_cancel(self) -> None:
        if self._cancel.is_set():
            raise Cancelled()

    def on_cancel(self, fn: Callable[[], None]) -> None:
        """Register a way to interrupt work in progress (for example a DuckDB query)."""
        self._on_cancel.append(fn)

    def view(self) -> dict:
        elapsed = (self.finished or time.monotonic()) - self.started
        out = {"id": self.id, "kind": self.kind, "state": self.state, "step": self.step,
               "seconds": round(elapsed, 2)}
        if self.state == "done":
            out["result"] = self.result
        if self.state == "failed":
            out["error"] = self.error
        return out


class JobManager:
    def __init__(self, workers: int = 2) -> None:
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="job")
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()

    def start(self, kind: str, fn: Callable[[Job], Any], safe_errors: tuple[type[Exception], ...] = ()) -> Job:
        job = Job(uuid.uuid4().hex, kind)
        with self.lock:
            self.jobs[job.id] = job
            self._trim()

        def run() -> None:
            try:
                job.result = fn(job)
                job.state = "done"
            except Cancelled:
                job.state = "cancelled"
            except safe_errors as e:
                job.state, job.error = "failed", str(e)
            except Exception as e:
                if job._cancel.is_set():
                    job.state = "cancelled"  # e.g. DuckDB reports an interrupted query as an error
                else:
                    job.state = "failed"
                    job.error = f"Unexpected problem: {type(e).__name__}: {e}"
                    traceback.print_exc()
            finally:
                job.finished = time.monotonic()
                job.step = {"done": "Finished", "cancelled": "Stopped", "failed": "Failed"}.get(job.state, job.step)

        self.pool.submit(run)
        return job

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job or job.state != "running":
            return False
        job._cancel.set()
        for fn in job._on_cancel:
            try:
                fn()
            except Exception:
                pass
        return True

    def _trim(self) -> None:
        done = [j for j in self.jobs.values() if j.state != "running"]
        for j in sorted(done, key=lambda j: j.started)[: max(0, len(done) - MAX_FINISHED_JOBS)]:
            self.jobs.pop(j.id, None)

    def shutdown(self) -> None:
        for job_id in list(self.jobs):
            self.cancel(job_id)
        self.pool.shutdown(wait=False, cancel_futures=True)
