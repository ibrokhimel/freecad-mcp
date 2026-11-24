# AI Bridge addon: GUI init.
#
# FreeCAD exec()s this file at GUI start-up (no __file__, Mod/AIBridge is on sys.path).
# It (1) imports the ops layer so all RPC methods register, (2) registers the AI Bridge
# commands and puts them in a toolbar + the Tools menu of every workbench, and (3) starts
# the server once the main window is up (preference AutoStart, default on).

import traceback

import FreeCAD
import FreeCADGui


def _aibridge_import(module_name):
    """Import an aibridge module; report (not raise) failures so the panel can show them."""
    try:
        __import__(module_name)
        return True
    except ModuleNotFoundError as exc:
        if exc.name == module_name:  # file simply absent: a warning is enough
            FreeCAD.Console.PrintWarning(f"AI Bridge: {module_name} is not installed; its methods are unavailable.\n")
            return False
        FreeCAD.Console.PrintError(f"AI Bridge: failed to import {module_name}:\n{traceback.format_exc()}\n")
        return False
    except Exception:
        FreeCAD.Console.PrintError(f"AI Bridge: failed to import {module_name}:\n{traceback.format_exc()}\n")
        return False


_aibridge_import("aibridge.ops")   # registers modelling/query methods (may be missing in dev checkouts)
_aibridge_import("aibridge.view")  # registers get_view

AIBRIDGE_PREFS = "User parameter:BaseApp/Preferences/Mod/AIBridge"
AIBRIDGE_COMMANDS = ["AIBridge_Start", "AIBridge_Stop", "AIBridge_Pause", "AIBridge_ShowPanel"]


def _aibridge_icon(name):
    import aibridge.panel

    return str(aibridge.panel.RESOURCES / f"{name}.svg")


class AIBridgeStartCommand:
    def GetResources(self):
        return {"Pixmap": _aibridge_icon("start"), "MenuText": "Start AI Bridge server",
                "ToolTip": "Let an MCP client (e.g. Claude Desktop) connect to FreeCAD on 127.0.0.1."}

    def IsActive(self):
        import aibridge.server

        return not aibridge.server.is_running()

    def Activated(self):
        import aibridge.panel

        err = aibridge.panel.start_server()
        if err:
            from PySide import QtGui

            QtGui.QMessageBox.warning(FreeCADGui.getMainWindow(), "AI Bridge", err)


class AIBridgeStopCommand:
    def GetResources(self):
        return {"Pixmap": _aibridge_icon("stop"), "MenuText": "Stop AI Bridge server",
                "ToolTip": "Disconnect AI clients and stop listening."}

    def IsActive(self):
        import aibridge.server

        return aibridge.server.is_running()

    def Activated(self):
        import aibridge.panel

        aibridge.panel.stop_server()


class AIBridgePauseCommand:
    def GetResources(self):
        return {"Pixmap": _aibridge_icon("pause"), "MenuText": "Pause / resume AI",
                "ToolTip": "Toggle: while paused every AI request is rejected and the model is left alone."}

    def IsActive(self):
        return True

    def Activated(self):
        from aibridge import activity

        activity.log.paused = not activity.log.paused
        FreeCAD.Console.PrintMessage(f"AI Bridge: AI {'paused' if activity.log.paused else 'resumed'}\n")


class AIBridgeShowPanelCommand:
    def GetResources(self):
        return {"Pixmap": _aibridge_icon("panel"), "MenuText": "Show AI Activity panel",
                "ToolTip": "Show what the AI is doing: each action, its result, errors and requirements."}

    def IsActive(self):
        return True

    def Activated(self):
        import aibridge.panel

        aibridge.panel.show_panel()


class AIBridgeManipulator:
    """Adds the commands to the Tools menu of every workbench (FreeCAD >= 1.0 API).

    The manipulator can only append to existing toolbars, so the toolbar itself is a
    "global" custom toolbar (see _aibridge_ensure_global_toolbar).
    """

    def modifyMenuBar(self):
        return [{"append": cmd, "menuItem": "Std_DlgParameter"} for cmd in reversed(AIBRIDGE_COMMANDS)]


def _aibridge_ensure_global_toolbar():
    """Define an "AI Bridge" toolbar shown in every workbench.

    Uses the same parameter group as Tools > Customize > Toolbars > Global, so the user can
    hide or edit it there. "Active" is only set on first creation to respect a hidden toolbar.
    """
    grp = FreeCAD.ParamGet("User parameter:BaseApp/Workbench/Global/Toolbar/AIBridge")
    if not grp.GetString("Name"):
        grp.SetString("Name", "AI Bridge")
        grp.SetBool("Active", True)
    for cmd in AIBRIDGE_COMMANDS:
        grp.SetString(cmd, "AIBridge")


def _aibridge_register_commands():
    FreeCADGui.addCommand("AIBridge_Start", AIBridgeStartCommand())
    FreeCADGui.addCommand("AIBridge_Stop", AIBridgeStopCommand())
    FreeCADGui.addCommand("AIBridge_Pause", AIBridgePauseCommand())
    FreeCADGui.addCommand("AIBridge_ShowPanel", AIBridgeShowPanelCommand())
    _aibridge_ensure_global_toolbar()
    if hasattr(FreeCADGui, "addWorkbenchManipulator"):
        FreeCADGui.addWorkbenchManipulator(AIBridgeManipulator())
    else:
        FreeCAD.Console.PrintWarning("AI Bridge: this FreeCAD has no workbench manipulator API; "
                                     "use the macro console: import aibridge.panel; aibridge.panel.show_panel()\n")


def _aibridge_on_gui_ready():
    """Runs from the Qt event loop, i.e. after the main window exists."""
    prefs = FreeCAD.ParamGet(AIBRIDGE_PREFS)
    try:
        import aibridge.panel

        if prefs.GetBool("AutoStart", True):
            aibridge.panel.start_server()
        if prefs.GetBool("ShowPanelOnStart", True):
            aibridge.panel.show_panel()
    except Exception:
        FreeCAD.Console.PrintError(f"AI Bridge: start-up failed:\n{traceback.format_exc()}\n")


_aibridge_register_commands()
try:
    from PySide import QtCore

    QtCore.QTimer.singleShot(1000, _aibridge_on_gui_ready)
except Exception:
    FreeCAD.Console.PrintError(f"AI Bridge: could not schedule start-up:\n{traceback.format_exc()}\n")
