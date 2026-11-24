"""Human-readable text for tool results and errors.

WHY: the model (and the user reading the chat) should get a one-glance summary of what happened in
FreeCAD, not only a JSON blob. The structured JSON is still returned next to this text, so nothing is
lost; these helpers only decide what to say first. They are defensive about missing keys because
the addon is developed in parallel and may omit optional fields.
"""
from __future__ import annotations

from typing import Any

from .bridge_client import BridgeCallError

ROLLBACK_CODES = frozenset({"GEOMETRY_FAILED", "REQUIREMENT_VIOLATED"})

# Fallback hints when the addon sends none: say what to do next, not only what went wrong.
DEFAULT_HINTS = {
    "NO_DOCUMENT": "No document is open in FreeCAD. Call new_document (or ask the user to open a file) first.",
    "NOT_FOUND": "Call get_design_state to see the current part names and requirement ids.",
    "AI_PAUSED": "The user pressed 'Pause AI' in FreeCAD's AI Activity panel. Tell them; do not retry "
    "until they press Resume.",
    "CODE_EXECUTION_DISABLED": "execute_code is off. Use the parametric tools instead, or ask the user to "
    "enable code execution in the AI Activity panel.",
    "GUI_REQUIRED": "FreeCAD is running without a GUI, so this needs the desktop app. Use get_design_state "
    "for numbers instead.",
    "IO_ERROR": "Check that the folder exists and is writable and the file is not open in another program.",
    "UNKNOWN_METHOD": "The FreeCAD addon is older than this MCP server. Update the addon "
    "(scripts/install_addon.ps1) and restart FreeCAD.",
    "INTERNAL": "This is a bug in the FreeCAD addon. The model was left unchanged if the operation "
    "was a modification. Try a different approach or report it.",
}


