"""Parametric AI parts: one ``Part::FeaturePython`` object per part, rebuilt from its parameters.

Why FeaturePython instead of a PartDesign tree: every recompute rebuilds the whole shape from the
named parameters, so holes and fillets always find their edges (no topological-naming breakage),
the user can edit the very same parameters in the Property editor, and :func:`validate` can explain
impossible geometry precisely *before* the model is touched (see docs/PLAN.md section 12).

Coordinate conventions (local to the part, ``Placement`` moves it):
- plate / box: corner at the origin, extending to +X (length), +Y (width), +Z (thickness/height).
- cylinder: base centre at the origin, axis +Z.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import FreeCAD as App
import Part

KINDS = ("plate", "cylinder", "box")
GROUP = "Parameters"
EPS = 1e-6


@dataclass(frozen=True)
class ParamSpec:
    name: str
    default: float
    min: float               # inclusive lower bound (strict ">" rules live in validate())
    description: str
    unit: str = "mm"
    required: bool = False   # must be given when the part is created
    integer: bool = False

    @property
    def prop_type(self) -> str:
        return "App::PropertyInteger" if self.integer else "App::PropertyLength"

    def to_dict(self) -> dict:
        return {"name": self.name, "default": self.default, "min": self.min, "description": self.description,
                "unit": self.unit, "required": self.required, "type": "integer" if self.integer else "length"}


PARAMS: dict[str, list[ParamSpec]] = {
    "plate": [
        ParamSpec("length", 100, 0, "Plate size along X", required=True),
        ParamSpec("width", 60, 0, "Plate size along Y", required=True),
        ParamSpec("thickness", 5, 0, "Plate thickness along Z", required=True),
        ParamSpec("hole_count", 0, 0, "Number of through holes: 0, 2 (on the X axis) or 4 (one per corner)",
                  unit="", integer=True),
        ParamSpec("hole_diameter", 6.6, 0, "Through-hole diameter (6.6 = clearance for M6)"),
        ParamSpec("hole_inset", 8, 0, "Distance from the plate edge to each hole centre"),
        ParamSpec("corner_radius", 0, 0, "Radius of the 4 vertical corner edges (0 = sharp)"),
    ],
    "cylinder": [
        ParamSpec("diameter", 30, 0, "Outer diameter", required=True),
        ParamSpec("height", 40, 0, "Height along Z", required=True),
        ParamSpec("bore_diameter", 0, 0, "Diameter of the concentric through bore (0 = solid)"),
        ParamSpec("edge_fillet", 0, 0, "Radius of the top and bottom outer edges (0 = sharp)"),
    ],
    "box": [
        ParamSpec("length", 50, 0, "Size along X", required=True),
        ParamSpec("width", 50, 0, "Size along Y", required=True),
        ParamSpec("height", 50, 0, "Size along Z", required=True),
        ParamSpec("edge_fillet", 0, 0, "Radius applied to all 12 edges (0 = sharp)"),
    ],
}


def spec(kind: str) -> dict[str, ParamSpec]:
    return {p.name: p for p in PARAMS[kind]}


def defaults(kind: str) -> dict[str, float]:
    return {p.name: p.default for p in PARAMS[kind]}


def _fmt(v: float) -> str:
    """Numbers for humans: 5.0 -> '5', 4.70001 -> '4.7'."""
    return f"{v:.3f}".rstrip("0").rstrip(".") if abs(v - round(v)) > EPS else str(int(round(v)))


# ---------------------------------------------------------------------------------------------
# Validation (pure maths, no FreeCAD objects) — run before anything is changed in the document
# ---------------------------------------------------------------------------------------------

def validate(kind: str, params: dict) -> list[str]:
    """Return human-readable problems with ``params`` (complete parameter set); empty = buildable."""
    if kind not in PARAMS:
        return [f"unknown part kind '{kind}' (known: {', '.join(KINDS)})"]
    problems: list[str] = []
    for p in PARAMS[kind]:
        v = params.get(p.name)
        if v is None:
            problems.append(f"{p.name} is missing")
        elif p.integer and float(v) != int(v):
            problems.append(f"{p.name} must be a whole number, got {v}")
        elif v < p.min:
            problems.append(f"{p.name} {_fmt(v)} must not be negative")
    if problems:
        return problems
    return {"plate": _validate_plate, "cylinder": _validate_cylinder, "box": _validate_box}[kind](params)


def _positive(params: dict, names: tuple[str, ...]) -> list[str]:
    return [f"{n} must be greater than 0 mm, got {_fmt(params[n])}" for n in names if params[n] <= 0]


def _validate_plate(p: dict) -> list[str]:
    problems = _positive(p, ("length", "width", "thickness"))
    if problems:
        return problems
    L, W, r = p["length"], p["width"], p["corner_radius"]
    n, d, inset = int(p["hole_count"]), p["hole_diameter"], p["hole_inset"]
    short_side, short_name = (W, "width") if W <= L else (L, "length")
    if r > 0 and r >= short_side / 2 - EPS:
        problems.append(f"corner_radius {_fmt(r)} mm is too large: must be < {_fmt(short_side / 2)} mm "
                        f"(half the plate {short_name} {_fmt(short_side)} mm)")
    if n not in (0, 2, 4):
        problems.append(f"hole_count must be 0, 2 or 4, got {n}")
        return problems
    if n == 0:
        return problems
    if d <= 0:
        problems.append(f"hole_diameter must be greater than 0 mm when hole_count is {n}")
        return problems
    clearance = inset - d / 2
    if clearance <= EPS:
        problems.append(f"holes break through the plate edge: hole_inset {_fmt(inset)} mm minus half the "
                        f"hole diameter ({_fmt(d / 2)} mm) leaves {_fmt(clearance)} mm; "
                        f"hole_inset must be > {_fmt(d / 2)} mm")
        return problems
    # Holes must not touch each other (spacing between centres > diameter).
    spacing_x = L - 2 * inset
    if spacing_x <= d + EPS:
        problems.append(f"holes overlap along the length: centre spacing {_fmt(spacing_x)} mm "
                        f"(length {_fmt(L)} - 2 × hole_inset {_fmt(inset)}) must be > hole_diameter {_fmt(d)} mm")
    if n == 4:
        spacing_y = W - 2 * inset
        if spacing_y <= d + EPS:
            problems.append(f"holes overlap along the width: centre spacing {_fmt(spacing_y)} mm "
                            f"(width {_fmt(W)} - 2 × hole_inset {_fmt(inset)}) must be > hole_diameter {_fmt(d)} mm")
    if problems or r <= 0:
        return problems
    # With rounded corners a hole near a corner can cut through the arc even though it clears both
    # straight edges. Exact test: the hole disk fits iff its centre is >= d/2 inside the rounded outline.
    centres = hole_centres(L, W, n, inset)
    if any(-_rounded_rect_sdf(x, y, L, W, r) < d / 2 + EPS for x, y in centres):
        need = _min_inset_for_corners(L, W, n, d, r)
        problems.append(f"mounting holes cut into the rounded corners: with corner_radius {_fmt(r)} mm and "
                        f"Ø{_fmt(d)} holes, hole_inset must be at least {_fmt(need)} mm (now {_fmt(inset)} mm); "
                        f"or reduce corner_radius")
    return problems


def _validate_cylinder(p: dict) -> list[str]:
    problems = _positive(p, ("diameter", "height"))
    if problems:
        return problems
    D, H, b, f = p["diameter"], p["height"], p["bore_diameter"], p["edge_fillet"]
    if b > 0 and b >= D - EPS:
        problems.append(f"bore_diameter {_fmt(b)} mm must be smaller than the outer diameter {_fmt(D)} mm")
        return problems
    if f > 0:
        limit, why = H / 2, f"half the height {_fmt(H)} mm"
        wall = (D - b) / 2 if b > 0 else D / 2
        if wall < limit:
            limit, why = wall, (f"the wall thickness (diameter {_fmt(D)} - bore {_fmt(b)}) / 2" if b > 0
                                else f"the radius ({_fmt(D)} / 2)")
        if f >= limit - EPS:
            problems.append(f"edge_fillet {_fmt(f)} mm is too large: must be < {_fmt(limit)} mm ({why})")
    return problems


def _validate_box(p: dict) -> list[str]:
    problems = _positive(p, ("length", "width", "height"))
    if problems:
        return problems
    f = p["edge_fillet"]
    smallest = min(p["length"], p["width"], p["height"])
    if f > 0 and f >= smallest / 2 - EPS:
        problems.append(f"edge_fillet {_fmt(f)} mm is too large: must be < {_fmt(smallest / 2)} mm "
                        f"(half the smallest side {_fmt(smallest)} mm)")
    return problems


def hole_centres(L: float, W: float, n: int, inset: float) -> list[tuple[float, float]]:
    if n == 4:
        return [(inset, inset), (L - inset, inset), (L - inset, W - inset), (inset, W - inset)]
    if n == 2:
        return [(inset, W / 2), (L - inset, W / 2)]
    return []


def _rounded_rect_sdf(x: float, y: float, L: float, W: float, r: float) -> float:
    """Signed distance from (x, y) to the outline of an L×W rectangle with corner radius r (<0 inside)."""
    qx = abs(x - L / 2) - (L / 2 - r)
    qy = abs(y - W / 2) - (W / 2 - r)
    outside = math.hypot(max(qx, 0.0), max(qy, 0.0))
    return outside + min(max(qx, qy), 0.0) - r


def _min_inset_for_corners(L: float, W: float, n: int, d: float, r: float) -> float:
    """Smallest hole_inset whose holes clear the rounded corners (bisection on the exact test)."""
    def fits(inset: float) -> bool:
        return all(-_rounded_rect_sdf(x, y, L, W, r) >= d / 2 for x, y in hole_centres(L, W, n, inset))

    lo, hi = d / 2, min(L, W) / 2
    if not fits(hi):
        return hi
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if fits(mid) else (mid, hi)
    return math.ceil(hi * 100) / 100  # round up to 0.01 mm so the suggestion really fits


# ---------------------------------------------------------------------------------------------
# Shape builders (local coordinates)
# ---------------------------------------------------------------------------------------------

def build_shape(kind: str, p: dict) -> Part.Shape:
    """Build the solid for ``kind`` from a complete parameter dict; ValueError if impossible."""
    problems = validate(kind, p)
    if problems:
        raise ValueError("; ".join(problems))
    try:
        return {"plate": _build_plate, "cylinder": _build_cylinder, "box": _build_box}[kind](p)
    except Part.OCCError as exc:  # OpenCascade refused (e.g. fillet) despite validation
        raise ValueError(f"OpenCascade could not build the {kind}: {exc}") from exc


def _is_vertical(edge) -> bool:
    a, b = edge.Vertexes[0].Point, edge.Vertexes[-1].Point
    return abs(a.x - b.x) < EPS and abs(a.y - b.y) < EPS and abs(a.z - b.z) > EPS


def _build_plate(p: dict) -> Part.Shape:
    L, W, T = p["length"], p["width"], p["thickness"]
    shape = Part.makeBox(L, W, T)
    if p["corner_radius"] > 0:
        # Selected by geometry at every rebuild, never by stored edge names (no TNP issues).
        shape = shape.makeFillet(p["corner_radius"], [e for e in shape.Edges if _is_vertical(e)])
    n = int(p["hole_count"])
    if n:
        radius = p["hole_diameter"] / 2
        tools = [Part.makeCylinder(radius, T + 2, App.Vector(x, y, -1))
                 for x, y in hole_centres(L, W, n, p["hole_inset"])]
        shape = shape.cut(Part.makeCompound(tools))
    return _single_solid(shape)


def _build_cylinder(p: dict) -> Part.Shape:
    R, H = p["diameter"] / 2, p["height"]
    shape = Part.makeCylinder(R, H)
    if p["edge_fillet"] > 0:
        outer = [e for e in shape.Edges if hasattr(e.Curve, "Radius") and abs(e.Curve.Radius - R) < EPS]
        shape = shape.makeFillet(p["edge_fillet"], outer)
    if p["bore_diameter"] > 0:
        shape = shape.cut(Part.makeCylinder(p["bore_diameter"] / 2, H + 2, App.Vector(0, 0, -1)))
    return _single_solid(shape)


def _build_box(p: dict) -> Part.Shape:
    shape = Part.makeBox(p["length"], p["width"], p["height"])
    if p["edge_fillet"] > 0:
        shape = shape.makeFillet(p["edge_fillet"], shape.Edges)
    return _single_solid(shape)


def _single_solid(shape: Part.Shape) -> Part.Shape:
    """Boolean results come back as compounds; keep the plain solid so exports and volume are clean."""
    solids = shape.Solids
    return solids[0] if len(solids) == 1 else shape


# ---------------------------------------------------------------------------------------------
# FeaturePython proxy
# ---------------------------------------------------------------------------------------------

class AIPart:
    """Proxy for an AI part. Stateless: everything lives in FreeCAD properties, so save/reopen and
    undo work without custom serialisation."""

    def __init__(self, obj, kind: str):
        obj.Proxy = self
        self.last_error = ""
        obj.addProperty("App::PropertyString", "AIKind", "AI", "Kind of AI part (set at creation, read-only)")
        obj.AIKind = kind
        obj.setEditorMode("AIKind", 1)  # read-only in the Property editor
        for p in PARAMS[kind]:
            obj.addProperty(p.prop_type, p.name, GROUP, f"{p.description}" + (f" [{p.unit}]" if p.unit else ""))
            setattr(obj, p.name, int(p.default) if p.integer else p.default)

    def execute(self, obj) -> None:
        """Rebuild the shape. Raises ValueError on impossible geometry; FreeCAD then marks the object
        invalid and shows the message, and the dispatcher reads it from ``last_error``."""
        try:
            shape = build_shape(obj.AIKind, read_params(obj))
        except ValueError as exc:
            self.last_error = str(exc)
            raise
        self.last_error = ""
        shape.Placement = obj.Placement  # assigning Shape would otherwise reset the placement
        obj.Shape = shape

    def onDocumentRestored(self, obj) -> None:
        self.last_error = ""

    # FreeCAD >= 1.0 uses dumps/loads, older versions __getstate__/__setstate__. No state to keep.
    def dumps(self):
        return None

    def loads(self, state):
        self.last_error = ""
        return None

    __getstate__ = dumps

    def __setstate__(self, state):
        self.last_error = ""


class ViewProviderAIPart:
    """Minimal view provider (icon per kind). Defined unconditionally so GUI documents restore it;
    only attached when the GUI is up."""

    _ICONS = {"plate": "Part_Box", "cylinder": "Part_Cylinder", "box": "Part_Box"}

    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        kind = getattr(getattr(self, "Object", None), "AIKind", "box")
        return f":/icons/{self._ICONS.get(kind, 'Part_Box')}.svg"

    def updateData(self, obj, prop):
        pass

    def onChanged(self, vobj, prop):
        pass

    def dumps(self):
        return None

    def loads(self, state):
        return None


# ---------------------------------------------------------------------------------------------
# Public helpers used by ops / state / requirements
# ---------------------------------------------------------------------------------------------

def is_ai_part(obj) -> bool:
    return getattr(obj, "AIKind", None) in PARAMS and isinstance(getattr(obj, "Proxy", None), AIPart)


def read_params(obj) -> dict[str, float]:
    """Current parameter values as plain floats/ints (Quantities unwrapped)."""
    out = {}
    for p in PARAMS[obj.AIKind]:
        v = getattr(obj, p.name)
        out[p.name] = int(v) if p.integer else float(getattr(v, "Value", v))
    return out


def apply_params(obj, values: dict) -> None:
    sp = spec(obj.AIKind)
    for name, v in values.items():
        setattr(obj, name, int(v) if sp[name].integer else float(v))


def create_part(doc, kind: str, name: str, params: dict, position=(0.0, 0.0, 0.0)):
    """Add an AI part to ``doc``. ``params`` may be partial (defaults fill the rest).
    Raises ValueError listing the problems if the parameters are not buildable."""
    full = {**defaults(kind), **params}
    problems = validate(kind, full)
    if problems:
        raise ValueError("; ".join(problems))
    obj = doc.addObject("Part::FeaturePython", name)
    obj.Label = name
    AIPart(obj, kind)
    if App.GuiUp and getattr(obj, "ViewObject", None) is not None:
        ViewProviderAIPart(obj.ViewObject)
    apply_params(obj, full)
    obj.Placement = App.Placement(App.Vector(*position), App.Rotation())
    return obj


def exact_bbox(shape):
    """Bounding box from the exact geometry. ``Shape.BoundBox`` uses the display mesh once the GUI has
    tessellated the shape (a Ø40 tube then measured 39.907 mm), which is wrong for a dimension query."""
    try:
        return shape.optimalBoundingBox(False, False)
    except Exception:  # noqa: BLE001 - very old builds; fall back to the fast box
        return shape.BoundBox


def derived(obj) -> dict[str, float]:
    """Values computed from the parameters/shape, usable in requirements (names in the contract)."""
    out: dict[str, float] = {}
    shape = getattr(obj, "Shape", None)
    if shape is not None and not shape.isNull():
        bb = exact_bbox(shape)
        out.update(bbox_x=round(bb.XLength, 6), bbox_y=round(bb.YLength, 6), bbox_z=round(bb.ZLength, 6),
                   volume=round(shape.Volume, 6))
    if not is_ai_part(obj):
        return out
    p = read_params(obj)
    kind = obj.AIKind
    if kind == "plate":
        n = int(p["hole_count"])
        out["hole_count"] = n
        if n:
            out["hole_edge_clearance"] = round(p["hole_inset"] - p["hole_diameter"] / 2, 6)
            out["hole_spacing_x"] = round(p["length"] - 2 * p["hole_inset"], 6)
            out["hole_spacing_y"] = round(p["width"] - 2 * p["hole_inset"], 6) if n == 4 else 0.0
    elif kind == "cylinder":
        out["hole_count"] = 1 if p["bore_diameter"] > 0 else 0
        if p["bore_diameter"] > 0:
            out["wall_thickness"] = round((p["diameter"] - p["bore_diameter"]) / 2, 6)
    else:
        out["hole_count"] = 0
    return out


def features(obj) -> list[dict]:
    """Design-intent description of the part, addressed by role rather than by edge/face names."""
    if not is_ai_part(obj):
        return []
    p = read_params(obj)
    f = _fmt
    kind = obj.AIKind
    if kind == "plate":
        out = [{"role": "base_plate", "description": f"{f(p['length'])} × {f(p['width'])} × {f(p['thickness'])} mm"}]
        n = int(p["hole_count"])
        if n:
            where = "one near each corner" if n == 4 else "on the long axis"
            out.append({"role": "mounting_holes",
                        "description": f"{n} × Ø{f(p['hole_diameter'])} through, {f(p['hole_inset'])} mm from "
                                       f"edges ({where})"})
        if p["corner_radius"] > 0:
            out.append({"role": "rounded_corners", "description": f"R{f(p['corner_radius'])} vertical edges"})
        return out
    if kind == "cylinder":
        out = [{"role": "body", "description": f"Ø{f(p['diameter'])} × {f(p['height'])} mm"}]
        if p["bore_diameter"] > 0:
            wall = (p["diameter"] - p["bore_diameter"]) / 2
            out.append({"role": "bore", "description": f"Ø{f(p['bore_diameter'])} through, wall {f(wall)} mm"})
        if p["edge_fillet"] > 0:
            out.append({"role": "edge_fillet", "description": f"R{f(p['edge_fillet'])} top and bottom outer edges"})
        return out
    out = [{"role": "body", "description": f"{f(p['length'])} × {f(p['width'])} × {f(p['height'])} mm"}]
    if p["edge_fillet"] > 0:
        out.append({"role": "edge_fillet", "description": f"R{f(p['edge_fillet'])} all edges"})
    return out


def summary(obj) -> str:
    """One-line description for activity log entries, e.g. 'plate 100×60×5 mm with 4 holes Ø6.6'."""
    if not is_ai_part(obj):
        return obj.Label
    p = read_params(obj)
    f = _fmt
    if obj.AIKind == "plate":
        s = f"plate {f(p['length'])}×{f(p['width'])}×{f(p['thickness'])} mm"
        extras = []
        if p["hole_count"]:
            extras.append(f"{int(p['hole_count'])} holes Ø{f(p['hole_diameter'])}")
        if p["corner_radius"] > 0:
            extras.append(f"R{f(p['corner_radius'])} corners")
        return s + (" with " + ", ".join(extras) if extras else "")
    if obj.AIKind == "cylinder":
        s = f"cylinder Ø{f(p['diameter'])}×{f(p['height'])} mm"
        if p["bore_diameter"] > 0:
            s += f" with Ø{f(p['bore_diameter'])} bore"
        return s
    return f"box {f(p['length'])}×{f(p['width'])}×{f(p['height'])} mm"
