"""RPC method handlers (everything in docs/rpc-contract.md except ``get_view``, which lives in view.py).

Handlers only do the work; the dispatcher owns transactions, rollback, validation of the result and
logging. Parameter checking here is strict and verbose on purpose: an AI client fixes its call much
faster from "hole_count must be 0, 2 or 4, got 3" than from a stack trace.
"""
from __future__ import annotations

import contextlib
import io
import json
import math
import os
import traceback
from pathlib import Path

import FreeCAD as App

from . import activity, parts, requirements, state
from .dispatcher import Outcome
from .protocol import (CODE_EXECUTION_DISABLED, GEOMETRY_FAILED, INVALID_PARAMS, IO_ERROR, NO_DOCUMENT, NOT_FOUND,
                       BridgeError)
from .registry import method

_REQUIRED = object()
EXPORT_FORMATS = {"step": ".step", "iges": ".iges", "brep": ".brep", "stl": ".stl", "obj": ".obj"}


# ---------------------------------------------------------------------------------------------
# Parameter helpers
# ---------------------------------------------------------------------------------------------

def _invalid(message: str, hint: str = "", **details) -> BridgeError:
    return BridgeError(INVALID_PARAMS, message, hint=hint, details=details)


def _only(params: dict, allowed, method_name: str) -> None:
    unknown = sorted(set(params) - set(allowed))
    if unknown:
        raise _invalid(f"{method_name} does not accept {', '.join(unknown)}",
                       hint="Accepted parameters: " + ", ".join(sorted(allowed)))


def _number(params: dict, name: str, default=_REQUIRED, *, minimum: float | None = None) -> float:
    if name not in params or params[name] is None:
        if default is _REQUIRED:
            raise _invalid(f"missing required parameter '{name}'")
        return default
    v = params[name]
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise _invalid(f"{name} must be a number, got {v!r}")
    if minimum is not None and v < minimum:
        raise _invalid(f"{name} must be >= {minimum:g}, got {v:g}")
    return float(v)


def _int(params: dict, name: str, default=_REQUIRED, *, minimum: int | None = None) -> int:
    v = _number(params, name, default, minimum=minimum)
    if v != int(v):
        raise _invalid(f"{name} must be a whole number, got {v:g}")
    return int(v)


def _string(params: dict, name: str, default=_REQUIRED) -> str:
    if name not in params or params[name] is None:
        if default is _REQUIRED:
            raise _invalid(f"missing required parameter '{name}'")
        return default
    v = params[name]
    if not isinstance(v, str) or not v.strip():
        raise _invalid(f"{name} must be a non-empty string, got {v!r}")
    return v.strip()


def _vec3(params: dict, name: str, default=_REQUIRED) -> tuple[float, float, float]:
    if name not in params or params[name] is None:
        if default is _REQUIRED:
            raise _invalid(f"missing required parameter '{name}'")
        return default
    v = params[name]
    if (not isinstance(v, (list, tuple)) or len(v) != 3 or
            any(isinstance(c, bool) or not isinstance(c, (int, float)) or not math.isfinite(c) for c in v)):
        raise _invalid(f"{name} must be a list of 3 numbers [x, y, z], got {v!r}")
    return float(v[0]), float(v[1]), float(v[2])


def _doc():
    return App.ActiveDocument


def _resolve(params: dict, key: str = "part"):
    """Find an object by Name first, then by Label (Name wins, as in the contract)."""
    ref = _string(params, key)
    doc = _doc()
    obj = doc.getObject(ref)
    if obj is None:
        matches = doc.getObjectsByLabel(ref)
        obj = matches[0] if matches else None
    if obj is None:
        names = ", ".join(f"{o.Name} ('{o.Label}')" if o.Label != o.Name else o.Name for o in doc.Objects)
        raise BridgeError(NOT_FOUND, f"no object named '{ref}' in document {doc.Label}",
                          hint="Objects: " + (names or "the document is empty"))
    return obj


def _ai_part(params: dict):
    obj = _resolve(params)
    if not parts.is_ai_part(obj):
        raise _invalid(f"{obj.Label} is a {obj.TypeId}, not an AI part, so it has no AI parameters",
                       hint="Parametric edits work on parts created with create_plate/create_cylinder/create_box.")
    return obj


