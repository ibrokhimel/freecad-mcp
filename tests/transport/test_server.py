"""Transport tests for aibridge.server (headless/direct and manual-pump modes, no Qt)."""
from __future__ import annotations

import json
import socket
import threading
import time

import pytest

from aibridge import protocol, server
from conftest import Client, fake_dispatch


# -- basics -----------------------------------------------------------------------

def test_round_trip_echoes_id_and_result(headless, client_factory, test_methods):
    test_methods("t_echo", lambda p: {"got": p})
    c = client_factory(headless.port, headless.token)
    resp = c.call("t_echo", {"a": 1})
    assert resp == {"id": 1, "ok": True, "result": {"got": {"a": 1}}}


@pytest.mark.parametrize("token", [None, "", "wrong", 123])
def test_token_required(headless, client_factory, test_methods, token):
    called = []
    test_methods("t_secret", lambda p: called.append(1) or {})
    c = client_factory(headless.port, headless.token)
    resp = c.call("t_secret", token=token)
    assert resp["ok"] is False
    assert resp["id"] == 1
    assert resp["error"]["code"] == protocol.UNAUTHORIZED
    assert "aibridge.json" in resp["error"]["hint"]
    assert called == []  # never reached the dispatcher
    # connection stays usable after a rejected request
    assert c.call("t_secret")["ok"] is True
    assert headless.unauthorized_count == 1


def test_unknown_method_error_shape(headless, client_factory):
    resp = client_factory(headless.port, headless.token).call("no_such_method")
    assert resp["ok"] is False and resp["id"] == 1
    assert set(resp["error"]) == {"code", "message", "hint", "details"}
    assert resp["error"]["code"] == protocol.UNKNOWN_METHOD


def test_bridge_error_from_method_is_preserved(headless, client_factory, test_methods):
    def bad(params):
        raise protocol.BridgeError(protocol.INVALID_PARAMS, "length must be > 0", hint="use 100", details={"f": "length"})

    test_methods("t_bad", bad)
    resp = client_factory(headless.port, headless.token).call("t_bad")
    assert resp["error"] == {"code": "INVALID_PARAMS", "message": "length must be > 0", "hint": "use 100",
                             "details": {"f": "length"}}


def test_exception_in_dispatch_becomes_internal(client_factory):
    def boom(method, params):
        raise RuntimeError("kaboom")

    srv = server.HeadlessServer(port=0, dispatch_fn=boom, write_discovery=False)
    srv.start()
    try:
        resp = client_factory(srv.port, srv.token).call("anything")
        assert resp["error"]["code"] == protocol.INTERNAL
        assert "kaboom" in resp["error"]["message"]
        assert "RuntimeError" in resp["error"]["details"]["traceback"]
    finally:
        srv.stop()


def test_invalid_dispatch_return_becomes_internal(client_factory):
    srv = server.HeadlessServer(port=0, dispatch_fn=lambda m, p: "not a dict", write_discovery=False)
    srv.start()
    try:
        resp = client_factory(srv.port, srv.token).call("x")
        assert resp["error"]["code"] == protocol.INTERNAL
    finally:
        srv.stop()


def test_malformed_requests(headless, client_factory, test_methods):
    test_methods("t_ok", lambda p: "fine")
    c = client_factory(headless.port, headless.token)
    resp = c.raw(b"this is not json\n")
    assert resp["id"] is None and resp["error"]["code"] == protocol.INVALID_PARAMS
    resp = c.raw(b"[1, 2]\n")
    assert resp["error"]["code"] == protocol.INVALID_PARAMS
    resp = c.call("t_ok", params=[1, 2])
    assert resp["error"]["code"] == protocol.INVALID_PARAMS
    resp = c.raw(json.dumps({"id": 9, "token": headless.token}).encode() + b"\n")
    assert resp["id"] == 9 and resp["error"]["code"] == protocol.INVALID_PARAMS
    # blank lines are ignored, the connection still works
    c.file.write(b"\n\n")
    assert c.call("t_ok")["result"] == "fine"


def test_null_params_treated_as_empty(headless, client_factory, test_methods):
    test_methods("t_params", lambda p: p)
    c = client_factory(headless.port, headless.token)
    resp = c.raw(json.dumps({"id": 1, "token": headless.token, "method": "t_params", "params": None}).encode() + b"\n")
    assert resp["result"] == {}


