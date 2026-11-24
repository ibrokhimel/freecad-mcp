# Research — Existing FreeCAD AI / MCP integrations

Date: 2026-11-24. Method: shallow-cloned each repository and inspected source code (tool
registrations, threading, transaction and validation calls), plus GitHub API metadata.
Web pages were not relied on; numbers below come from the code and the API.

## Environment
- FreeCAD 1.1.4 (winget), embedded Python 3.11.14, per-user install at
  `%LOCALAPPDATA%\Programs\FreeCAD 1.1\bin\`. Headless `freecadcmd.exe` works.

## Projects reviewed

| Project | Stars | Last push | License | Shape |
|---|---|---|---|---|
| neka-nat/freecad-mcp | 3466 | 2026-11-16 | MIT | Addon + XML-RPC (port 9875) + Python MCP server |
| ghbalf/freecad-ai | 640 | 2026-11-24 | LGPL-2.1 | In-FreeCAD chat workbench (own LLM loop), 72 tools, also MCP |
| spkane/freecad-addon-robust-mcp-server | 280 | 2026-11-24 | Apache-2.0 | Addon + XML-RPC/socket (9875–9877), ~150+ tools, PyPI/Docker |
| contextform/freecad-mcp | 143 | 2025-08-15 | none | Socket bridge, 9 coarse tools, `execute_python` |
| theosib/FreeCAD-MCP-Server | 38 | 2026-03-05 | none | TCP 9876, 9 tools, inspection-focused |
| jango-blockchained/mcp-freecad | 27 | 2025-11-06 | MIT | Primitives + booleans + export, stale (README cites FreeCAD 0.20) |

### neka-nat/freecad-mcp (reference design)
- Architecture: FreeCAD addon runs `SimpleXMLRPCServer` on a thread; requests go into a
  `queue.Queue` that a `QTimer` drains on the Qt main thread (`rpc_server/gui_dispatch.py`).
  MCP server (FastMCP, stdio or HTTP) is a separate process launched by Claude Desktop via `uv`.
- Tools: `create_document`, `create_object`, `edit_object`, `delete_object`, `get_object(s)`,
  `get_view`, `execute_code` (+ async/headless variants), `insert_part_from_library`, `get_parts_list`,
  `list_documents`, `reload_document`, status tools.
- Uses `openTransaction` on create/edit. Screenshots attached to responses.
- Gap: object-level API (generic `Part::Box` + properties). Non-trivial requests fall back to
  `execute_code`, i.e. LLM-written Python. No notion of what a feature *means*.

### ghbalf/freecad-ai (strongest competitor)
- Full chat dock inside FreeCAD with its own provider layer (Ollama / cloud APIs), 72 tools including
  PartDesign (pad, pocket, fillet, patterns), spreadsheets, `set_expression`, undo/redo, assemblies, FEM.
- Wraps code execution in a transaction and aborts on error (`core/executor.py`).
- Gap: still primarily code-generation oriented; README warns of crashes from generated code.
  No tracking of design requirements or of manual edits between turns.

### spkane robust MCP server
- Very broad low-level surface: sketch geometry + constraints, PartDesign, CAM, Draft, export
  (STEP/STL/IGES/OBJ), undo/redo, selection, screenshots, console log.
- Gap: ~150 low-level tools cost many tokens per turn and push the LLM to compose sketches
  constraint by constraint, which is where natural-language edits break. No intent layer.

### Others
- theosib: good inspection ideas (`get_document_graph`, `tracked_recompute`, `get_sketch_diagnostics`).
- contextform: coarse "operations" tools plus selection continuation; inactive since 2025-08.
- jango-blockchained: primitives and booleans only; stale.

## Other ways to drive FreeCAD
- Python console / macros inside the GUI (what every addon above uses under the hood).
- `freecadcmd` headless: good for tests and batch export, no screenshots.
- Code-CAD (CadQuery, build123d) + import STEP: simple for LLMs, but loses the live editable
  FreeCAD model and manual interaction — fails the "continue manually, then AI again" requirement.
- Research: arXiv 2508.00843 (LLM-generated FreeCAD scripts with error-driven refinement),
  CAD-Assistant (arXiv 2412.13810, VLLM + FreeCAD tools). Both confirm code-gen is brittle without
  validation feedback.

## Findings that shape our design
1. The GUI-thread pattern (RPC thread → queue → QTimer on main thread) is standard and proven.
   We reuse the *pattern* (credited to neka-nat), not the code.
2. Primitives and code execution are already well covered. Competing on tool count is pointless.
3. **No project tracks design intent or requirements.** After "increase thickness to 8 mm",
   nothing checks that holes still go through, stay inset, or that fillets still fit.
4. **No project detects manual edits** between AI turns. The AI re-reads raw objects and must guess.
5. Feedback in the FreeCAD window is weak in MCP-based tools: the user sees shapes appear but not
   *what the AI did* or how to revert one step.

## Our contribution (positioning)

> Update after the build: the parts were finally implemented as `Part::FeaturePython` objects with
> parameter properties instead of PartDesign + Spreadsheet (see `docs/decisions.md` and
> `docs/PLAN.md` §12). The positioning below is unchanged.

A **design-intent layer** on top of FreeCAD:
- Small set of high-level, parametric part tools (plate with hole pattern, tube/cylinder, box,
  fillet, set parameter) built as PartDesign bodies driven by a Spreadsheet.
- **Requirement registry**: user requirements ("holes 10 mm from edge", "wall ≥ 2 mm",
  "keep 4 holes") are stored in the document and re-checked after every change, AI or manual.
  Violations are reported, and AI edits that break them are rolled back.
- **Manual-edit diff**: each state read reports what changed in the document since the AI's last action.
- **Transactions + validation** on every call: invalid shape or recompute error → abort, structured error.
- **AI Activity dock panel** in FreeCAD: live action log, status, changed parameters,
  requirement checks, per-step Undo.
- `execute_code` kept only as a guarded, visibly logged escape hatch.
