# AI Bridge addon: GUI init.
#
# FreeCAD exec()s this file at GUI start-up with separate globals/locals, so names defined
# here are not visible inside functions defined here. Everything therefore lives in the
# importable module aibridge.gui; this file only imports things in the right order:
#   1. aibridge.ops  -> registers modelling/query methods (and the dispatcher's needs)
#   2. aibridge.view -> registers get_view
#   3. aibridge.gui  -> toolbar/menu commands + server auto-start once the window is up

import traceback

import FreeCAD

for _aibridge_mod in ("aibridge.ops", "aibridge.view"):
    try:
        __import__(_aibridge_mod)
    except ModuleNotFoundError as _aibridge_exc:
        if _aibridge_exc.name == _aibridge_mod:  # file absent (e.g. partial checkout)
            FreeCAD.Console.PrintWarning(f"AI Bridge: {_aibridge_mod} is not installed; its methods are unavailable.\n")
        else:
            FreeCAD.Console.PrintError(f"AI Bridge: failed to import {_aibridge_mod}:\n{traceback.format_exc()}\n")
    except Exception:
        FreeCAD.Console.PrintError(f"AI Bridge: failed to import {_aibridge_mod}:\n{traceback.format_exc()}\n")

try:
    import aibridge.gui

    aibridge.gui.setup()
except Exception:
    FreeCAD.Console.PrintError(f"AI Bridge: GUI set-up failed:\n{traceback.format_exc()}\n")
