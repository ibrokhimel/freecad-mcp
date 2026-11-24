"""Test-only hook to simulate *user* actions (property edits, GUI selection) from the end-to-end script.

Loaded only when FreeCAD is started with the environment variable ``AIBRIDGE_TEST_HOOKS=1``
(see demo/e2e_demo.py). It is registered as a read-only method on purpose: the dispatcher does not
take an "after AI action" snapshot for read-only calls, so whatever this code changes shows up as a
*manual* change on the next AI call — exactly like an edit made by hand in the Property editor.
Never enable it in normal use: it executes arbitrary code.
"""
from __future__ import annotations

import FreeCAD as App

from . import activity
from .protocol import AI_PAUSED, BridgeError
from .registry import method


@method("_simulate_user", needs_document=False, label="User action in FreeCAD (simulated for testing)")
def simulate_user(params: dict) -> dict:
    # Read-only methods skip the dispatcher's pause check, so honour "Pause AI" here explicitly.
    if activity.log.paused:
        raise BridgeError(AI_PAUSED, "AI actions are paused in FreeCAD")
    code = str(params.get("code", ""))
    scope = {"App": App, "doc": App.ActiveDocument}
    if App.GuiUp:
        import FreeCADGui as Gui

        scope["Gui"] = Gui
    with_transaction = App.ActiveDocument is not None
    if with_transaction:
        App.ActiveDocument.openTransaction("Manual edit")
    exec(compile(code, "<simulated user action>", "exec"), scope)  # noqa: S102 - test hook only
    if with_transaction:
        App.ActiveDocument.recompute()
        App.ActiveDocument.commitTransaction()
    return {"done": True}


@method("_grab_window", needs_document=False, label="Grab window (test hook)")
def grab_window(params: dict) -> dict:
    """Save a picture of the FreeCAD main window (demo video frames). Not logged: see dispatcher._QUIET."""
    import FreeCADGui as Gui

    Gui.updateGui()
    ok = Gui.getMainWindow().grab().save(str(params["path"]))
    return {"saved": bool(ok)}