def test_response_keeps_action_id(client_factory):
    srv = server.HeadlessServer(port=0, write_discovery=False,
                                dispatch_fn=lambda m, p: {"id": "ignored", "ok": True, "result": 1, "action_id": 7})
    srv.start()
    try:
        resp = client_factory(srv.port, srv.token).call("x")
        assert resp == {"id": 1, "ok": True, "result": 1, "action_id": 7}
    finally:
        srv.stop()


# -- size limits ---------------------------------------------------------------------

def test_large_message_round_trip(headless, client_factory, test_methods):
    """A 6 MB payload (bigger than a typical base64 screenshot) passes both ways."""
    test_methods("t_len", lambda p: {"n": len(p["blob"]), "blob": p["blob"]})
    blob = "A" * (6 * 1024 * 1024)
    resp = client_factory(headless.port, headless.token).call("t_len", {"blob": blob})
    assert resp["result"]["n"] == len(blob)
    assert resp["result"]["blob"] == blob


def test_oversized_line_is_rejected_and_closed(headless, client_factory, monkeypatch):
    monkeypatch.setattr(protocol, "MAX_LINE_BYTES", 1024)
    c = client_factory(headless.port, headless.token)
    resp = c.raw(b'{"id":1,"blob":"' + b"x" * 5000 + b'"}\n')
    assert resp["error"]["code"] == protocol.INVALID_PARAMS
    assert "larger" in resp["error"]["message"]
    assert c.file.readline() == b""  # server closed the stream


# -- discovery file -------------------------------------------------------------------

def test_discovery_file_written_and_removed(discovery_dir):
    srv = server.HeadlessServer(port=0, dispatch_fn=fake_dispatch)
    srv.start()
    path = protocol.discovery_path()
    assert path.parent == discovery_dir / "FreeCAD" or path.parent == discovery_dir / ".freecad"
    info = json.loads(path.read_text(encoding="utf-8"))
    assert info["host"] == "127.0.0.1" and info["port"] == srv.port
    assert info["token"] == srv.token and len(info["token"]) == 32
    assert isinstance(info["pid"], int) and "freecad" in info
    srv.stop()
    assert not path.exists()


def test_discovery_file_of_other_instance_is_kept():
    srv = server.HeadlessServer(port=0, dispatch_fn=fake_dispatch)
    srv.start()
    path = protocol.discovery_path()
    path.write_text(json.dumps({"token": "someone-else"}), encoding="utf-8")
    srv.stop()
    assert path.exists()


def test_tokens_differ_per_start():
    a = server.HeadlessServer(port=0, write_discovery=False)
    b = server.HeadlessServer(port=0, write_discovery=False)
    assert a.token != b.token


# -- concurrency -------------------------------------------------------------------------

def test_concurrent_clients_are_serialised(headless, test_methods):
    in_flight = {"now": 0, "max": 0}
    lock = threading.Lock()

    def slow(params):
        with lock:
            in_flight["now"] += 1
            in_flight["max"] = max(in_flight["max"], in_flight["now"])
        time.sleep(0.002)
        with lock:
            in_flight["now"] -= 1
        return params["n"]

    test_methods("t_slow", slow)
    errors = []

    def worker(k):
        try:
            c = Client(headless.port, headless.token)
            for i in range(15):
                resp = c.call("t_slow", {"n": k * 100 + i})
                assert resp["id"] == i + 1 and resp["result"] == k * 100 + i
            c.close()
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(k,)) for k in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == []
    assert in_flight["max"] == 1  # one FreeCAD call at a time, even with 8 clients
    assert headless.request_count == 8 * 15


def test_client_count_tracks_connections(headless):
    a = Client(headless.port, headless.token)
    b = Client(headless.port, headless.token)
    a.call("ping_missing")
    b.call("ping_missing")
    assert headless.client_count == 2
    a.close()
    b.close()
    deadline = time.time() + 5
    while headless.client_count and time.time() < deadline:
        time.sleep(0.02)
    assert headless.client_count == 0
    assert headless.last_request_time is not None


# -- queued (main-thread) mode ------------------------------------------------------------

