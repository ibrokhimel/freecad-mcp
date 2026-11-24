"""Dispatch helpers shared by the addon tests (kept out of conftest.py so the module name is unique
when several test folders run together)."""
from __future__ import annotations

from aibridge import dispatcher


def call(method: str, **params) -> dict:
    """Dispatch like the RPC server does and return the full response dict."""
    return dispatcher.dispatch(method, params, req_id=1)


def ok(method: str, **params):
    resp = call(method, **params)
    assert resp["ok"], f"{method} failed: {resp.get('error')}"
    return resp["result"]


def err(method: str, **params) -> dict:
    resp = call(method, **params)
    assert not resp["ok"], f"{method} unexpectedly succeeded: {resp.get('result')}"
    return resp["error"]
