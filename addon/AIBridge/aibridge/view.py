"""``get_view``: a PNG screenshot of the 3D view so the AI (and user) can see the result.

GUI only. The camera is left where we put it on purpose: the user then sees the same
view the AI was shown, and nothing else (selection, display mode) is changed.
"""
from __future__ import annotations

import base64
import math
import os
import tempfile

from . import protocol
from .protocol import BridgeError
from .registry import method

# direction -> View3DInventor method name
DIRECTIONS = {
    "isometric": "viewIsometric",
    "front": "viewFront",
    "back": "viewRear",
    "top": "viewTop",
    "bottom": "viewBottom",
    "right": "viewRight",
    "left": "viewLeft",
}
MIN_SIZE, MAX_SIZE = 64, 4096
BACKGROUND = "White"  # plain white reads best for a vision model and in reports


@method("get_view", gui_only=True, needs_document=True, label="Screenshot")
def get_view(params: dict) -> dict:
    direction = str(params.get("direction", "isometric")).lower()
    if direction not in DIRECTIONS:
        raise BridgeError(protocol.INVALID_PARAMS, f"Unknown view direction '{direction}'.",
                          hint="Use one of: " + ", ".join(DIRECTIONS) + ".",
                          details={"allowed": list(DIRECTIONS)})
    width = _size(params, "width", 800)
    height = _size(params, "height", 600)
    fit = params.get("fit", True)
    if not isinstance(fit, bool):
        raise BridgeError(protocol.INVALID_PARAMS, "'fit' must be true or false.")

    view = _active_3d_view()
    getattr(view, DIRECTIONS[direction])()
    _wait_for_camera(view)
    if fit:
        view.fitAll()
        _wait_for_camera(view)

    fd, path = tempfile.mkstemp(prefix="aibridge_view_", suffix=".png")
    os.close(fd)
    try:
        view.saveImage(path, width, height, BACKGROUND)
        with open(path, "rb") as fh:
            data = fh.read()
    except Exception as exc:
        raise BridgeError(protocol.INTERNAL, f"Could not render the 3D view: {exc}") from exc
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    if not data:
        raise BridgeError(protocol.INTERNAL, "FreeCAD rendered an empty image.")
    return {"png_base64": base64.b64encode(data).decode("ascii"), "width": width, "height": height}


def _wait_for_camera(view, timeout_s: float = 2.0) -> None:
    """FreeCAD animates camera changes when navigation animations are enabled, and viewTop() returns
    immediately. Capturing right away produced an angled image when a top view was requested (seen in
    a live Claude session), so pump Qt events until the camera orientation stops changing."""
    import time

    try:
        from PySide import QtCore, QtGui
    except ImportError:  # pragma: no cover - GUI only
        return
    app = QtGui.QApplication.instance() if hasattr(QtGui, "QApplication") else QtCore.QCoreApplication.instance()
    if app is None:
        return
    deadline = time.monotonic() + timeout_s
    last, stable = None, 0
    while time.monotonic() < deadline:
        app.processEvents()
        try:
            q = tuple(round(c, 6) for c in view.getCameraOrientation().Q)
        except Exception:  # noqa: BLE001 - camera API missing: nothing to wait for
            return
        stable = stable + 1 if q == last else 0
        if stable >= 3:  # unchanged over ~3 polls → animation finished
            return
        last = q
        time.sleep(0.03)


def _size(params: dict, key: str, default: int) -> int:
    value = params.get(key, default)
    if (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
            or int(value) != value):
        raise BridgeError(protocol.INVALID_PARAMS, f"'{key}' must be a whole number of pixels.")
    value = int(value)
    if not MIN_SIZE <= value <= MAX_SIZE:
        raise BridgeError(protocol.INVALID_PARAMS, f"'{key}' must be between {MIN_SIZE} and {MAX_SIZE} px (got {value}).",
                          hint="800 x 600 is usually enough for the AI to judge the shape.")
    return value


def _active_3d_view():
    """The 3D view of the active document, even if a spreadsheet/drawing tab is in front."""
    import FreeCAD

    if not getattr(FreeCAD, "GuiUp", False):
        raise BridgeError(protocol.GUI_REQUIRED, "Screenshots need the FreeCAD GUI; this FreeCAD runs headless.",
                          hint="Start FreeCAD normally (not freecadcmd) to use get_view; use get_design_state instead.")
    import FreeCADGui

    gdoc = FreeCADGui.ActiveDocument
    if gdoc is None:
        raise BridgeError(protocol.NO_DOCUMENT, "No document is open in FreeCAD.",
                          hint="Create a part or a new document first.")
    view = gdoc.ActiveView
    if view is None or not hasattr(view, "saveImage"):
        views = gdoc.mdiViewsOfType("Gui::View3DInventor")
        if not views:
            raise BridgeError(protocol.GUI_REQUIRED, "The active document has no 3D view to capture.",
                              hint="Open a 3D view for the document (View > Create new view).")
        view = views[0]
    return view
