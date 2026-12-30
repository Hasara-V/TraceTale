"""Start the engine. Launched by Electron; not meant to be started by hand.

Protocol:
  1. Electron writes the random token as the first line of stdin, and keeps stdin open.
  2. The engine binds 127.0.0.1 on a free port and prints "READY <port>" on stdout.
  3. The engine exits when asked (/shutdown), when stdin closes, or when the parent process dies.
"""

from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
import time

import uvicorn

from engine.server import create_app

HOST = "127.0.0.1"
PARENT_CHECK_SECONDS = 2.0


def parent_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        SYNCHRONIZE = 0x00100000
        WAIT_TIMEOUT = 0x102
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def watch_stdin(stop: callable) -> None:
    # Blocks until Electron closes the pipe, which also happens if Electron is killed.
    while sys.stdin.readline():
        pass
    stop("stdin closed")


def watch_parent(pid: int, stop: callable) -> None:
    while parent_alive(pid):
        time.sleep(PARENT_CHECK_SECONDS)
    stop("parent process exited")


def bind_free_port() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((HOST, 0))
    sock.listen(64)
    return sock


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tracetale-engine")
    parser.add_argument("--parent-pid", type=int, required=True)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="engine: %(message)s")
    # Library request logs add noise; keep only their warnings.
    # google-genai uses httpx2 for its requests, which has its own loggers.
    for noisy in ("httpx", "httpcore", "httpx2", "httpcore2", "google_genai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    log = logging.getLogger("tracetale.engine")

    token = sys.stdin.readline().strip()
    if len(token) < 32:
        log.error("no valid token on stdin")
        return 2

    server: uvicorn.Server | None = None

    def stop(reason: str) -> None:
        # Hard stop if the graceful one hangs. Daemon, so it never delays a normal exit.
        # Started before logging: a full stderr pipe would otherwise block the stop itself.
        hard_stop = threading.Timer(5.0, lambda: os._exit(0))
        hard_stop.daemon = True
        hard_stop.start()
        if server is not None:
            server.should_exit = True
        log.info("stopping: %s", reason)

    app = create_app(token, on_shutdown=lambda: stop("shutdown requested"))
    del token

    sock = bind_free_port()
    port = sock.getsockname()[1]
    config = uvicorn.Config(
        app, log_config=None, access_log=False, loop="asyncio", http="h11", lifespan="off", ws="none"
    )
    server = uvicorn.Server(config)

    threading.Thread(target=watch_stdin, args=(stop,), daemon=True).start()
    threading.Thread(target=watch_parent, args=(args.parent_pid, stop), daemon=True).start()

    print(f"READY {port}", flush=True)
    log.info("listening on %s:%d", HOST, port)
    try:
        server.run(sockets=[sock])
    finally:
        app.state.workspace.close()  # session copies are deleted; original files were never touched
    return 0


if __name__ == "__main__":
    sys.exit(main())
