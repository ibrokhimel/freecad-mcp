"""Method registry. Ops modules register handlers; the dispatcher looks them up.

Usage (in aibridge/ops.py):

    from .registry import method

    @method("create_plate", mutating=True, label="Create plate")
    def create_plate(params: dict) -> dict:
        ...

A handler receives the params dict and returns a JSON-serialisable result.
Mutating handlers may return ``(result, touched_object_names)`` so the dispatcher
knows which objects to validate; returning just ``result`` validates all AI parts.
Handlers raise ``protocol.BridgeError`` for expected failures.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class MethodSpec:
    name: str
    fn: Callable[[dict], Any]
    mutating: bool = False
    # Open an undo transaction around the call (False for save/export/undo/redo).
    transactional: bool = True
    label: str = ""
    needs_document: bool = True
    gui_only: bool = False


METHODS: dict[str, MethodSpec] = {}


def method(name: str, *, mutating: bool = False, transactional: bool | None = None, label: str = "",
           needs_document: bool = True, gui_only: bool = False):
    def deco(fn: Callable[[dict], Any]):
        METHODS[name] = MethodSpec(
            name=name,
            fn=fn,
            mutating=mutating,
            transactional=mutating if transactional is None else transactional,
            label=label or name.replace("_", " ").capitalize(),
            needs_document=needs_document,
            gui_only=gui_only,
        )
        return fn

    return deco


def get(name: str) -> MethodSpec | None:
    return METHODS.get(name)