def output_dir() -> Path:
    """Default folder for saves and exports (override with AIBRIDGE_OUTPUT_DIR)."""
    return Path(os.environ.get("AIBRIDGE_OUTPUT_DIR") or Path.home() / "Documents" / "FreeCAD-AI")


def _safe_filename(label: str) -> str:
    cleaned = "".join(c if c.isalnum() or c in "-_ ." else "_" for c in label).strip() or "Design"
    return cleaned


# ---------------------------------------------------------------------------------------------
# Read-only
# ---------------------------------------------------------------------------------------------

@method("ping", needs_document=False, label="Ping")
def ping(params: dict) -> dict:
    doc = _doc()
    return {"freecad_version": ".".join(App.Version()[:3]), "gui": bool(App.GuiUp),
            "document": doc.Name if doc else None, "paused": activity.log.paused,
            "code_execution_enabled": activity.log.code_execution_enabled}


@method("get_design_state", needs_document=False, label="Read design state")
def get_design_state(params: dict) -> dict:
    """Everything the AI needs at the start of a turn. With no document open it still answers
    (document=None) so 'which project is open?' has a clean answer."""
    doc = _doc()
    if doc is None:
        return {"document": None, "parts": [], "other_objects": [], "selection": state.selection_items(),
                "requirements": [], "manual_changes": [], "units": "mm"}
    ai = [o for o in doc.Objects if parts.is_ai_part(o)]
    other = [o for o in doc.Objects if not parts.is_ai_part(o)]
    return {"document": state.document_info(doc),
            "parts": [state.part_info(o) for o in ai],
            "other_objects": [state.other_object_info(o) for o in other],
            "selection": state.selection_items(),
            "requirements": requirements.list_status(doc),
            "manual_changes": state.manual_changes(doc),
            "units": "mm"}


@method("get_object_info", label="Read object info")
def get_object_info(params: dict) -> dict:
    _only(params, {"part"}, "get_object_info")
    return state.part_info(_resolve(params))


@method("get_selection", needs_document=False, label="Read selection")
def get_selection(params: dict) -> dict:
    return {"items": state.selection_items(), "gui": bool(App.GuiUp)}


@method("list_requirements", label="List requirements")
def list_requirements(params: dict) -> dict:
    if App.ActiveDocument is None:  # the panel calls this directly, bypassing the dispatcher precheck
        raise BridgeError(NO_DOCUMENT, "no document is open in FreeCAD")
    part = _resolve(params).Name if params.get("part") else None
    return {"requirements": requirements.list_status(_doc(), part)}


@method("check_requirements", label="Check requirements")
def check_requirements(params: dict) -> dict:
    part = _resolve(params).Name if params.get("part") else None
    reqs = requirements.list_status(_doc(), part)
    return {"all_ok": all(r["ok"] for r in reqs), "requirements": reqs}


@method("get_activity_log", needs_document=False, label="Read activity log")
def get_activity_log(params: dict) -> dict:
    limit = _int(params, "limit", 20, minimum=1)
    return {"entries": activity.log.recent(limit)}


# ---------------------------------------------------------------------------------------------
# Mutating
# ---------------------------------------------------------------------------------------------

@method("new_document", mutating=True, transactional=False, needs_document=False, label="New document")
def new_document(params: dict) -> Outcome:
    _only(params, {"name"}, "new_document")
    name = _string(params, "name", "Design")
    doc = App.newDocument(_safe_filename(name).replace(" ", "_").replace(".", "_"))
    doc.Label = name
    doc.UndoMode = 1
    App.setActiveDocument(doc.Name)
    return Outcome({"document": state.document_info(doc)}, [], f"New document '{name}'")


