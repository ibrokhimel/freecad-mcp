# Task 1 — Implementation Plan

Status: draft, 2026-11-24. Budget: ~1.5 days (5 tasks share the window to Nov 29).

## 1. Goal in one sentence
User describes a part in plain language; an AI assistant builds and edits a real, parametric
FreeCAD model through an MCP server we write, with clear feedback, error reporting, undo, and export —
and the user can edit the model by hand in between without breaking the AI's understanding.

## 2. Current state
- Folder holds only scaffolding (README template, empty `docs/`, `demo/`).
- Available: Python 3.13, uv 0.13, Node 26.
- FreeCAD 1.1.4 installed (winget, per-user): `%LOCALAPPDATA%\Programs\FreeCAD 1.1\bin\`
  (`freecad.exe`, `freecadcmd.exe`, embedded Python 3.11.14). Headless import verified.
- Addon goes in `%APPDATA%\FreeCAD\v1-1\Mod\AIBridge` (verify path on first launch).

## 3. Research to do (Phase 0, ~2 h)
Existing integrations to review and cite in the README:
- `neka-nat/freecad-mcp` — FreeCAD addon runs an XML-RPC server; separate MCP server forwards
  tool calls. Tools: create/edit/delete object, `execute_code`, `get_view` screenshot, parts library.
  Most popular; our main reference.
- `bonninr/freecad_mcp`, `jango-blockchained/mcp-freecad`, `contextform/freecad-mcp` — compare scope.
- Non-MCP routes: FreeCAD Python console / macros, `FreeCADCmd` headless, CadQuery/build123d
  (code-CAD), FreeCAD's built-in AI addons if any.
- MCP spec + Python SDK (`mcp` / FastMCP).

Expected finding: existing servers lean on `execute_code` (LLM writes raw Python). That works for
demos but is fragile: no design intent, edits rebuild from scratch, errors surface as tracebacks,
no undo, manual edits are invisible. That gap is our contribution.

## 4. Architecture

```
Claude Desktop / Claude Code  (chat UI)
        │  MCP (stdio)
        ▼
freecad-mcp server  (Python, FastMCP, run with uv)      ← reusable in Task 3
        │  JSON-RPC over localhost TCP (token-guarded)
        ▼
FreeCAD addon "AI Bridge" (runs inside FreeCAD GUI)
   ├─ RPC listener thread → queue → executed on Qt main thread (FreeCAD is not thread-safe)
   ├─ Operation layer: transactions, validation, design-intent metadata
   └─ "AI Activity" dock panel: live log of each action, status, Undo button
