"""Runs one RPC call: lookup, user-control checks, undo transaction, validation, rollback, logging.

This is the reliability layer of the bridge. Every mutating call is one FreeCAD undo transaction; if
the result is broken geometry or violates a stored requirement, the transaction is aborted so the
document is exactly as before, and the AI gets a structured error it can explain to the user.
Must be called on the FreeCAD main thread (the server queues requests there).
"""
from __future__ import annotations

import json
import os
import traceback
from dataclasses import dataclass
from typing import Any

import FreeCAD as App

from . import activity, parts, registry, requirements, state
from .protocol import (AI_PAUSED, CODE_EXECUTION_DISABLED, GEOMETRY_FAILED, GUI_REQUIRED, INTERNAL, NO_DOCUMENT,
                       REQUIREMENT_VIOLATED, UNKNOWN_METHOD, BridgeError, error_response, ok_response)

# Read-only calls that would only add noise to the activity panel.
_QUIET = {"ping", "get_activity_log", "_grab_window"}
# Errors that mean "the user's settings said no", shown differently in the panel.
_REJECTED = {AI_PAUSED, CODE_EXECUTION_DISABLED}

# doc.Name -> fingerprint of the manual changes already written to the activity log
_logged_manual: dict[str, str] = {}


@dataclass
class Outcome:
    """What a handler may return instead of a bare result.

    touched: object names whose geometry/requirements must be checked (None = all AI parts,
             [] = nothing to check, e.g. delete). summary: one line for the activity log.
    """
    result: Any
    touched: list[str] | None = None
    summary: str = ""


def dispatch(method: str, params: dict | None, req_id: Any = None) -> dict:
    """Execute ``method`` and return the full response dict (see docs/rpc-contract.md)."""
    params = params or {}
    _load_handlers()
    spec = registry.get(method)
    if spec is None:
        known = ", ".join(sorted(registry.METHODS))
        return error_response(req_id, BridgeError(UNKNOWN_METHOD, f"unknown method '{method}'",
                                                  hint=f"Known methods: {known}"))
    if spec.name not in _QUIET:  # polling calls must stay cheap: no full-document snapshot
        _log_manual_changes()
    if not spec.mutating:
        return _run_read_only(spec, params, req_id)
    return _run_mutating(spec, params, req_id)


# ---------------------------------------------------------------------------------------------

def _load_handlers() -> None:
    """Import the modules whose @registry.method decorators fill the registry. Lazy, because ops
    imports Outcome from this module. view.py (screenshots) is optional and GUI-side."""
    from . import ops  # noqa: F401

    try:
        from . import view  # noqa: F401
    except Exception:  # noqa: BLE001 - missing or GUI-only; get_view then reports UNKNOWN_METHOD
        pass
    if os.environ.get("AIBRIDGE_TEST_HOOKS") == "1":
        from . import testhooks  # noqa: F401 - end-to-end tests only, see testhooks.py


def _run_read_only(spec: registry.MethodSpec, params: dict, req_id: Any) -> dict:
    entry = None if spec.name in _QUIET else activity.log.start(spec.name, spec.label, params)
    try:
        _precheck(spec)
        result = _unwrap(spec.fn(params)).result
    except BridgeError as err:
        _finish(entry, err)
        return error_response(req_id, err)
    except Exception as exc:  # noqa: BLE001 - every failure must become a structured response
        err = _internal(exc)
        _finish(entry, err)
        return error_response(req_id, err)
    if entry is not None:
        activity.log.finish(entry, "ok", spec.label)
    return ok_response(req_id, result)


def _run_mutating(spec: registry.MethodSpec, params: dict, req_id: Any) -> dict:
    entry = activity.log.start(spec.name, spec.label, params)
    doc = None
    saved_reqs = None
    in_transaction = False
    try:
        if activity.log.paused:
            raise BridgeError(AI_PAUSED, "AI actions are paused in FreeCAD",
                              hint="Ask the user to press 'Resume AI' in the AI Activity panel.")
        _precheck(spec)
        doc = App.ActiveDocument
        if doc is not None:
            doc.UndoMode = 1  # headless documents start with undo disabled
            if spec.transactional:
                saved_reqs = requirements.raw(doc)
                doc.openTransaction(f"AI: {spec.label}")
                in_transaction = True
        out = _unwrap(spec.fn(params))
        if in_transaction:
            doc.recompute()
            _check_geometry(doc, out.touched)
            _check_requirements(doc, out.touched)
            doc.commitTransaction()
            in_transaction = False
    except BridgeError as err:
        err = _rollback(doc, in_transaction, saved_reqs, err)
        _finish(entry, err)
        return error_response(req_id, err, action_id=entry.id)
    except Exception as exc:  # noqa: BLE001
        err = _rollback(doc, in_transaction, saved_reqs, _internal(exc))
        _finish(entry, err)
        return error_response(req_id, err, action_id=entry.id)
    _remember(App.ActiveDocument)
    if doc is not None and doc is not App.ActiveDocument:
        _remember(doc)
    activity.log.finish(entry, "ok", out.summary or spec.label)
    return ok_response(req_id, out.result, action_id=entry.id)


