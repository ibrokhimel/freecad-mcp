"""Reading the live document: PartInfo / SelectionItem builders, snapshots and manual-change diffs.

The dispatcher calls :func:`remember` after every AI action. Anything that differs between that
snapshot and the live document was done by hand in FreeCAD, which is how the AI learns about manual
edits instead of working from a stale picture of the model.
"""
from __future__ import annotations

import FreeCAD as App

from . import parts, requirements

_ROUND = 4  # mm / mm³ precision for snapshots; avoids reporting float noise as a "change"

# doc.Name -> snapshot taken right after the last AI action on that document
_last: dict[str, dict] = {}


# ---------------------------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------------------------

def _shape(obj):
    shape = getattr(obj, "Shape", None)
    return shape if shape is not None and not shape.isNull() else None


def bbox(obj) -> dict | None:
    shape = _shape(obj)
    if shape is None:
        return None
    bb = parts.exact_bbox(shape)
    r = lambda v: round(v, _ROUND)  # noqa: E731
    return {"xmin": r(bb.XMin), "ymin": r(bb.YMin), "zmin": r(bb.ZMin), "xmax": r(bb.XMax), "ymax": r(bb.YMax),
            "zmax": r(bb.ZMax), "x": r(bb.XLength), "y": r(bb.YLength), "z": r(bb.ZLength)}


def placement(obj) -> dict | None:
    pl = getattr(obj, "Placement", None)
    if pl is None:
        return None
    axis = pl.Rotation.Axis
    return {"position": [round(pl.Base.x, _ROUND), round(pl.Base.y, _ROUND), round(pl.Base.z, _ROUND)],
            "rotation": {"axis": [round(axis.x, _ROUND), round(axis.y, _ROUND), round(axis.z, _ROUND)],
                         "angle_deg": round(pl.Rotation.Angle * 180.0 / 3.141592653589793, _ROUND)}}


def _valid(obj) -> bool:
    if not obj.isValid():
        return False
    if hasattr(obj, "Shape"):
        shape = _shape(obj)
        return shape is not None and shape.isValid()
    return True


def part_info(obj) -> dict:
    """PartInfo for any object; AI parts additionally carry kind, parameters, derived values, features."""
    shape = _shape(obj)
    ai = parts.is_ai_part(obj)
    doc = obj.Document
    return {
        "name": obj.Name,
        "label": obj.Label,
        "kind": obj.AIKind if ai else None,
        "type": obj.TypeId,
        "parameters": parts.read_params(obj) if ai else {},
        "derived": parts.derived(obj) if ai else {},
        "features": parts.features(obj),
        "bbox": bbox(obj),
        "volume": round(shape.Volume, _ROUND) if shape is not None else None,
        "area": round(shape.Area, _ROUND) if shape is not None else None,
        "placement": placement(obj),
        "valid": _valid(obj),
        "requirements": requirements.list_status(doc, obj.Name),
    }


def other_object_info(obj) -> dict:
    return {"name": obj.Name, "label": obj.Label, "type": obj.TypeId, "bbox": bbox(obj)}


def document_info(doc) -> dict:
    return {"name": doc.Name, "label": doc.Label, "file": doc.FileName or None, "modified": _modified(doc)}


def _modified(doc) -> bool:
    """The real "unsaved changes" flag lives on the GUI document; headless we approximate it with
    "never saved but not empty" or "has objects waiting for recompute"."""
    if App.GuiUp:
        import FreeCADGui as Gui

        gdoc = Gui.getDocument(doc.Name)
        if gdoc is not None:
            return bool(gdoc.Modified)
    return (not doc.FileName and bool(doc.Objects)) or doc.isTouched()


def selection_items() -> list[dict]:
    """Current GUI selection; empty when FreeCAD runs headless."""
    if not App.GuiUp:
        return []
    import FreeCADGui as Gui

    items = []
    for sel in Gui.Selection.getSelectionEx():
        obj = sel.Object
        item = {"name": obj.Name, "label": obj.Label, "kind": obj.AIKind if parts.is_ai_part(obj) else None,
                "subelements": list(sel.SubElementNames), "bbox": bbox(obj)}
        if sel.PickedPoints:
            p = sel.PickedPoints[0]
            item["picked_point"] = [round(p.x, _ROUND), round(p.y, _ROUND), round(p.z, _ROUND)]
        items.append(item)
    return items


# ---------------------------------------------------------------------------------------------
# Snapshots and diffs
# ---------------------------------------------------------------------------------------------

def snapshot(doc) -> dict:
    """Comparable summary of every object: {name: {label, kind, type, params, placement, bbox, volume}}."""
    snap = {}
    for obj in doc.Objects:
        shape = _shape(obj)
        pl = placement(obj)
        snap[obj.Name] = {
            "label": obj.Label,
            "kind": obj.AIKind if parts.is_ai_part(obj) else None,
            "type": obj.TypeId,
            "params": {k: round(v, _ROUND) for k, v in parts.read_params(obj).items()} if parts.is_ai_part(obj) else {},
            "placement": pl,
            "bbox": bbox(obj),
            "volume": round(shape.Volume, 2) if shape is not None else None,
        }
    return snap


def diff(old: dict, new: dict) -> list[dict]:
    """Change list from ``old`` to ``new``. Shape changes are only reported when no parameter or
    placement change already explains them (e.g. a manual edit of a plain Part::Box)."""
    changes: list[dict] = []
    for name in new.keys() - old.keys():
        n = new[name]
        changes.append({"object": name, "kind": "added", "detail": f"{n['label']} ({n['kind'] or n['type']}) added"})
    for name in old.keys() - new.keys():
        o = old[name]
        changes.append({"object": name, "kind": "removed", "detail": f"{o['label']} removed"})
    for name in sorted(old.keys() & new.keys()):
        o, n = old[name], new[name]
        explained = False
        for key in sorted(set(o["params"]) | set(n["params"])):
            a, b = o["params"].get(key), n["params"].get(key)
            if a != b:
                explained = True
                changes.append({"object": name, "kind": "parameter",
                                "detail": f"{n['label']}.{key} changed {_num(a)} → {_num(b)}", "old": a, "new": b})
        if o["placement"] != n["placement"]:
            explained = True
            changes.append({"object": name, "kind": "placement", "detail": f"{n['label']} moved/rotated",
                            "old": o["placement"], "new": n["placement"]})
        if not explained and (o["bbox"] != n["bbox"] or o["volume"] != n["volume"]):
            changes.append({"object": name, "kind": "shape", "detail": f"{n['label']} shape changed",
                            "old": {"bbox": o["bbox"], "volume": o["volume"]},
                            "new": {"bbox": n["bbox"], "volume": n["volume"]}})
        if o["label"] != n["label"]:
            changes.append({"object": name, "kind": "parameter",
                            "detail": f"renamed '{o['label']}' → '{n['label']}'", "old": o["label"], "new": n["label"]})
    return changes


def _num(v) -> str:
    if v is None:
        return "–"
    return f"{v:g}" if isinstance(v, float) else str(v)


def remember(doc) -> None:
    """Record the state right after an AI action."""
    if doc is not None:
        _last[doc.Name] = snapshot(doc)


def forget(doc_name: str) -> None:
    _last.pop(doc_name, None)


def manual_changes(doc) -> list[dict]:
    """Changes since the AI last acted on ``doc`` (empty if the AI never touched it)."""
    old = _last.get(doc.Name)
    return [] if old is None else diff(old, snapshot(doc))
