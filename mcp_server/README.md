# freecad-ai-mcp

MCP server (stdio) that lets an AI assistant (Claude Desktop, Claude Code, any MCP client) design
parts in a running FreeCAD through the **AI Bridge** addon. Protocol: [`../docs/rpc-contract.md`](../docs/rpc-contract.md).

```
MCP client ──stdio──> freecad-ai-mcp ──JSON lines / TCP 127.0.0.1:9890 + token──> FreeCAD (AI Bridge addon)
```

Built on the official MCP Python SDK (`mcp` 2.x, `MCPServer` — the v2 name of FastMCP).

## Install and check

Requires [uv](https://docs.astral.sh/uv/) and FreeCAD with the addon (`scripts/install_addon.ps1`).

```powershell
uv sync --directory mcp_server             # creates mcp_server/.venv
# start FreeCAD (the addon starts the bridge), then:
uv run --directory mcp_server freecad-ai-mcp --check
```

`--check` prints FreeCAD version, open document and endpoint, and exits 1 with a hint if FreeCAD
is not reachable.

## Configure a client

Claude Desktop: merge [`claude_desktop_config.example.json`](claude_desktop_config.example.json)
into `%APPDATA%\Claude\claude_desktop_config.json` (adjust the path), then restart Claude Desktop.

Claude Code (one line):

```powershell
claude mcp add freecad -- uv --directory C:\Users\User\Documents\gvera\01-freecad-mcp\mcp_server run freecad-ai-mcp
```

Connection settings come from the discovery file the addon writes on start
(`%APPDATA%\FreeCAD\aibridge.json`: host, port, token). Overrides: `AIBRIDGE_HOST`, `AIBRIDGE_PORT`,
`AIBRIDGE_TOKEN`. The file is re-read on every reconnect, so restarting FreeCAD needs no MCP restart.

## Tools

| Tool | What it does |
|---|---|
| `ping` | Connection status: FreeCAD version, GUI, document, paused, execute_code enabled |
| `get_design_state` | Whole design: parts + parameters + derived values, selection, requirements, **manual changes** |
| `get_object_info` | Dimensions, volume, area, placement, features of one object |
| `get_selection` | What the user has selected in FreeCAD |
| `list_requirements` / `check_requirements` | Stored design requirements and their pass/fail |
| `get_view` | PNG screenshot of the 3D view (returned as MCP image content) |
| `get_activity_log` | Recent AI/manual actions from the AI Activity panel |
| `new_document` | New empty document |
| `create_plate` | Plate with 0/2/4 mounting holes and rounded corners |
| `create_cylinder` | Solid cylinder or hollow tube (`bore_diameter`) |
| `create_box` | Box with optional edge fillet |
| `set_parameters` | Change any dimension of an AI part (thickness, corner_radius, hole_inset, …) |
| `set_placement` | Move / rotate a part |
| `delete_object` | Delete an object (undoable) |
| `add_requirement` / `remove_requirement` | Store / drop constraints that later changes must respect |
| `undo` / `redo` | FreeCAD undo stack (one step per AI action) |
| `save_document` | Save `.FCStd` |
| `export` | STEP / STL / OBJ / IGES / BREP |
| `execute_code` | Escape hatch, disabled by default in FreeCAD |

Every tool returns a one-line human summary (what changed, old → new, action id) plus the full JSON
(`structuredContent`). Failures are MCP tool errors with readable text:

```
✗ Corner radius 40 mm is too large for a 60 mm wide plate.
Hint: Use corner_radius below 30 mm.
Change was rolled back; the model is unchanged.
(error code GEOMETRY_FAILED, logged as action #12)
```

Also: resources `freecad://design-state`, `freecad://activity-log`; prompts `design_assistant`,
`new_part`. Tool annotations mark read-only / destructive / idempotent tools for client approval UIs.

## Tests

No FreeCAD needed — a fake bridge (threaded TCP server) stands in for the addon:

```powershell
uv run --directory mcp_server pytest ../tests/mcp -q
```
