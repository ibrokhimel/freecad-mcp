"""Shared fixtures for transport tests: path setup, a fake dispatcher and a running server."""
from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

import pytest

ADDON = Path(__file__).resolve().parents[2] / "addon" / "AIBridge"
if str(ADDON) not in sys.path:
    sys.path.insert(0, str(ADDON))

from aibridge import protocol, registry, server  # noqa: E402


def fake_dispatch(method: str, params: dict) -> dict:
    """Stand-in for aibridge.dispatcher.dispatch: registry lookup + error mapping only.

    WHY: the real dispatcher needs FreeCAD documents; transport tests only care that
    whatever dispatch returns reaches the client unchanged.
    """
    spec = registry.get(method)
    if spec is None:
        return {"ok": False, "error": protocol.BridgeError(
            protocol.UNKNOWN_METHOD, f"Unknown method '{method}'.").to_dict()}
    try:
        return {"ok": True, "result": spec.fn(params)}
    except protocol.BridgeError as exc:
        return {"ok": False, "error": exc.to_dict()}


@pytest.fixture(autouse=True)
def discovery_dir(tmp_path, monkeypatch):
    """Point the discovery file at a temp dir so tests never touch the real %APPDATA%."""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path


@pytest.fixture
def test_methods():
    """Register throw-away methods in the global registry and remove them afterwards."""
    names = []

    def add(name, fn, **kw):
        kw.setdefault("needs_document", False)
        registry.method(name, **kw)(fn)
        names.append(name)

    yield add
    for n in names:
        registry.METHODS.pop(n, None)


@pytest.fixture
def headless():
    srv = server.HeadlessServer(port=0, dispatch_fn=fake_dispatch)
    srv.start()
    yield srv
    srv.stop()


class Client:
    """Minimal line-JSON client, like the MCP server's RPC client."""

    def __init__(self, port: int, token: str | None):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.file = self.sock.makefile("rwb")
        self.token = token
        self._id = 0

    def call(self, method, params=None, token="__default__", **extra):
        self._id += 1
        req = {"id": self._id, "method": method, "params": {} if params is None else params, **extra}
        tok = self.token if token == "__default__" else token
        if tok is not None:
            req["token"] = tok
        return self.raw(json.dumps(req).encode() + b"\n")

    def raw(self, data: bytes) -> dict:
        self.file.write(data)
        self.file.flush()
        line = self.file.readline()
        assert line, "server closed the connection"
        return json.loads(line)

    def close(self):
        try:
            self.file.close()
            self.sock.close()
        except OSError:
            pass


@pytest.fixture
def client_factory():
    clients = []

    def make(port, token):
        c = Client(port, token)
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.close()
