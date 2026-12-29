"""Start the real engine process the way Electron does, and check how it starts and stops."""

import io
import logging
import secrets
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from engine import main as engine_main
from engine.main import bind_free_port, parent_alive

REPO = Path(__file__).resolve().parent.parent


def start_engine(parent_pid):
    proc = subprocess.Popen(
        [sys.executable, "-m", "engine.main", "--parent-pid", str(parent_pid)],
        cwd=REPO, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    token = secrets.token_urlsafe(32)
    proc.stdin.write(token + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline().strip()
    assert line.startswith("READY "), f"engine did not start: {line!r} {proc.stderr.read() if proc.poll() is not None else ''}"
    return proc, token, int(line.split()[1])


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
    stderr = proc.stderr.read()
    assert token not in stderr
    assert "stdin closed" in stderr


def test_engine_stops_when_parent_dies():
    parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"])
    proc, token, port = start_engine(parent.pid)  # stdin stays open; only the parent check can stop it
    parent.wait()
    try:
        assert wait_exit(proc) == 0
        assert "parent process exited" in proc.stderr.read()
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