def _precheck(spec: registry.MethodSpec) -> None:
    if spec.needs_document and App.ActiveDocument is None:
        raise BridgeError(NO_DOCUMENT, "no document is open in FreeCAD",
                          hint="Call new_document first (or open a file in FreeCAD).")
    if spec.gui_only and not App.GuiUp:
        raise BridgeError(GUI_REQUIRED, f"{spec.name} needs the FreeCAD GUI, but FreeCAD runs headless")


def _unwrap(value: Any) -> Outcome:
    """Accept Outcome, (result, touched) as documented in registry.py, or a bare result."""
    if isinstance(value, Outcome):
        return value
    if isinstance(value, tuple) and len(value) == 2:
        return Outcome(value[0], list(value[1]) if value[1] is not None else None)
    return Outcome(value)


def _check_geometry(doc, touched: list[str] | None) -> None:
    """Every touched object must be valid with a non-null, valid shape; solids need volume > 0."""
    names = touched if touched is not None else [o.Name for o in doc.Objects if parts.is_ai_part(o)]
    for name in names:
        obj = doc.getObject(name)
        if obj is None:
            continue
        reason = ""
        if parts.is_ai_part(obj) and obj.Proxy.last_error:
            reason = obj.Proxy.last_error
        elif not obj.isValid():
            reason = _status_string(obj) or "recompute failed"
        elif hasattr(obj, "Shape"):
            shape = obj.Shape
            if shape.isNull():
                reason = "the resulting shape is empty"
            elif not shape.isValid():
                reason = "the resulting shape is not a valid solid"
            elif (shape.Solids or parts.is_ai_part(obj)) and shape.Volume <= 1e-9:
                reason = "the resulting solid has zero volume"
        if reason:
            raise BridgeError(GEOMETRY_FAILED, f"{obj.Label}: {reason}",
                              hint="The change was rolled back; the model is unchanged.",
                              details={"object": obj.Name})


def _status_string(obj) -> str:
    try:
        return obj.getStatusString()
    except Exception:  # noqa: BLE001 - older builds lack it
        return ""


def _check_requirements(doc, touched: list[str] | None) -> None:
    failed = requirements.violations(doc, touched)
    if failed:
        lines = "; ".join(f"{s['id']} '{s['expr']}': {s['value_summary']}" for s in failed)
        raise BridgeError(REQUIREMENT_VIOLATED, f"change would break {len(failed)} requirement(s): {lines}",
                          hint="The change was rolled back. Adjust the request, or remove the requirement "
                               "if the user agrees.",
                          details={"violations": failed})


def _rollback(doc, in_transaction: bool, saved_reqs: str | None, err: BridgeError) -> BridgeError:
    """Abort the transaction. Returns the error to report: the original one, or — if the rollback itself
    failed — an error that says so, so the AI never tells the user "unchanged" when that is not known."""
    if doc is None or not in_transaction:
        return err
    try:
        doc.abortTransaction()
        if saved_reqs is not None:
            requirements.restore_raw(doc, saved_reqs)  # belt and braces; abortTransaction already reverts the property
        doc.recompute()
        return err
    except Exception as exc:  # noqa: BLE001 - keep the original error, but be honest about the state
        return BridgeError(err.code, f"{err.message} — and undoing the partial change FAILED ({exc})",
                           hint="The model may be partly changed. Call get_design_state and tell the user; "
                                "they can use Edit > Undo in FreeCAD.",
                           details={**err.details, "rollback_failed": True})


def _remember(doc) -> None:
    if doc is None:
        return
    state.remember(doc)
    _logged_manual.pop(doc.Name, None)


def _log_manual_changes() -> None:
    """Write manual edits made since the last AI action to the activity log (once per change set),
    so the panel shows the full story: AI step, user edit, AI step."""
    doc = App.ActiveDocument
    if doc is None:
        return
    try:
        changes = state.manual_changes(doc)
    except Exception:  # noqa: BLE001 - diagnostics only, never block the call
        return
    if not changes:
        return
    fingerprint = json.dumps(changes, sort_keys=True, default=str)
    if _logged_manual.get(doc.Name) == fingerprint:
        return
    _logged_manual[doc.Name] = fingerprint
    entry = activity.log.start("manual_edit", "Manual edit in FreeCAD", {}, source="manual")
    details = "; ".join(c["detail"] for c in changes[:5]) + (" …" if len(changes) > 5 else "")
    activity.log.finish(entry, "ok", details)


def _finish(entry, err: BridgeError) -> None:
    if entry is not None:
        activity.log.finish(entry, "rejected" if err.code in _REJECTED else "error", err.message, err.to_dict())


def _internal(exc: Exception) -> BridgeError:
    tail = traceback.format_exc().strip().splitlines()[-8:]
    return BridgeError(INTERNAL, f"unexpected error: {type(exc).__name__}: {exc}",
                       hint="This is a bug in the AI Bridge; the change was rolled back.",
                       details={"traceback": tail})