def test_manual_mode_runs_on_pumping_thread(test_methods):
    """Like the GUI QTimer: the request runs on the thread that calls process_pending()."""
    test_methods("t_thread", lambda p: threading.get_ident())
    srv = server.BridgeServer(port=0, mode="manual", dispatch_fn=fake_dispatch, write_discovery=False)
    srv.start()
    result = {}

    def client():
        c = Client(srv.port, srv.token)
        result["resp"] = c.call("t_thread")
        c.close()

    t = threading.Thread(target=client)
    t.start()
    deadline = time.time() + 10
    while t.is_alive() and time.time() < deadline:
        srv.process_pending(block_timeout=0.05)
    t.join(1)
    srv.stop()
    assert result["resp"]["result"] == threading.get_ident()


def test_busy_timeout_and_abandoned_job_is_skipped(test_methods):
    calls = []
    test_methods("t_late", lambda p: calls.append(1) or "ran")
    srv = server.BridgeServer(port=0, mode="manual", dispatch_fn=fake_dispatch, gui_timeout_s=0.3,
                              write_discovery=False)
    srv.start()
    try:
        c = Client(srv.port, srv.token)
        resp = c.call("t_late")  # nobody pumps -> times out
        assert resp["error"]["code"] == protocol.INTERNAL
        assert "busy" in resp["error"]["message"]
        assert srv.process_pending() == 0  # abandoned job is not executed afterwards
        assert calls == []
        c.close()
    finally:
        srv.stop()


def test_stop_fails_pending_jobs(test_methods):
    test_methods("t_never", lambda p: "ran")
    srv = server.BridgeServer(port=0, mode="manual", dispatch_fn=fake_dispatch, write_discovery=False)
    srv.start()
    job = server._Job("t_never", {})
    srv._queue.put(job)
    srv.stop()
    assert job.done.is_set() and job.response["error"]["code"] == protocol.INTERNAL


def test_process_pending_is_not_reentrant(test_methods):
    srv = server.BridgeServer(port=0, mode="manual", write_discovery=False)
    inner = {}

    def reenter(method, params):
        inner["ran"] = srv.process_pending()  # simulates Qt processEvents firing the timer
        return {"ok": True, "result": None}

    srv._dispatch = reenter
    srv._queue.put(server._Job("a", {}))
    srv._queue.put(server._Job("b", {}))
    assert srv.process_pending() == 2
    assert inner["ran"] == 0


# -- startup errors and module API -------------------------------------------------------

def test_port_in_use_has_clear_message():
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen()
    port = blocker.getsockname()[1]
    try:
        with pytest.raises(server.ServerStartError) as exc:
            server.HeadlessServer(port=port, write_discovery=False).start()
        msg = str(exc.value)
        assert str(port) in msg and "AIBRIDGE_PORT" in msg
    finally:
        blocker.close()


def test_module_api_start_stop(monkeypatch):
    monkeypatch.setenv("AIBRIDGE_PORT", "0")
    host, port = server.start(mode="direct", dispatch_fn=fake_dispatch)
    try:
        assert server.is_running() and port > 0
        assert server.start() == (host, port)  # idempotent
        st = server.status()
        assert st["running"] and st["port"] == port and st["mode"] == "direct"
        assert protocol.discovery_path().exists()
    finally:
        server.stop()
    assert not server.is_running()
    assert server.status() == {"running": False, "error": ""}
    assert not protocol.discovery_path().exists()


def test_module_api_records_start_error():
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen()
    try:
        with pytest.raises(server.ServerStartError):
            server.start(port=blocker.getsockname()[1], mode="direct")
        assert "already in use" in server.status()["error"]
    finally:
        blocker.close()
        server.last_error = ""


def test_missing_ops_layer_reports_internal(client_factory):
    if server.ops_layer_available():
        pytest.skip("aibridge.dispatcher is present in this checkout")
    srv = server.HeadlessServer(port=0, write_discovery=False)  # default lazy dispatcher
    srv.start()
    try:
        resp = client_factory(srv.port, srv.token).call("ping")
        assert resp["error"]["code"] == protocol.INTERNAL
        assert "ops layer is not loaded" in resp["error"]["message"]
    finally:
        srv.stop()
