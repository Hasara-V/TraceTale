"""Start the real engine process the way Electron does, and check how it starts and stops."""

import io
import logging
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from engine import main as engine_main
from engine.main import bind_free_port, parent_alive

REPO = Path(__file__).resolve().parent.parent


def start_engine(parent_pid, local_appdata=None):
    import os
    import tempfile

    # Session databases go to a temporary folder, not the real %LOCALAPPDATA%.
    env = {**os.environ, "LOCALAPPDATA": str(local_appdata or tempfile.mkdtemp(prefix="tt-engine-"))}
    proc = subprocess.Popen(
        [sys.executable, "-m", "engine.main", "--parent-pid", str(parent_pid)],
        cwd=REPO, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    token = secrets.token_urlsafe(32)
    proc.stdin.write(token + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline().strip()
    assert line.startswith("READY "), f"engine did not start: {line!r} {proc.stderr.read() if proc.poll() is not None else ''}"
    # Keep reading the log, like Electron does. A full pipe would block the engine's logging.
    proc.log_lines = []
    proc.log_reader = threading.Thread(target=lambda: proc.log_lines.extend(proc.stderr), daemon=True)
    proc.log_reader.start()
    return proc, token, int(line.split()[1])


def engine_log(proc) -> str:
    """Everything the engine logged. Call after it has exited."""
    proc.log_reader.join(timeout=5)
    return "".join(proc.log_lines)


def wait_exit(proc, seconds=10):
    try:
        return proc.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        proc.kill()
        pytest.fail("engine did not exit on its own")


def test_bind_is_localhost_only():
    sock = bind_free_port()
    try:
        host, port = sock.getsockname()
        assert host == "127.0.0.1" and port > 0
    finally:
        sock.close()


def test_parent_alive():
    import os

    assert parent_alive(os.getpid())
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    assert not parent_alive(dead.pid)


def test_engine_serves_with_token_and_stops_when_stdin_closes():
    import os

    proc, token, port = start_engine(os.getpid())
    try:
        url = f"http://127.0.0.1:{port}/health"
        assert httpx.get(url).status_code == 401
        assert httpx.get(url, headers={"Authorization": f"Bearer {token}"}).status_code == 200
    finally:
        proc.stdin.close()  # what Windows does when Electron dies
    assert wait_exit(proc) == 0
    stderr = engine_log(proc)
    assert token not in stderr
    assert "stdin closed" in stderr


def test_engine_stops_when_parent_dies():
    parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"])
    proc, token, port = start_engine(parent.pid)  # stdin stays open; only the parent check can stop it
    parent.wait()
    try:
        assert wait_exit(proc) == 0
        assert "parent process exited" in engine_log(proc)
    finally:
        proc.stdin.close()


def test_shutdown_endpoint_stops_engine():
    import os

    proc, token, port = start_engine(os.getpid())
    try:
        started = time.perf_counter()
        r = httpx.post(f"http://127.0.0.1:{port}/shutdown", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        assert wait_exit(proc) == 0
        # The 5 s hard-stop timer must not delay a normal exit.
        assert time.perf_counter() - started < 2.0
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.stdin.close()


def test_sdk_request_lines_are_not_logged():
    """The engine quiets httpx2, the HTTP client google-genai actually uses."""
    for name in ("httpx", "httpx2", "google_genai"):
        logging.getLogger(name).setLevel(logging.NOTSET)
    # Empty stdin means no token, so main() sets up logging and exits early with code 2.
    old = sys.stdin
    sys.stdin = io.StringIO("")
    try:
        assert engine_main.main(["--parent-pid", "1"]) == 2
    finally:
        sys.stdin = old
    assert logging.getLogger("httpx2").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("google_genai.models").getEffectiveLevel() >= logging.WARNING


GEO = REPO / "data" / "olist" / "olist_geolocation_dataset.csv"


def wait_job(port, token, job_id, seconds=120):
    h = {"Authorization": f"Bearer {token}"}
    deadline = time.time() + seconds
    while time.time() < deadline:
        job = httpx.get(f"http://127.0.0.1:{port}/jobs/{job_id}", headers=h).json()
        if job["state"] != "running":
            return job
        time.sleep(0.1)
    pytest.fail("job did not finish")


@pytest.mark.skipif(not GEO.exists(), reason="Olist not downloaded")
def test_engine_stays_responsive_while_profiling_a_million_rows():
    import os

    proc, token, port = start_engine(os.getpid())
    h = {"Authorization": f"Bearer {token}"}
    base = f"http://127.0.0.1:{port}"
    try:
        job = httpx.post(f"{base}/workspace/files", json={"paths": [str(GEO)]}, headers=h).json()["job"]
        loaded = wait_job(port, token, job["id"])
        table = loaded["result"]["tables"][0]
        assert table["rows"] == 1_000_163
        prof = httpx.post(f"{base}/tables/{table['id']}/profile", headers=h).json()["job"]
        worst, checks = 0.0, 0
        # One kept-open connection, like Electron. (A new httpx client per request costs ~130 ms by itself.)
        with httpx.Client(headers=h) as c:
            while c.get(f"{base}/jobs/{prof['id']}").json()["state"] == "running":
                t = time.perf_counter()
                assert c.get(f"{base}/health").status_code == 200
                worst = max(worst, time.perf_counter() - t)
                checks += 1
                time.sleep(0.05)
        print(f"\n    slowest /health during profiling: {worst * 1000:.0f} ms over {checks} checks")
        assert checks > 10
        assert worst < 0.1
        assert wait_job(port, token, prof["id"])["state"] == "done"
    finally:
        proc.stdin.close()
        wait_exit(proc)


@pytest.mark.skipif(not GEO.exists(), reason="Olist not downloaded")
def test_stop_button_cancels_a_running_job():
    import os

    proc, token, port = start_engine(os.getpid())
    h = {"Authorization": f"Bearer {token}"}
    base = f"http://127.0.0.1:{port}"
    try:
        job = httpx.post(f"{base}/workspace/files", json={"paths": [str(GEO)]}, headers=h).json()["job"]
        table = wait_job(port, token, job["id"])["result"]["tables"][0]
        prof = httpx.post(f"{base}/tables/{table['id']}/profile", headers=h).json()["job"]
        time.sleep(0.3)
        assert httpx.post(f"{base}/jobs/{prof['id']}/cancel", headers=h).json()["cancelled"] is True
        assert wait_job(port, token, prof["id"], 10)["state"] == "cancelled"
        assert httpx.get(f"{base}/health", headers=h).status_code == 200
    finally:
        proc.stdin.close()
        wait_exit(proc)


def test_session_database_is_deleted_when_engine_stops(tmp_path):
    import os

    proc, token, port = start_engine(os.getpid(), local_appdata=tmp_path)
    sessions = tmp_path / "TraceTale" / "sessions"
    assert list(sessions.glob("session-*.duckdb"))
    proc.stdin.close()
    assert wait_exit(proc) == 0
    assert not list(sessions.glob("session-*"))