def num(x: Any) -> str:
    """100.0 -> '100', 6.6000001 -> '6.6'. Non-numbers pass through."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return str(x)
    return f"{round(float(x), 3):g}"


def dims(bbox: dict | None) -> str:
    if not bbox:
        return "?"
    return f"{num(bbox.get('x'))} × {num(bbox.get('y'))} × {num(bbox.get('z'))} mm"


def part_line(info: dict) -> str:
    """'Plate [plate]: 100 × 60 × 5 mm; 4 × Ø6.6 through, 8 mm from edges'."""
    label = info.get("label") or info.get("name") or "?"
    if info.get("name") and info.get("label") and info["name"] != info["label"]:
        label = f"{info['label']} ({info['name']})"
    kind = info.get("kind") or info.get("type") or "object"
    feats = [f.get("description", "") for f in info.get("features") or [] if f.get("description")]
    body = "; ".join(feats) if feats else f"bounding box {dims(info.get('bbox'))}"
    text = f"{label} [{kind}]: {body}"
    if info.get("valid") is False:
        text += " (INVALID shape)"
    return text


def requirement_line(r: dict) -> str:
    mark = "✓" if r.get("ok") else "✗"
    desc = f" — {r['description']}" if r.get("description") else ""
    value = f" [{r['value_summary']}]" if r.get("value_summary") else ""
    return f"{mark} {r.get('id', '?')} on {r.get('part', '?')}: {r.get('expr', '')}{desc}{value}"


def _failing(reqs: list[dict] | None) -> list[dict]:
    return [r for r in reqs or [] if not r.get("ok")]


def change_line(c: dict) -> str:
    obj = c.get("object", "?")
    if c.get("detail"):
        return f"{obj}: {c['detail']}"
    if "old" in c or "new" in c:
        return f"{obj}: {c.get('kind', 'changed')} {num(c.get('old'))} → {num(c.get('new'))}"
    return f"{obj}: {c.get('kind', 'changed')}"


# --------------------------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------------------------
def error_text(err: BridgeCallError) -> str:
    """'✗ <message>\\n  • violations…\\nHint: <hint>\\nChange was rolled back; the model is unchanged.'"""
    lines = [f"✗ {err.message}"]
    for v in err.details.get("violations") or []:
        lines.append(f"  • {requirement_line(v) if isinstance(v, dict) else v}")
    problems = err.details.get("problems")
    if isinstance(problems, list):
        lines.extend(f"  • {p}" for p in problems)
    hint = err.hint or DEFAULT_HINTS.get(err.code, "")
    if hint:
        lines.append(f"Hint: {hint}")
    if err.details.get("rollback_failed"):
        lines.append("⚠ The rollback FAILED: the model may be partly changed. Check get_design_state.")
    elif err.code in ROLLBACK_CODES:
        lines.append("Change was rolled back; the model is unchanged.")
    lines.append(f"(error code {err.code}" + (f", logged as action #{err.action_id})" if err.action_id else ")"))
    return "\n".join(lines)


# --------------------------------------------------------------------------------------------
# Success summaries, one per contract method
# --------------------------------------------------------------------------------------------
def _ping(r: dict) -> str:
    doc = r.get("document") or "no document open"
    gui = "GUI" if r.get("gui") else "headless"
    extra = ", AI PAUSED by user" if r.get("paused") else ""
    return f"FreeCAD {r.get('freecad_version', '?')} ({gui}) is connected; active document: {doc}{extra}."


def _design_state(r: dict) -> str:
    doc = r.get("document") or {}
    if not doc:
        lines = ["No document is open in FreeCAD."]
    else:
        where = doc.get("file") or "not saved yet"
        mod = ", unsaved changes" if doc.get("modified") else ""
        lines = [f"Document '{doc.get('label') or doc.get('name')}' ({where}{mod}). Units: {r.get('units', 'mm')}."]
    parts = r.get("parts") or []
    lines.append(f"AI parts ({len(parts)}):" if parts else "AI parts: none.")
    lines.extend(f"  - {part_line(p)}" for p in parts)
    others = r.get("other_objects") or []
    if others:
        names = ", ".join(f"{o.get('label') or o.get('name')} ({o.get('type', '?')})" for o in others[:10])
        more = f" and {len(others) - 10} more" if len(others) > 10 else ""
        lines.append(f"Other objects ({len(others)}): {names}{more}.")
    sel = r.get("selection") or []
    if sel:
        lines.append("Selected: " + ", ".join(_selection_item(s) for s in sel) + ".")
    reqs = r.get("requirements") or []
    if reqs:
        bad = _failing(reqs)
        lines.append(f"Requirements: {len(reqs)} stored, {len(bad)} violated.")
        lines.extend(f"  {requirement_line(x)}" for x in bad)
    changes = r.get("manual_changes") or []
    if changes:
        lines.append(f"⚠ {len(changes)} manual change(s) made by the user in FreeCAD since the last AI action "
                     "(mention these to the user and build on them, do not revert them):")
        lines.extend(f"  - {change_line(c)}" for c in changes)
    return "\n".join(lines)


def _selection_item(s: dict) -> str:
    label = s.get("label") or s.get("name") or "?"
    subs = s.get("subelements") or []
    sub = f" ({', '.join(subs)})" if subs else ""
    return f"{label}{sub} {dims(s.get('bbox'))}"


def _object_info(r: dict) -> str:
    lines = [part_line(r), f"Bounding box: {dims(r.get('bbox'))}."]
    if r.get("volume") is not None:
        lines.append(f"Volume {num(r['volume'])} mm³, surface area {num(r.get('area'))} mm².")
    pl = r.get("placement") or {}
    if pl:
        pos = pl.get("position") or [0, 0, 0]
        rot = pl.get("rotation") or {}
        text = f"Position ({', '.join(num(v) for v in pos)}) mm"
        if rot.get("angle_deg"):
            text += f", rotated {num(rot['angle_deg'])}° about ({', '.join(num(v) for v in rot.get('axis', []))})"
        lines.append(text + ".")
    params = r.get("parameters") or {}
    if params:
        lines.append("Parameters: " + ", ".join(f"{k}={num(v)}" for k, v in params.items()) + ".")
    bad = _failing(r.get("requirements"))
    lines.extend(f"  {requirement_line(x)}" for x in bad)
    return "\n".join(lines)


def _selection(r: dict) -> str:
    if r.get("gui") is False:
        return "FreeCAD is running headless, so there is no selection."
    items = r.get("items") or []
    if not items:
        return "Nothing is selected in FreeCAD. Ask the user to click the object, or name the part."
    return "Selected: " + "; ".join(_selection_item(s) for s in items) + "."


def _requirements(r: dict) -> str:
    reqs = r.get("requirements") or []
    if not reqs:
        return "No requirements are stored."
    head = ""
    if "all_ok" in r:
        head = "All requirements are satisfied." if r["all_ok"] else f"{len(_failing(reqs))} requirement(s) violated."
    return "\n".join(([head] if head else []) + [requirement_line(x) for x in reqs])


def _activity(r: dict) -> str:
    entries = r.get("entries") or []
    if not entries:
        return "The activity log is empty."
    out = []
    for e in entries:
        src = " (manual)" if e.get("source") == "manual" else ""
        out.append(f"#{e.get('id')} {e.get('time', '')} {e.get('status', '?')} {e.get('method', '?')}{src}: "
                   f"{e.get('summary') or e.get('label') or ''}".rstrip())
    return "\n".join(out)


def _created(r: dict) -> str:
    text = f"Created {part_line(r)}."
    bad = _failing(r.get("requirements"))
    return "\n".join([text] + [f"  {requirement_line(x)}" for x in bad])


def _set_parameters(r: dict) -> str:
    part = r.get("part") or {}
    changed = r.get("changed") or {}
    label = part.get("label") or part.get("name") or "part"
    if changed:
        ch = ", ".join(f"{k} {num(v[0])} → {num(v[1])}" if isinstance(v, (list, tuple)) and len(v) == 2
                       else f"{k} → {num(v)}" for k, v in changed.items())
        text = f"Updated {label}: {ch} (mm)."
    else:
        text = f"No parameter of {label} changed (values were already set)."
    lines = [text, f"Now: {part_line(part)}"] if part else [text]
    reqs = part.get("requirements") or []
    if reqs:
        lines.append(f"Requirements: {len(reqs) - len(_failing(reqs))}/{len(reqs)} satisfied.")
    return "\n".join(lines)


def _placement(r: dict) -> str:
    pl = r.get("placement") or {}
    pos = pl.get("position") or []
    rot = pl.get("rotation") or {}
    text = f"Placed {r.get('label') or r.get('name')} at ({', '.join(num(v) for v in pos)}) mm"
    if rot.get("angle_deg"):
        text += f", rotated {num(rot['angle_deg'])}° about ({', '.join(num(v) for v in rot.get('axis', []))})"
    return text + "."


def _undo(r: dict, verb: str, key: str) -> str:
    return (f"{verb} {r.get(key, 0)} step(s). Undo available: {r.get('available_undo', '?')}, "
            f"redo available: {r.get('available_redo', '?')}.")


def _export(r: dict) -> str:
    size = r.get("bytes")
    size_txt = f" ({size / 1024:.1f} kB)" if isinstance(size, (int, float)) else ""
    parts = r.get("parts") or []
    what = ", ".join(parts) if parts else "all parts"
    return f"Exported {what} as {str(r.get('format', '?')).upper()} to {r.get('path')}{size_txt}."


def _execute_code(r: dict) -> str:
    out = (r.get("stdout") or "").strip()
    res = r.get("result")
    text = "Code ran in FreeCAD."
    if out:
        text += f"\nstdout:\n{out[-2000:]}"
    if res is not None:
        text += f"\nresult: {res}"
    return text


_SUMMARIES = {
    "ping": _ping,
    "get_design_state": _design_state,
    "get_object_info": _object_info,
    "get_selection": _selection,
    "list_requirements": _requirements,
    "check_requirements": _requirements,
    "get_activity_log": _activity,
    "new_document": lambda r: f"Created and activated document "
    f"'{(r.get('document') or {}).get('label') or (r.get('document') or {}).get('name') or r.get('document')}'.",
    "create_plate": _created,
    "create_cylinder": _created,
    "create_box": _created,
    "set_parameters": _set_parameters,
    "set_placement": _placement,
    "delete_object": lambda r: f"Deleted {r.get('deleted')}.",
    "add_requirement": lambda r: f"Stored requirement: {requirement_line(r)}",
    "remove_requirement": lambda r: f"Removed requirement {r.get('removed')}.",
    "undo": lambda r: _undo(r, "Undid", "undone"),
    "redo": lambda r: _undo(r, "Redid", "redone"),
    "save_document": lambda r: f"Saved the document to {r.get('path')}.",
    "export": _export,
    "execute_code": _execute_code,
}


def summarize(method: str, result: Any, action_id: int | None = None) -> str:
    fn = _SUMMARIES.get(method)
    try:
        text = fn(result) if fn and isinstance(result, dict) else f"{method} succeeded."
    except Exception:  # a summary must never hide a successful result
        text = f"{method} succeeded."
    if action_id is not None:
        if method == "undo":
            follow = "Redo with redo()."
        elif method in ("redo", "save_document", "export"):
            follow = ""  # a written file cannot be "undone"; redo is undone by undo() anyway
        else:
            follow = "Undo with undo()."
        text += f"\n✓ Done — action #{action_id} in FreeCAD's AI Activity panel. {follow}".rstrip()
    return text


def unavailable_text(message: str, hint: str) -> str:
    return f"✗ {message}\nHint: {hint}" if hint else f"✗ {message}"
