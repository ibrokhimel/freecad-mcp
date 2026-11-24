"""Fake AI Bridge: a threaded TCP server speaking the JSON-lines contract (docs/rpc-contract.md).

WHY: lets us test the MCP server end-to-end (MCP client -> tools -> TCP -> "FreeCAD") without FreeCAD.
Handlers are plain functions ``params -> response-dict`` so each test scripts exactly what the addon
would answer.
"""
from __future__ import annotations

import json
import socket
import socketserver
import threading
from pathlib import Path
from typing import Any, Callable

import pytest

from freecad_ai_mcp.bridge_client import BridgeClient

Handler = Callable[[dict], dict]


def ok(result: Any, action_id: int | None = None) -> dict:
    resp = {"ok": True, "result": result}
    if action_id is not None:
        resp["action_id"] = action_id
    return resp


def fail(code: str, message: str, hint: str = "", details: dict | None = None, action_id: int | None = None) -> dict:
    resp = {"ok": False, "error": {"code": code, "message": message, "hint": hint, "details": details or {}}}
    if action_id is not None:
        resp["action_id"] = action_id
    return resp


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True


class FakeBridge:
    """Start/stop/restart a fake addon; it (re)writes the discovery file like the real addon does."""

    def __init__(self, discovery_file: Path, token: str = "tok-1"):
        self.discovery_file = discovery_file
        self.token = token
        self.requests: list[dict] = []
        self.handlers: dict[str, Handler] = {"ping": lambda p: ok(
            {"freecad_version": "1.1.4", "gui": True, "document": "Design", "paused": False,
             "code_execution_enabled": False})}
        self.connections = 0
        self._server: socketserver.ThreadingTCPServer | None = None
        self._conns: list[socket.socket] = []

    @property
    def port(self) -> int:
        assert self._server is not None
        return self._server.server_address[1]

    def start(self) -> "FakeBridge":
        bridge = self

        class _Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                bridge.connections += 1
                bridge._conns.append(self.connection)
                for raw in self.rfile:
                    req = json.loads(raw)
                    bridge.requests.append(req)
                    if req.get("token") != bridge.token:
                        resp = fail("UNAUTHORIZED", "bad token")
                    elif req["method"] not in bridge.handlers:
                        resp = fail("UNKNOWN_METHOD", f"unknown method {req['method']}")
                    else:
                        resp = bridge.handlers[req["method"]](req.get("params") or {})
                    resp["id"] = req.get("id")
                    try:
                        self.wfile.write((json.dumps(resp) + "\n").encode())
                    except OSError:
                        return

        self._server = _Server(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.write_discovery()
        return self

    def write_discovery(self) -> None:
        self.discovery_file.parent.mkdir(parents=True, exist_ok=True)
        self.discovery_file.write_text(json.dumps(
            {"host": "127.0.0.1", "port": self.port, "token": self.token, "pid": 1234, "freecad": "1.1.4"}))

    def stop(self) -> None:
        """Like quitting FreeCAD: stop listening and drop open connections."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        for c in self._conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            c.close()
        self._conns.clear()

    def restart(self, new_token: str) -> None:
        """Like restarting FreeCAD: new token (and here a new port), discovery file rewritten."""
        self.stop()
        self.token = new_token
        self.start()

    def last(self, method: str) -> dict:
        return [r for r in self.requests if r["method"] == method][-1]


@pytest.fixture(autouse=True)
def _no_env_overrides(monkeypatch):
    for key in ("AIBRIDGE_HOST", "AIBRIDGE_PORT", "AIBRIDGE_TOKEN"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def fake(tmp_path):
    bridge = FakeBridge(tmp_path / "FreeCAD" / "aibridge.json").start()
    yield bridge
    bridge.stop()


@pytest.fixture
def client(fake):
    c = BridgeClient(discovery_file=fake.discovery_file, timeout=5)
    yield c
    c.close()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
