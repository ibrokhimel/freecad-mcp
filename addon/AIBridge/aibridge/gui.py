"""GUI integration: toolbar commands, Tools menu entries and start-up behaviour.

Lives in a real module (not in InitGui.py) because FreeCAD exec()s InitGui.py with separate
globals/locals, so functions defined there cannot see classes defined next to them.
"""
from __future__ import annotations

import traceback

import FreeCAD
import FreeCADGui

from . import activity, panel, server

PREFS = "User parameter:BaseApp/Preferences/Mod/AIBridge"
GLOBAL_TOOLBAR = "User parameter:BaseApp/Workbench/Global/Toolbar/AIBridge"
COMMANDS = ["AIBridge_Start", "AIBridge_Stop", "AIBridge_Pause", "AIBridge_ShowPanel"]


def _icon(name: str) -> str:
    return str(panel.RESOURCES / f"{name}.svg")


class StartCommand:
    def GetResources(self):
        return {"Pixmap": _icon("start"), "MenuText": "Start AI Bridge server",
                "ToolTip": "Let an MCP client (e.g. Claude Desktop) connect to FreeCAD on 127.0.0.1."}

    def IsActive(self):
        return not server.is_running()

    def Activated(self):
        err = panel.start_server()
        if err:
            panel.QtWidgets.QMessageBox.warning(FreeCADGui.getMainWindow(), "AI Bridge", err)
        _refresh_panel()


class StopCommand:
    def GetResources(self):
        return {"Pixmap": _icon("stop"), "MenuText": "Stop AI Bridge server",
                "ToolTip": "Disconnect AI clients and stop listening."}

    def IsActive(self):
        return server.is_running()

    def Activated(self):
        panel.stop_server()
        _refresh_panel()


class PauseCommand:
    def GetResources(self):
        return {"Pixmap": _icon("pause"), "MenuText": "Pause / resume AI",
                "ToolTip": "Toggle: while paused every AI request is rejected and the model is left alone."}

    def IsActive(self):
        return True

    def Activated(self):
        activity.log.paused = not activity.log.paused
        FreeCAD.Console.PrintMessage(f"AI Bridge: AI {'paused' if activity.log.paused else 'resumed'}\n")
        _refresh_panel()


class ShowPanelCommand:
    def GetResources(self):
        return {"Pixmap": _icon("panel"), "MenuText": "Show AI Activity panel",
                "ToolTip": "Show what the AI is doing: each action, its result, errors and requirements."}

    def IsActive(self):
        return True

    def Activated(self):
        panel.show_panel()


class Manipulator:
    """Adds the commands to the Tools menu of every workbench (FreeCAD >= 1.0 API).

    The manipulator can only add to existing toolbars, so the toolbar itself is a
    "global" custom toolbar (see ensure_global_toolbar).
    """

    def modifyMenuBar(self):
        return [{"append": cmd, "menuItem": "Std_DlgParameter"} for cmd in reversed(COMMANDS)]


def ensure_global_toolbar() -> None:
    """Define an "AI Bridge" toolbar shown in every workbench.

    Same parameter group as Tools > Customize > Toolbars > Global, so the user can hide or
    edit it there. "Active" is only set on first creation to respect a hidden toolbar.
    """
    grp = FreeCAD.ParamGet(GLOBAL_TOOLBAR)
    if not grp.GetString("Name"):
        grp.SetString("Name", "AI Bridge")
        grp.SetBool("Active", True)
    for cmd in COMMANDS:
        grp.SetString(cmd, "AIBridge")


_registered = False


def setup() -> None:
    """Called once from InitGui.py: register commands and schedule the server start."""
    global _registered
    if _registered:
        return
    FreeCADGui.addCommand("AIBridge_Start", StartCommand())
    FreeCADGui.addCommand("AIBridge_Stop", StopCommand())
    FreeCADGui.addCommand("AIBridge_Pause", PauseCommand())
    FreeCADGui.addCommand("AIBridge_ShowPanel", ShowPanelCommand())
    ensure_global_toolbar()
    if hasattr(FreeCADGui, "addWorkbenchManipulator"):
        FreeCADGui.addWorkbenchManipulator(Manipulator())
    _registered = True
    # The main window and event loop are not running yet; start once they are.
    panel.QtCore.QTimer.singleShot(1000, on_gui_ready)


def on_gui_ready() -> None:
    prefs = FreeCAD.ParamGet(PREFS)
    try:
        if prefs.GetBool("AutoStart", True):
            panel.start_server()
        if prefs.GetBool("ShowPanelOnStart", True):
            panel.show_panel()
    except Exception:
        FreeCAD.Console.PrintError(f"AI Bridge: start-up failed:\n{traceback.format_exc()}\n")


def _refresh_panel() -> None:
    p = panel.panel()
    if p is not None:
        p.refresh_status()