def _create(kind: str, params: dict) -> Outcome:
    spec = parts.spec(kind)
    _only(params, set(spec) | {"name", "position"}, f"create_{kind}")
    values = {}
    for p in parts.PARAMS[kind]:
        default = _REQUIRED if p.required else p.default
        values[p.name] = _int(params, p.name, default) if p.integer else _number(params, p.name, default)
    name = _string(params, "name", kind.capitalize())
    position = _vec3(params, "position", (0.0, 0.0, 0.0))
    problems = parts.validate(kind, values)
    if problems:
        raise _invalid("; ".join(problems), hint="Nothing was created. Fix the values and try again.",
                       problems=problems)
    doc = _doc()
    try:
        obj = parts.create_part(doc, kind, name, values, position)
    except ValueError as exc:
        raise BridgeError(GEOMETRY_FAILED, str(exc))
    doc.recompute()
    return Outcome(state.part_info(obj), [obj.Name], f"Created {parts.summary(obj)} as {obj.Label}")


@method("create_plate", mutating=True, label="Create plate")
def create_plate(params: dict) -> Outcome:
    return _create("plate", params)


@method("create_cylinder", mutating=True, label="Create cylinder")
def create_cylinder(params: dict) -> Outcome:
    return _create("cylinder", params)


@method("create_box", mutating=True, label="Create box")
def create_box(params: dict) -> Outcome:
    return _create("box", params)


@method("set_parameters", mutating=True, label="Change parameters")
def set_parameters(params: dict) -> Outcome:
    """Merge the new values into the current ones and validate the complete set first, so a change
    that only makes sense together (e.g. bigger holes + bigger inset) can be sent in one call."""
    _only(params, {"part", "values"}, "set_parameters")
    obj = _ai_part(params)
    values = params.get("values")
    if not isinstance(values, dict) or not values:
        raise _invalid("values must be a non-empty object like {\"thickness\": 8}")
    spec = parts.spec(obj.AIKind)
    unknown = sorted(set(values) - set(spec))
    if unknown:
        raise _invalid(f"{obj.AIKind} has no parameter(s) {', '.join(unknown)}",
                       hint="Parameters: " + ", ".join(spec))
    new = {k: (_int(values, k) if spec[k].integer else _number(values, k)) for k in values}
    current = parts.read_params(obj)
    merged = {**current, **new}
    problems = parts.validate(obj.AIKind, merged)
    if problems:
        raise _invalid("; ".join(problems), hint="Nothing was changed.", problems=problems)
    changed = {k: [current[k], v] for k, v in new.items() if abs(current[k] - v) > 1e-9}
    parts.apply_params(obj, {k: v for k, (_, v) in changed.items()})
    _doc().recompute()
    text = ", ".join(f"{k} {parts._fmt(a)} → {parts._fmt(b)}" for k, (a, b) in changed.items()) or "no change"
    return Outcome({"part": state.part_info(obj), "changed": changed}, [obj.Name], f"{obj.Label}: {text}")


@method("set_placement", mutating=True, label="Move part")
def set_placement(params: dict) -> Outcome:
    _only(params, {"part", "position", "rotation"}, "set_placement")
    obj = _resolve(params)
    if not hasattr(obj, "Placement"):
        raise _invalid(f"{obj.Label} has no placement")
    if params.get("position") is None and params.get("rotation") is None:
        raise _invalid("give position [x, y, z] and/or rotation {axis: [x, y, z], angle_deg}")
    pl = App.Placement(obj.Placement)
    if params.get("position") is not None:
        pl.Base = App.Vector(*_vec3(params, "position"))
    rot = params.get("rotation")
    if rot is not None:
        if not isinstance(rot, dict):
            raise _invalid("rotation must be an object {axis: [x, y, z], angle_deg: number}")
        axis = _vec3(rot, "axis", (0.0, 0.0, 1.0))
        if all(abs(c) < 1e-12 for c in axis):
            raise _invalid("rotation axis must not be [0, 0, 0]")
        pl.Rotation = App.Rotation(App.Vector(*axis), _number(rot, "angle_deg"))
    obj.Placement = pl
    _doc().recompute()
    pos = ", ".join(f"{c:g}" for c in pl.Base)
    return Outcome(state.part_info(obj), [obj.Name], f"Moved {obj.Label} to ({pos})")


@method("delete_object", mutating=True, label="Delete object")
def delete_object(params: dict) -> Outcome:
    _only(params, {"part"}, "delete_object")
    obj = _resolve(params)
    name, label = obj.Name, obj.Label
    doc = _doc()
    # Objects built on this one (e.g. a hand-made Cut/Fusion) must still be valid afterwards; if not,
    # the dispatcher rolls the delete back instead of committing a broken document.
    dependents = [o.Name for o in obj.InList]
    dropped = requirements.remove_for_part(doc, name)
    doc.removeObject(name)
    return Outcome({"deleted": name, "removed_requirements": [r["id"] for r in dropped]}, dependents,
                   f"Deleted {label}")


