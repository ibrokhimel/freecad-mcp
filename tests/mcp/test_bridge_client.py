"""BridgeClient against the fake bridge: discovery, auth token, errors, reconnect, timeouts."""
from __future__ import annotations

import json
import time

import pytest
from conftest import fail, free_port, ok

from freecad_ai_mcp.bridge_client import (
    DEFAULT_TIMEOUT,
    LONG_TIMEOUT,
    BridgeCallError,
    BridgeClient,
    BridgeUnavailable,
    load_discovery,
)


def test_discovery_file_is_read_and_token_sent(fake, client):
    d = load_discovery(fake.discovery_file)
    assert (d.host, d.port, d.token, d.freecad) == ("127.0.0.1", fake.port, "tok-1", "1.1.4")

    resp = client.call("ping")
    assert resp.result["freecad_version"] == "1.1.4"
    req = fake.last("ping")
    assert req["token"] == "tok-1"
    assert req["params"] == {}
    assert isinstance(req["id"], int)


def test_env_overrides_discovery_file(fake, monkeypatch):
    monkeypatch.setenv("AIBRIDGE_TOKEN", "from-env")
    monkeypatch.setenv("AIBRIDGE_PORT", "12345")
    d = load_discovery(fake.discovery_file)
    assert (d.port, d.token) == (12345, "from-env")
    assert "env" in d.source


def test_missing_discovery_file_uses_defaults(tmp_path):
    d = load_discovery(tmp_path / "nope.json")
    assert (d.host, d.port, d.token) == ("127.0.0.1", 9890, None)


def test_none_params_are_dropped(fake, client):
    fake.handlers["list_requirements"] = lambda p: ok({"requirements": []})
    client.call("list_requirements", {"part": None})
    assert fake.last("list_requirements")["params"] == {}


def test_connection_is_reused(fake, client):
    for _ in range(3):
        client.call("ping")
    assert fake.connections == 1


def test_error_response_becomes_bridge_call_error(fake, client):
    fake.handlers["set_parameters"] = lambda p: fail(
        "GEOMETRY_FAILED", "Fillet radius too large", "Use corner_radius < 30", {"x": 1}, action_id=9)
    with pytest.raises(BridgeCallError) as ei:
        client.call("set_parameters", {"part": "Plate", "values": {"corner_radius": 40}})
    e = ei.value
    assert (e.code, e.message, e.hint, e.details, e.action_id, e.method) == (
        "GEOMETRY_FAILED", "Fillet radius too large", "Use corner_radius < 30", {"x": 1}, 9, "set_parameters")


def test_reconnects_after_freecad_restart_with_new_token(fake, client):
    client.call("ping")
    old_port = fake.port
    fake.restart(new_token="tok-2")  # new process: new token, new port, rewritten discovery file
    assert fake.port != old_port

    resp = client.call("ping")  # old socket is dead -> re-read discovery -> reconnect -> retry once
    assert resp.result["document"] == "Design"
    assert fake.last("ping")["token"] == "tok-2"
    assert client.discovery.port == fake.port


def test_unauthorized_rereads_token_on_same_connection(fake, client):
    client.call("ping")
    fake.token = "rotated"
    fake.write_discovery()
    client.call("ping")
    assert fake.last("ping")["token"] == "rotated"


def test_unauthorized_with_unchanged_token_is_reported(fake, client):
    fake.token = "something-else"  # discovery file still says tok-1
    with pytest.raises(BridgeCallError) as ei:
        client.call("ping")
    assert ei.value.code == "UNAUTHORIZED"
    assert "token" in ei.value.hint


def test_unreachable_freecad_gives_install_hint(tmp_path):
    f = tmp_path / "aibridge.json"
    f.write_text(json.dumps({"host": "127.0.0.1", "port": free_port(), "token": "x"}))
    c = BridgeClient(discovery_file=f)
    with pytest.raises(BridgeUnavailable) as ei:
        c.call("ping")
    assert "FreeCAD is not reachable" in ei.value.message
    assert "scripts/install_addon.ps1" in ei.value.hint


def test_freecad_quit_without_restart_is_unavailable(fake, client):
    client.call("ping")
    fake.stop()
    with pytest.raises(BridgeUnavailable):
        client.call("ping")


def test_timeout_is_not_retried(fake, tmp_path):
    calls = []

    def slow(p):
        calls.append(1)
        time.sleep(1.0)
        return ok({})

    fake.handlers["get_design_state"] = slow
    c = BridgeClient(discovery_file=fake.discovery_file)
    with pytest.raises(BridgeUnavailable) as ei:
        c.call("get_design_state", timeout=0.3)
    assert "did not answer" in ei.value.message
    assert len(calls) == 1  # no duplicate execution of a possibly-mutating request
    c.close()


def test_long_timeout_for_file_and_render_methods(tmp_path):
    c = BridgeClient(discovery_file=tmp_path / "none.json")
    assert c._timeout_for("export", None) == LONG_TIMEOUT
    assert c._timeout_for("get_view", None) == LONG_TIMEOUT
    assert c._timeout_for("create_plate", None) == DEFAULT_TIMEOUT


def test_mutating_call_is_never_sent_twice_when_connection_drops(fake, client):
    """FreeCAD may already have applied it: report instead of resending (no duplicate parts)."""
    def crash(params):
        raise ConnectionAbortedError("simulated drop after the request arrived")

    fake.handlers["create_box"] = crash
    client.call("ping")
    with pytest.raises(BridgeUnavailable) as ei:
        client.call("create_box", {"length": 1, "width": 1, "height": 1})
    assert "get_design_state" in ei.value.hint
    assert sum(r["method"] == "create_box" for r in fake.requests) == 1


def test_mutating_call_after_freecad_restart_reconnects_before_sending(fake, client):
    fake.handlers["create_box"] = lambda p: ok({"name": "Box"}, action_id=3)
    client.call("ping")
    fake.restart(new_token="tok-2")
    resp = client.call("create_box", {"length": 1, "width": 1, "height": 1})
    assert resp.result["name"] == "Box"
    assert sum(r["method"] == "create_box" for r in fake.requests) == 1
