# AI Bridge RPC contract (MCP server ⇄ FreeCAD addon)

This file is the single source of truth shared by the addon (`addon/AIBridge`) and the MCP server
(`mcp_server`). Change it first, then the code.

## Transport
- TCP on `127.0.0.1`, default port **9890** (override with env `AIBRIDGE_PORT` on both sides).
- Framing: one JSON object per line (UTF-8, `\n` terminated), both directions.
- One request at a time per connection; the client may keep the connection open.
- Discovery + auth: on start the addon writes `%APPDATA%\FreeCAD\aibridge.json`
  (`~/.freecad/aibridge.json` on other OSes; path from `aibridge.protocol.discovery_path()`):
  `{"host": "127.0.0.1", "port": 9890, "token": "<random hex>", "pid": 1234, "freecad": "1.1.4"}`.
  The client must send that token in every request. Wrong/missing token → `UNAUTHORIZED`.
  The token stops other local processes / web pages from driving FreeCAD.

## Request / response
```json
{"id": 1, "token": "…", "method": "create_plate", "params": {"length": 100}}
{"id": 1, "ok": true,  "result": {…}, "action_id": 7}
{"id": 1, "ok": false, "error": {"code": "INVALID_PARAMS", "message": "…", "hint": "…", "details": {}}}
```
`action_id` is present for mutating methods: it is the activity-log entry id (also the undo step).

## Error codes
| code | meaning |
|---|---|
| `UNAUTHORIZED` | bad token |
| `UNKNOWN_METHOD` | method not registered |
| `INVALID_PARAMS` | missing/wrong-typed/out-of-range parameter (checked before touching the model) |
| `NOT_FOUND` | part/object/requirement id does not exist |
| `NO_DOCUMENT` | no active document and method needs one |
| `GEOMETRY_FAILED` | recompute error or invalid/empty shape → change rolled back |
| `REQUIREMENT_VIOLATED` | change would break a stored requirement → change rolled back (`details.violations`) |
| `GUI_REQUIRED` | e.g. screenshot in headless mode |
| `AI_PAUSED` | user pressed "Pause AI" in the panel |
| `CODE_EXECUTION_DISABLED` | `execute_code` called while disabled in the panel |
| `IO_ERROR` | save/export failed |
| `INTERNAL` | unexpected exception (message + traceback tail in `details`) |

## Data model inside FreeCAD
- Each AI part is one **`Part::FeaturePython`** object with proxy `aibridge.parts.AIPart`.
  - `AIKind` (string, read-only): `plate` | `cylinder` | `box`.
  - Parameters are normal FreeCAD properties in group **"Parameters"**, so the user can edit them by
    hand in the Property editor and the shape recomputes. Names (snake_case, mm):
    - plate: `length, width, thickness, hole_count (0|2|4), hole_diameter, hole_inset, corner_radius`
    - cylinder: `diameter, height, bore_diameter (0 = solid), edge_fillet`
    - box: `length, width, height, edge_fillet`
  - `hole_inset` = distance from plate edge to hole **centre**. `corner_radius` rounds the 4 vertical edges.
  - `execute()` builds the shape from parameters with `Part` primitives; raises `ValueError` with a
    human message on impossible geometry.
- `aibridge.parts.validate(kind, params) -> list[str]` returns human-readable problems (empty = ok);
  used before applying changes, so most bad requests fail with `INVALID_PARAMS` and a precise hint.
- Derived values available to requirements and state: `bbox_x, bbox_y, bbox_z, volume, hole_count`,
  plate: `hole_edge_clearance = hole_inset - hole_diameter/2`, `hole_spacing_x`, `hole_spacing_y`,
  cylinder: `wall_thickness = (diameter - bore_diameter)/2` (if bore > 0).
- Requirements are stored as JSON in a hidden `AIRequirements` string property on the constrained part,
  so they survive save/reopen and follow FreeCAD undo/redo and delete: `{"id": "R1", "part": "Plate", "expr": "hole_edge_clearance >= 5", "description": "…"}`.
  `expr` uses parameter/derived names, numbers, `+ - * / ( ) < <= > >= == != and or not`, `min max abs`.
  Evaluated with a whitelisted AST evaluator — never `eval`.

## Mutating method pipeline (dispatcher, in `aibridge.dispatcher`)
1. Reject if paused. 2. Validate params. 3. `doc.openTransaction(label)`. 4. Run op.
5. `doc.recompute()`; every touched object must be valid with a non-null, valid, non-zero-volume shape.
6. Check all requirements of affected parts. 7. Commit (`commitTransaction`) or abort
(`abortTransaction` + recompute) and return the error. 8. Snapshot state (for manual-change diff).
9. Record activity entry (always, success or failure).

