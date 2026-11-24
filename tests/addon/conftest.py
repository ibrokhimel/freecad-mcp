"""Headless test setup: run with FreeCAD's own Python (see docs/testing notes in the task brief).

    .venv-fc\\Scripts\\python.exe -m pytest tests/addon -q
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ADDON = Path(__file__).resolve().parents[2] / "addon" / "AIBridge"
sys.path.insert(0, str(ADDON))

import FreeCAD as App  # noqa: E402

from aibridge import activity, dispatcher, state  # noqa: E402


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


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    """Every test starts with no documents, default user flags and an isolated output folder."""
    for name in list(App.listDocuments()):
        App.closeDocument(name)
    activity.log.paused = False
    activity.log.code_execution_enabled = False
    state._last.clear()
    dispatcher._logged_manual.clear()
    monkeypatch.setenv("AIBRIDGE_OUTPUT_DIR", str(tmp_path / "out"))
    yield
    for name in list(App.listDocuments()):
        App.closeDocument(name)


@pytest.fixture
def doc():
    ok("new_document", name="Test")
    return App.ActiveDocument


@pytest.fixture
def plate(doc):
    """The demo plate: 100 × 60 × 5 mm with 4 × Ø6.6 holes 8 mm from the edges."""
    return ok("create_plate", length=100, width=60, thickness=5, hole_count=4)