@method("add_requirement", mutating=True, label="Add requirement")
def add_requirement(params: dict) -> Outcome:
    _only(params, {"part", "expr", "description"}, "add_requirement")
    obj = _resolve(params)
    expr = _string(params, "expr")
    description = params.get("description") or ""
    if not isinstance(description, str):
        raise _invalid("description must be a string")
    st = requirements.add(_doc(), obj, expr, description)
    return Outcome(st, [], f"Requirement {st['id']} on {obj.Label}: {st['expr']}")


@method("remove_requirement", mutating=True, label="Remove requirement")
def remove_requirement(params: dict) -> Outcome:
    _only(params, {"id"}, "remove_requirement")
    removed = requirements.remove(_doc(), _string(params, "id"))
    return Outcome({"removed": removed["id"]}, [], f"Removed requirement {removed['id']}: {removed['expr']}")


def _history(params: dict, forward: bool) -> Outcome:
    _only(params, {"steps"}, "redo" if forward else "undo")
    steps = _int(params, "steps", 1, minimum=1)
    doc = _doc()
    names = list(doc.RedoNames if forward else doc.UndoNames)
    done = 0
    for _ in range(steps):
        if (doc.RedoCount if forward else doc.UndoCount) == 0:
            break
        doc.redo() if forward else doc.undo()
        done += 1
    doc.recompute()
    key = "redone" if forward else "undone"
    result = {key: done, "steps": names[:done], "available_undo": doc.UndoCount, "available_redo": doc.RedoCount}
    verb = "Redid" if forward else "Undid"
    text = f"{verb} {', '.join(names[:done])}" if done else f"Nothing to {'redo' if forward else 'undo'}"
    if not done:
        result["message"] = text
    return Outcome(result, [], text)


@method("undo", mutating=True, transactional=False, label="Undo")
def undo(params: dict) -> Outcome:
    return _history(params, forward=False)


@method("redo", mutating=True, transactional=False, label="Redo")
def redo(params: dict) -> Outcome:
    return _history(params, forward=True)


@method("save_document", mutating=True, transactional=False, label="Save document")
def save_document(params: dict) -> Outcome:
    _only(params, {"path"}, "save_document")
    doc = _doc()
    raw = params.get("path")
    if raw is not None:
        path = Path(_string(params, "path")).expanduser()
    elif doc.FileName:
        path = Path(doc.FileName)
    else:
        path = output_dir() / f"{_safe_filename(doc.Label)}.FCStd"
    if path.suffix.lower() != ".fcstd":
        # Append, never replace: with_suffix would turn "rev 2.5" into "rev 2.FCStd" and could overwrite it.
        path = path.with_name(path.name + ".FCStd")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if doc.FileName and Path(doc.FileName) == path:
            doc.save()
        else:
            doc.saveAs(str(path))
    except Exception as exc:  # noqa: BLE001 - FreeCAD raises plain exceptions for IO problems
        raise BridgeError(IO_ERROR, f"could not save to {path}: {exc}",
                          hint="Check that the folder is writable and the file is not open elsewhere.")
    return Outcome({"path": str(path)}, [], f"Saved {path.name}")


def _export_objects(doc, names) -> list:
    if names is None:
        objs = [o for o in doc.Objects if parts.is_ai_part(o)]
        if not objs:  # design built by hand: export every top-level solid
            objs = [o for o in doc.Objects if hasattr(o, "Shape") and not o.Shape.isNull() and o.Shape.Solids
                    and not o.InList]
    else:
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise _invalid("parts must be a list of object names")
        objs = [_resolve({"part": n}) for n in names]
    objs = [o for o in objs if hasattr(o, "Shape") and not o.Shape.isNull()]
    if not objs:
        raise _invalid("nothing to export: the document has no solid objects",
                       hint="Create a part first, or pass parts=[...] with object names.")
    return objs