## Methods
All lengths in mm. `part` = object Name (or Label; Name wins).

Read-only:
| method | params | result |
|---|---|---|
| `ping` | – | `{freecad_version, gui, document, paused, code_execution_enabled}` |
| `get_design_state` | – | `{document:{name,label,file,modified}, parts:[PartInfo], other_objects:[{name,label,type,bbox}], selection:[SelectionItem], requirements:[ReqStatus], manual_changes:[Change], units:"mm"}` |
| `get_object_info` | `part` | `PartInfo` (works for non-AI objects too: type, bbox, volume, area, placement) |
| `get_selection` | – | `{items:[SelectionItem]}`; headless → empty list with `gui:false` |
| `list_requirements` | `part?` | `{requirements:[ReqStatus]}` |
| `check_requirements` | `part?` | `{all_ok, requirements:[ReqStatus]}` |
| `get_view` | `direction="isometric"` (`isometric|front|top|right|left|back|bottom`), `width=800`, `height=600`, `fit=true` | `{png_base64, width, height}` |
| `get_activity_log` | `limit=20` | `{entries:[ActivityEntry]}` |

Mutating (go through the pipeline, return `action_id`):
| method | params | result |
|---|---|---|
| `new_document` | `name="Design"` | `{document}` |
| `create_plate` | `length, width, thickness, hole_count=0, hole_diameter=6.6, hole_inset=8, corner_radius=0, name="Plate", position=[0,0,0]` | `PartInfo` |
| `create_cylinder` | `diameter, height, bore_diameter=0, edge_fillet=0, name="Cylinder", position=[0,0,0]` | `PartInfo` |
| `create_box` | `length, width, height, edge_fillet=0, name="Box", position=[0,0,0]` | `PartInfo` |
| `set_parameters` | `part, values:{name: number}` | `{part: PartInfo, changed:{name:[old,new]}}` |
| `set_placement` | `part, position?:[x,y,z], rotation?:{axis:[x,y,z], angle_deg}` | `PartInfo` |
| `delete_object` | `part` | `{deleted}` |
| `add_requirement` | `part, expr, description?` | `ReqStatus` (rejected with `REQUIREMENT_VIOLATED` if already false) |
| `remove_requirement` | `id` | `{removed}` |
| `undo` | `steps=1` | `{undone, available_undo, available_redo}` |
| `redo` | `steps=1` | `{redone, available_undo, available_redo}` |
| `save_document` | `path?` (default: current file, else `~/Documents/FreeCAD-AI/<label>.FCStd`) | `{path}` |
| `export` | `format` (`step|stl|obj|iges|brep`), `path?`, `parts?:[names]` | `{path, format, bytes, parts}` |
| `execute_code` | `code` | `{stdout, result}` — disabled by default |

`save_document`, `export`, `undo`, `redo` do not open their own transaction but are logged.

## Shapes
```text
PartInfo     = {name, label, kind|null, type, parameters:{}, derived:{}, features:[{role, description}],
                bbox:{xmin,ymin,zmin,xmax,ymax,zmax,x,y,z}, volume, area, placement:{position, rotation:{axis, angle_deg}},
                valid, requirements:[ReqStatus]}
SelectionItem= {name, label, kind|null, subelements:["Face3"], bbox, picked_point?}
ReqStatus    = {id, part, expr, description, ok, value_summary}   # e.g. "hole_edge_clearance=4.7 (needs >= 5)"
Change       = {object, kind:"added"|"removed"|"parameter"|"placement"|"shape", detail, old?, new?}
ActivityEntry= {id, time, method, label, params, status:"ok"|"error"|"rejected", summary, error?, duration_ms, source:"ai"|"manual"}
```
`features` for a plate example: `[{role:"base_plate", description:"100 × 60 × 5 mm"},
{role:"mounting_holes", description:"4 × Ø6.6 through, 8 mm from edges"}, {role:"rounded_corners", description:"R5 vertical edges"}]`.

## Additions agreed after the parallel build
- `dispatcher.dispatch(method, params, req_id=None)` returns the full response including `id`.
- `delete_object` also returns `removed_requirements`; `undo`/`redo` also return `steps` and `message`.
- Read-only calls are logged too (except `ping`, `get_activity_log`) without `action_id`.
- Manual edits detected before an AI call are logged once as `method="manual_edit"`, `source="manual"`.
- `get_design_state` works with no document (`document: null`) — used by Task 2 ("which project is open").
- `details.violations` is a list of `ReqStatus`. `new_document` returns `{document: DocumentInfo}`.
- `position`: plates and boxes = min corner; cylinders = centre of the bottom face.
- `AIBRIDGE_OUTPUT_DIR` overrides the default save/export directory.