```

Why two processes: FreeCAD embeds its own Python; the MCP server must be a separate process the
AI client launches. Same pattern as neka-nat, rewritten so we own the operation layer.

## 5. Own contribution (what makes this more than "install and demo")
1. **Parametric, intent-aware tools** instead of raw code. Parts are built as PartDesign bodies driven
   by a per-part Spreadsheet of named parameters (`length`, `width`, `thickness`, `hole_d`,
   `hole_inset`, `fillet_r`). "Increase thickness to 8 mm" changes one cell → holes and fillets survive.
2. **Design-intent metadata**: each feature carries custom properties (`ai_role="mounting_holes"`,
   `ai_part="plate"`). The AI addresses features by meaning, not by fragile names like `Pocket001`.
3. **Transactions + validation**: every tool call is one FreeCAD undo transaction. After recompute we
   check `isValid()`, recompute errors, and volume > 0. On failure we abort the transaction and return
   a structured error (what failed, why, suggestion) — the model stays clean.
3b. **Requirement registry** (research showed no existing project does this): requirements such as
   "holes 10 mm from edge", "wall ≥ 2 mm", "4 holes" are stored in the document and re-checked after
   every AI or manual change. AI edits that violate them are rolled back; manual violations are
   reported. Tools: `add_requirement`, `list_requirements`, `check_requirements`.
4. **Manual-edit awareness**: `get_design_state` re-reads the live document (parameters, features,
   bounding boxes, selection) on every turn, and reports changes made by hand since the last AI call.
5. **Visual feedback**: `get_view` returns a screenshot so the AI (and user) can confirm the result.
6. **In-FreeCAD activity panel**: shows each AI action as it runs (pending → done / failed), with
   the parameters changed and one-click Undo. Gives the user control over automated actions.
7. `execute_code` kept only as an escape hatch, off by default, and logged visibly in the panel.

## 6. MCP tool set (v1)
| Tool | Purpose |
|---|---|
| `get_design_state` | Open document, objects, parameters, features, bbox, selection, manual-change diff |
| `get_object_info(name)` | Dimensions, volume, placement, feature roles |
| `get_selection` | "Dimensions of the currently selected object" |
| `create_plate(l,w,t, holes?)` | Box plate, optional hole pattern |
| `create_cylinder(d,h, bore_d?)` | Solid or hollow cylinder / tube |
| `create_box`, `create_primitive` | Generic shapes for other requests |
| `add_hole_pattern(part, d, inset/positions)` | Mounting holes as one parametric feature |
| `fillet_edges(part, r, which="vertical"\|"all"\|"top")` | "Round the corners" |
| `set_parameter(part, name, value)` | Any dimension change; validated |
| `move_feature`, `delete_object` | Edits |
| `undo` / `redo` | Roll back AI or manual steps |
| `get_view(direction)` | Screenshot (PNG) |
| `save_document(path)` | `.FCStd` |
| `export(path, format)` | STEP, STL, OBJ, IGES |
| `execute_code` (guarded) | Escape hatch |

Plus MCP **prompts/resources**: a system prompt telling the model to read state before editing and to
ask when a request is ambiguous (e.g. "move holes closer" without a distance).

## 7. Phases
| # | Phase | Output | Est. |
|---|---|---|---|
| 0 | Install FreeCAD, research existing servers | `docs/research.md` | 2 h |
| 1 | Addon skeleton: RPC server on main thread, ping, dock panel stub | addon loads in FreeCAD | 2 h |
| 2 | MCP server skeleton + `get_design_state`, `get_selection`, `get_view` | Claude sees FreeCAD | 2 h |
| 3 | Parametric builders: plate+holes, cylinder/tube, fillet, set_parameter | demo designs work | 4 h |
| 4 | Transactions, validation, structured errors, undo, manual-edit diff | reliability | 2 h |
| 5 | Save/export, activity panel polish | UX | 2 h |
| 6 | Tests (pytest with `FreeCADCmd` for the operation layer; MCP tool tests with mocked RPC) | `docs/testing.md` | 2 h |
| 7 | Demo script, recording, README sections | submission | 2 h |

## 8. Demo script (maps to required demonstration)
1. "Create a rectangular plate 100 × 60 × 5 mm with four mounting holes." → design 1
2. "Round the corners of the plate." → modify
3. User drags/edits something by hand in FreeCAD → "Increase its thickness to 8 mm." → holes and
   fillets preserved, manual change noticed
4. "Move the mounting holes closer to the center." → AI asks by how much, or uses a sane default and says so
5. "Create a cylindrical object with a hollow center." → design 2
6. Select an object → "Tell me the dimensions of the currently selected object." → retrieve info
7. Ask for something impossible (fillet radius 40 mm on 5 mm plate) → clean failure, model unchanged
8. "Export the completed design." → STEP + STL in `demo/output/`

## 9. Repository layout (planned)
```
01-freecad-mcp/
  addon/AIBridge/        FreeCAD addon (InitGui.py, rpc_server.py, ops/, panel.py)
  mcp_server/            FastMCP server (pyproject.toml, server.py, rpc_client.py)
  tests/
  docs/  demo/  README.md  .env.example
```

## 10. Risks
- FreeCAD GUI thread: all doc work must run on the Qt main thread → queue + QTimer.
- PartDesign topological naming: fillets on edges can break after edits. Mitigation: select edges by
  geometry rule (e.g. "vertical edges") at recompute time, not stored edge names. FreeCAD 1.0 TNP
  fixes help.
- Screenshot only works with GUI, not headless — fine for demo, tests use FreeCADCmd.
- Time: if behind, drop activity-panel Undo button and IGES/OBJ export first.

## 11. Decisions (confirmed 2026-11-24)
- Chat UI: **Claude Desktop** as the MCP client, plus our in-FreeCAD "AI Activity" dock panel.
  Rejected for now: in-FreeCAD chat panel (needs an API key and ~4 h more; listed as a next step).
- Base: **own addon and MCP server**, with neka-nat/freecad-mcp cited as the reference design.

## 12. Build decisions (2026-11-24, before parallel build)
- Parts are `Part::FeaturePython` objects (`aibridge.parts.AIPart`) with parameters as normal
  properties, not PartDesign sketch/pad/pocket trees. Why: every recompute rebuilds the shape from
  parameters, so there are no topological-naming failures (fillets and holes always find their edges);
  the user can edit the same parameters by hand in the Property editor; validation can explain
  impossible geometry precisely. Cost: the tree is less "native" than PartDesign.
- Transport: JSON lines over localhost TCP port 9890 with a token from a discovery file.
  Full contract: `docs/rpc-contract.md`.
- Ownership for the parallel build: shared core (`protocol.py`, `registry.py`, `activity.py`) by the
  integrator; addon transport + GUI (server, panel, screenshot, InitGui, install script) by agent A;
  modeling ops + dispatcher + requirements + state diff + headless tests by agent B; MCP server by agent C.
