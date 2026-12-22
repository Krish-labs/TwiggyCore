"""Helpers for Stage 5 MCP tests over real localhost Streamable HTTP."""

import socket
import threading
import time
from contextlib import contextmanager

import httpx2
import uvicorn

from backend.app.main import app as fastapi_app
from backend.app.mcp_server.runtime import runtime


class BearerAuth(httpx2.Auth):
    def __init__(self, token: str):
        self.token = token

    def auth_flow(self, request):
        request.headers["Authorization"] = f"Bearer {self.token}"
        yield request


@contextmanager
def mcp_http_server(session_factory, app=None):
    """Run an ASGI app on a real loopback port with injected MCP sessions."""
    previous_factory = runtime.session_factory
    runtime.session_factory = session_factory
    target_app = app or fastapi_app

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    config = uvicorn.Config(
        target_app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        access_log=False,
        lifespan="on",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if not thread.is_alive():
            runtime.session_factory = previous_factory
            raise RuntimeError("MCP test server failed to start")
        if time.monotonic() > deadline:
            server.should_exit = True
            thread.join(timeout=5)
            runtime.session_factory = previous_factory
            raise RuntimeError("MCP test server startup timed out")
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        runtime.session_factory = previous_factory
