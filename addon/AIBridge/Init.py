# AI Bridge addon: application (non-GUI) init.
#
# Intentionally empty. The bridge starts from InitGui.py because the GUI provides the Qt
# main thread that executes AI requests safely. For a headless freecadcmd session run:
#     import aibridge.ops, aibridge.server; aibridge.server.serve_forever()