@method("export", mutating=True, transactional=False, label="Export")
def export(params: dict) -> Outcome:
    _only(params, {"format", "path", "parts"}, "export")
    fmt = _string(params, "format").lower().lstrip(".")
    fmt = {"stp": "step", "igs": "iges", "brp": "brep"}.get(fmt, fmt)
    if fmt not in EXPORT_FORMATS:
        raise _invalid(f"unsupported export format '{fmt}'", hint="Use one of: " + ", ".join(EXPORT_FORMATS))
    doc = _doc()
    objs = _export_objects(doc, params.get("parts"))
    ext = EXPORT_FORMATS[fmt]
    if params.get("path") is not None:
        path = Path(_string(params, "path")).expanduser()
        if path.is_dir() or not path.suffix:
            path = path / f"{_safe_filename(doc.Label)}{ext}"
        elif path.suffix.lower() not in {ext, ".stp", ".igs", ".brp"}:
            path = path.with_name(path.name + ext)  # "rev 2.5" -> "rev 2.5.step", never replace a suffix
    else:
        # Next to the saved .FCStd if there is one (users expect exports beside the project), else the
        # default output folder.
        base = Path(doc.FileName).parent if doc.FileName else output_dir()
        path = base / f"{_safe_filename(doc.Label)}{ext}"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(fmt, objs, path)
        size = path.stat().st_size
    except Exception as exc:  # noqa: BLE001
        raise BridgeError(IO_ERROR, f"could not export {fmt.upper()} to {path}: {exc}",
                          hint="Check that the folder is writable and the file is not open elsewhere.")
    if size == 0:
        raise BridgeError(IO_ERROR, f"export wrote an empty file: {path}")
    labels = [o.Label for o in objs]
    return Outcome({"path": str(path), "format": fmt, "bytes": size, "parts": [o.Name for o in objs]}, [],
                   f"Exported {', '.join(labels)} to {path.name} ({size // 1024 or 1} KB)")


def _write(fmt: str, objs: list, path: Path) -> None:
    """B-rep formats keep exact geometry (for CAD); STL/OBJ are tessellated meshes (for printing/viewers)."""
    import Part

    shape = objs[0].Shape.copy() if len(objs) == 1 else Part.makeCompound([o.Shape.copy() for o in objs])
    if fmt == "step":
        shape.exportStep(str(path))
    elif fmt == "iges":
        shape.exportIges(str(path))
    elif fmt == "brep":
        shape.exportBrep(str(path))
    else:
        import MeshPart

        mesh = MeshPart.meshFromShape(Shape=shape, LinearDeflection=0.05, AngularDeflection=0.3, Relative=False)
        mesh.write(str(path))


@method("execute_code", mutating=True, label="Execute Python code")
def execute_code(params: dict) -> Outcome:
    """Escape hatch for requests the parametric tools cannot express. Off unless the user enables it
    in the panel; still runs inside an undo transaction and is checked like every other change."""
    if not activity.log.code_execution_enabled:
        raise BridgeError(CODE_EXECUTION_DISABLED, "running Python code is disabled in FreeCAD",
                          hint="Use the parametric tools, or ask the user to enable code execution in the "
                               "AI Activity panel.")
    _only(params, {"code"}, "execute_code")
    code = _string(params, "code")
    import Part

    namespace = {"App": App, "FreeCAD": App, "Part": Part, "doc": _doc(), "__name__": "__aibridge__"}
    if App.GuiUp:
        import FreeCADGui

        namespace.update(Gui=FreeCADGui, FreeCADGui=FreeCADGui)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            exec(compile(code, "<execute_code>", "exec"), namespace)  # noqa: S102 - user opted in
    except Exception as exc:  # noqa: BLE001
        raise _invalid(f"the code raised {type(exc).__name__}: {exc}", hint="The change was rolled back.",
                       stdout=out.getvalue()[-4000:], traceback=traceback.format_exc().splitlines()[-6:])
    if _doc() is not None:
        _doc().recompute()
    result = namespace.get("result")
    try:
        json.dumps(result)
    except (TypeError, ValueError):
        result = repr(result)
    first = code.strip().splitlines()[0][:60]
    return Outcome({"stdout": out.getvalue()[-20000:], "result": result}, None, f"Ran code: {first}")
