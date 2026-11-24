# Task 1 — FreeCAD Natural Language & MCP Integration

> **Status: Complete.** All required demonstrations work against a real FreeCAD 1.1.4 GUI. See [Limitations](#limitations-and-incomplete-functionality).

You describe a part in plain language to Claude (Desktop or Code). Claude calls our **MCP server**, which drives a running FreeCAD through our **AI Bridge addon**. The addon builds **parametric** parts, so later edits keep holes, fillets and stored requirements. Every AI change is one undo step: it is validated, checked against your stated requirements and rolled back if it breaks something. It also appears live in an **AI Activity** panel inside FreeCAD. You can edit the model by hand at any time. On its next turn the AI sees exactly what you changed and builds on it.

![FreeCAD with the plate and tube built by the AI, and the AI Activity panel on the right](docs/screenshots/e2e-freecad-window.png)

## Contents
- [Architecture](#architecture)
- [What it does (mapped to the brief)](#what-it-does-mapped-to-the-brief)
- [Demo](#demo)
- [Setup and execution](#setup-and-execution)
- [Research summary](#research-summary)
- [Technical decisions](#technical-decisions)
- [UI/UX decisions](#uiux-decisions)
- [Testing and verification](#testing-and-verification)
- [External software, libraries and services](#external-software-libraries-and-services)
- [Limitations and incomplete functionality](#limitations-and-incomplete-functionality)
- [Next steps](#next-steps)

## Architecture

```mermaid
flowchart TB
    U([User]) -- natural language --> C["Claude Desktop / Claude Code<br/>(MCP client, chat UI)"]
    C -- "MCP over stdio<br/>22 tools · 2 resources · 2 prompts" --> S["freecad-ai-mcp<br/>(mcp_server/, Python 3.13, uv)"]
    S -- "JSON lines over TCP 127.0.0.1:9890<br/>+ token from %APPDATA%\FreeCAD\aibridge.json" --> B
    subgraph FC["FreeCAD 1.1 GUI process (Python 3.11)"]
      B["AI Bridge addon: server thread"] -- queue --> Q["QTimer on Qt main thread"]
      Q --> D["Dispatcher: transaction → op → recompute →<br/>validate → requirement check → commit / abort"]
      D --> P["AIPart objects (Part::FeaturePython)<br/>plate · cylinder · box"]
      D --> A["AI Activity panel (dock)"]
      M([Manual edits in Property editor]) --> P
    end
```

| Layer | Path | Role |
|---|---|---|
| MCP server | [`mcp_server/src/freecad_ai_mcp/`](mcp_server/src/freecad_ai_mcp/) | One tool per RPC method. It writes the human-readable summaries and errors. It reconnects when FreeCAD restarts. |
| RPC contract | [`docs/rpc-contract.md`](docs/rpc-contract.md) | Single source of truth: methods, error codes, data shapes. |
| Addon transport | [`addon/AIBridge/aibridge/server.py`](addon/AIBridge/aibridge/server.py) | TCP listener, token check, main-thread queue. |
| Reliability layer | [`dispatcher.py`](addon/AIBridge/aibridge/dispatcher.py), [`requirements.py`](addon/AIBridge/aibridge/requirements.py), [`state.py`](addon/AIBridge/aibridge/state.py) | Transactions, validation, rollback, requirements, manual-change diff. |
| Modeling | [`parts.py`](addon/AIBridge/aibridge/parts.py), [`ops.py`](addon/AIBridge/aibridge/ops.py), [`view.py`](addon/AIBridge/aibridge/view.py) | Parametric parts, operations, save/export, screenshots. |
| GUI | [`panel.py`](addon/AIBridge/aibridge/panel.py), [`gui.py`](addon/AIBridge/aibridge/gui.py) | AI Activity dock panel, toolbar commands, auto-start. |

## What it does (mapped to the brief)

**Expected functionality**

| Brief requirement | How | Proven in |
|---|---|---|
| Connect an AI assistant to FreeCAD through MCP | Own MCP server (stdio) + own FreeCAD addon | [E2E transcript](docs/e2e-transcript.md), [live NL session](docs/nl-session-claude-code.md) |
| Understand natural-language design instructions | Claude picks the tools. Tool descriptions map words such as "round the corners" to `corner_radius`. Server instructions tell the model to ask about missing dimensions or state its defaults. | [Live NL session](docs/nl-session-claude-code.md): 8 unscripted model turns |
| Create actual 3D designs | `create_plate`, `create_cylinder`, `create_box` produce real solids in the FreeCAD document | E2E steps 1, 10; [screenshots](docs/screenshots/) |
| Modify previously generated designs | `set_parameters`, `set_placement`, `delete_object` change the existing part. Nothing is rebuilt from scratch. | E2E steps 3, 5, 6, 13 |
| Retrieve information about the open design | `get_design_state`, `get_object_info`, `get_selection`, `get_view` (PNG) | E2E steps 5, 12; NL turn 6 |
| Understand and preserve design requirements | Parametric parts keep holes and fillets through edits. `add_requirement` stores constraints such as `hole_edge_clearance >= 4.5`, and later edits that break one are rolled back. | E2E steps 2, 5, 7 |
| Identify unsuccessful operations and communicate errors | Validation before touching the model. Geometry and requirement checks after the change. Errors carry numbers, a hint and "rolled back". | E2E steps 7, 8, 9; NL turn 7 |
| Save and export | `save_document` (`.FCStd`), `export` (STEP, STL, OBJ, IGES, BREP) | E2E step 14; [`demo/samples/`](demo/samples/) |
| Manual interaction, then continue with the AI | Parameters are normal FreeCAD properties. The AI's next call reports `manual_changes` (e.g. `Plate.width changed 60 → 70`). | E2E steps 4–5, 11–12 |

**Required demonstration**

| Required | Where |
|---|---|
| At least two designs through natural language | Mounting plate and hollow tube: [NL session](docs/nl-session-claude-code.md) turns 1 and 5, [E2E](docs/e2e-transcript.md) steps 1 and 10 |
| Modify an existing design | Rounded corners, thickness 5 → 8 mm, holes moved inward: NL turns 2–4, E2E steps 3, 5, 6 |
| Retrieve design information | "Tell me the dimensions of the cylinder": NL turn 6. Selected object: E2E step 12. |
| Export the final result | STEP: NL turn 8. STEP + STL + `.FCStd`: E2E step 14, files in [`demo/samples/`](demo/samples/) |

## Demo

- **Video:** [`demo/video/demo.mp4`](demo/video/demo.mp4) (1:42, no audio). It is built automatically from a real run: after every MCP tool call, FreeCAD grabs its own main window (`scripts/run_e2e.ps1`), and `demo/make_video.py` adds the user request and the AI's result line as captions. Manual steps are simulated with the test-only hook. A narrated live recording with Claude Desktop can follow `demo/demo-script.md`.
- **Live demo script (≈5 min, 12 steps, each mapped to a requirement):** [`demo/demo-script.md`](demo/demo-script.md).
- **Recorded evidence you can read now:**
  - [`docs/nl-session-claude-code.md`](docs/nl-session-claude-code.md): a real model (Claude Code headless) handles the brief's example requests. The prompts were scripted. Every tool choice and reply is the model's own.
  - [`docs/e2e-transcript.md`](docs/e2e-transcript.md): 15 scripted steps against the real FreeCAD GUI through the real MCP server, with the exact text the AI receives, plus screenshots.
  - Output files: [`demo/samples/Demo.FCStd`](demo/samples/Demo.FCStd), [`Demo.step`](demo/samples/Demo.step), [`Demo.stl`](demo/samples/Demo.stl).

## Setup and execution

Tested on Windows 11 Pro only. You need [uv](https://docs.astral.sh/uv/) (0.13+). The server does not use API keys or other secrets. The bridge token is generated by FreeCAD at start-up, so there is no `.env` file.

1. **Install FreeCAD 1.1** (per-user install at `%LOCALAPPDATA%\Programs\FreeCAD 1.1`):
   ```powershell
   winget install FreeCAD.FreeCAD
   ```
2. **Install the addon.** This links `addon/AIBridge` into FreeCAD's `Mod` folder as a directory junction. It is idempotent. Use `-Uninstall` to remove it.
   ```powershell
   .\scripts\install_addon.ps1
   ```
3. **Start FreeCAD** (or run `.\scripts\start_freecad.ps1`). The bridge starts automatically. The **AI Activity** panel shows `● Running on 127.0.0.1:9890`.
4. **Install the MCP server and check the connection:**
   ```powershell
   uv sync --directory mcp_server
   uv run --directory mcp_server freecad-ai-mcp --check   # prints FreeCAD version + endpoint, exit 1 with a hint if unreachable
   ```
5. **Connect a client** (adjust the path to your checkout):
   - **Claude Desktop:** merge this into `%APPDATA%\Claude\claude_desktop_config.json` (from [`mcp_server/claude_desktop_config.example.json`](mcp_server/claude_desktop_config.example.json)), then restart Claude Desktop.
     ```json
     {
       "mcpServers": {
         "freecad": {
           "command": "uv",
           "args": ["--directory", "C:\\Users\\User\\Documents\\gvera\\01-freecad-mcp\\mcp_server", "run", "freecad-ai-mcp"]
         }
       }
     }
     ```
   - **Claude Code:**
     ```powershell
     claude mcp add freecad -- uv --directory C:\Users\User\Documents\gvera\01-freecad-mcp\mcp_server run freecad-ai-mcp
     ```
6. Ask, for example, *"Create a rectangular plate measuring 100 × 60 × 5 mm with four mounting holes."*

Saves and exports go to `~/Documents/FreeCAD-AI/` by default. Exports go next to the saved `.FCStd` if there is one. Override this with `AIBRIDGE_OUTPUT_DIR`. The port can be changed with `AIBRIDGE_PORT` on both sides. Tool list and options: [`mcp_server/README.md`](mcp_server/README.md).

**Run the tests:**
```powershell
.\scripts\run_tests.ps1   # addon + transport in FreeCAD's Python (headless) and MCP server with a fake bridge
.\scripts\run_e2e.ps1     # close FreeCAD first: starts a fresh GUI, runs demo/e2e_demo.py through the real MCP server
```

## Research summary

Full notes: [`docs/research.md`](docs/research.md). We cloned and read the source of six existing projects. These were neka-nat/freecad-mcp, ghbalf/freecad-ai, the spkane robust MCP server, contextform, theosib and jango-blockchained. We also looked at non-MCP routes: macros, `freecadcmd` and code-CAD (CadQuery/build123d).

- **Proven pattern, reused (not copied):** an addon in FreeCAD, an RPC thread and a queue drained by a `QTimer` on the Qt main thread, and a separate MCP process. This comes from neka-nat/freecad-mcp.
- **Gaps we target:** existing servers either expose generic objects and fall back to LLM-written Python (`execute_code`), or expose ~150 low-level tools. **None of them tracks design requirements. None of them notices manual edits between AI turns.** In MCP-based tools, the FreeCAD window shows little about what the AI did or how to revert one step.
- **Rejected:** code-CAD with STEP import. It is easy for LLMs, but it loses the live, editable FreeCAD model that the "continue manually" requirement needs.
- **Our contribution:** a design-intent layer. It has parametric high-level tools, a requirement registry, transactional validation with rollback, a manual-edit diff and an in-FreeCAD activity panel. `research.md` mentions PartDesign + Spreadsheet as the plan. We changed that before the build (see the first decision below and [`docs/PLAN.md`](docs/PLAN.md) §12).

## Technical decisions

Full ADRs with alternatives and consequences: [`docs/decisions.md`](docs/decisions.md).

1. **Parametric `Part::FeaturePython` parts, not PartDesign trees.** Each AI part (plate, cylinder, box) is one object whose shape is rebuilt from named parameters on every recompute. Holes and fillets therefore never lose their edges (no topological-naming breakage), so "make it 8 mm thick" keeps everything else. The parameters are ordinary properties, so the user can edit them by hand. `validate()` explains impossible geometry precisely, for example `corner_radius 40 mm is too large: must be < 35 mm (half the plate width 70 mm)`.
2. **Design-intent requirement registry.** Constraints are small expressions over parameters and derived values, such as `hole_edge_clearance >= 4.5` or `wall_thickness >= 2`. They are stored in a hidden property on the part, so they persist in the `.FCStd` file and follow undo, redo and delete. A whitelisted AST evaluator checks them; `eval` is never used.
3. **Every mutation is a transaction with validation and rollback.** The steps are: pause check → parameter validation → `openTransaction` → operation → recompute → shape validity and non-zero volume → requirement check → commit or `abortTransaction`. A failed request leaves the model exactly as it was, and each AI action is exactly one FreeCAD undo step.
4. **Manual-edit diff.** After each AI action the addon takes a snapshot of every object (parameters, placement, bounding box, volume). The next AI call compares the live document with that snapshot. It reports `manual_changes` to the model and logs them in the panel as `manual_edit`.
5. **JSON lines over localhost TCP + token discovery file.** This is simpler than XML-RPC and has structured errors. It binds to `127.0.0.1` only. The random token in `%APPDATA%\FreeCAD\aibridge.json` stops other local processes or web pages from driving FreeCAD. The MCP server re-reads the token on reconnect, so restarting FreeCAD needs no client restart.
6. **All document work on the Qt main thread.** FreeCAD is not thread-safe. Socket threads only parse and authenticate, then queue the job. A 30 ms `QTimer` runs the queued jobs (at most 10 per tick, so the GUI stays responsive). The pattern is credited to neka-nat. The implementation is ours.
7. **Small high-level tool surface (22 tools), not ~150 low-level ones.** This saves tokens on every turn and gives fewer ways to fail. The tool descriptions carry the user's vocabulary. Tools are annotated as read-only, destructive or idempotent, so client approval UIs can ask for confirmation where it matters.
8. **`execute_code` exists but is off by default.** It is an escape hatch for requests the parametric tools cannot express. The user must enable it in the panel and confirm a warning. Even then, it runs inside a transaction and gets the same checks.

**How it was built (AI-assisted development, disclosed):** the author (integrator) wrote the plan, the RPC contract and the shared core (`protocol.py`, `registry.py`, `activity.py`). Three Claude Code sub-agents then built in parallel in separate git worktrees: (A) addon transport and GUI, (B) modeling ops, dispatcher and requirements, (C) the MCP server. The integrator merged their work, ran integration tests against the real FreeCAD and fixed the bugs listed under [Testing](#testing-and-verification). The author has reviewed and can explain all of the code.

## UI/UX decisions

<img src="docs/screenshots/panel-activity.png" alt="AI Activity panel: status pill, server controls, live activity list" width="320" align="right">

**In FreeCAD: the AI Activity dock panel.** The user sees what the AI does and keeps control:
- **Status pill:** `● Running on 127.0.0.1:9890`, `❚❚ Paused`, `○ Stopped`, `✗ Not running`. Below it: address, connected clients and time of the last request.
- **Live activity log**, newest first. Each entry shows a symbol, a colour and a word (`… Running`, `✓ Done`, `✗ Failed`, `⊘ Rejected`), so status never relies on colour alone. It also shows duration and a one-line summary such as `Plate: thickness 5 → 8`. Manual edits appear as their own entries.
- **Details pane:** shows the parameters, error code, message and hint of the selected entry.
- **User control:** *Undo last AI step*, *Pause AI* (requests are rejected with `AI_PAUSED` until resumed) and *Start/Stop server*. There are also toolbar buttons for start, stop, pause and the panel.
- **Code execution opt-in:** a red checkbox, a confirmation dialog and a persistent amber banner while it is on.
- **Requirements list:** each stored requirement shows ✓ or ✗ and its current value, e.g. `hole_edge_clearance=11.7 (needs >= 4.5)`.

**In the chat: what the AI is told, and therefore what it says.**
- Every tool returns a one-line human summary first, with old → new values and the action number, then the exact JSON. The model can explain the change in words and still reason on exact numbers.
- Errors are written for people. Each states what failed with numbers, gives a hint, says whether the change was rolled back, and gives the error code and action number:
  ```
  ✗ change would break 1 requirement(s): R1 'hole_edge_clearance >= 4.5': hole_edge_clearance=4.2 (needs >= 4.5)
  Hint: The change was rolled back. Adjust the request, or remove the requirement if the user agrees.
  Change was rolled back; the model is unchanged.
  (error code REQUIREMENT_VIOLATED, logged as action #14)
  ```
- The server instructions tell the model three things. It should read the state before editing and mention manual changes. It should ask about missing critical dimensions or **state the defaults it assumed**: in the NL session it explained "Ø6.6 mm, the clearance size for M6 screws". It should report old → new values.
- `get_view` returns a PNG screenshot as MCP image content, so the model and the user can confirm the result visually. The view waits for FreeCAD's camera animation to finish before capturing.
- If FreeCAD is not running, each tool returns a clear message with the install and start hint. There is no stack trace.

## Testing and verification

Details, coverage per file and bug history: [`docs/testing.md`](docs/testing.md).

| Layer | Command | Result |
|---|---|---|
| Addon + transport, headless in FreeCAD's own Python 3.11 | `scripts/run_tests.ps1` | **106 passed, 1 skipped.** The skip is by design: one test only runs when the dispatcher is absent. |
| MCP server against a fake TCP bridge | `scripts/run_tests.ps1` | **55 passed** |
| End-to-end: real FreeCAD GUI + real MCP server over stdio, scripted tool calls | `scripts/run_e2e.ps1` | **15/15 steps** as expected: [transcript](docs/e2e-transcript.md), [screenshots](docs/screenshots/) |
| Live natural-language session: Claude Code headless + real FreeCAD | `demo/nl_session.sh` | **8/8 turns correct**, ≈ $0.58 total: [transcript](docs/nl-session-claude-code.md) |

The integration runs found four bugs that the unit tests had missed. All four are fixed:

| Bug | Fix |
|---|---|
| Requirements stored in `doc.Meta` did not follow undo/redo | Moved to a hidden per-part property (`e1e5d38`) |
| A Ø40 tube was reported as 39.907 mm (mesh-based bounding box) | Exact `optimalBoundingBox` (`067226b`) |
| The top view was captured during the camera animation, and the model invented an export path | Wait for the camera, default export path next to the project, clearer tool description (`b87f396`) |
| The addon and transport test suites had conflicting `conftest` modules | Shared helpers module, one runner (`61dec03`) |

## External software, libraries and services

All code in `addon/` and `mcp_server/` (and `tests/`, `scripts/`, `demo/`) was written for this project. No third-party code was copied.

| Name | Version | Role | Own work vs external |
|---|---|---|---|
| FreeCAD | 1.1.4 | CAD application the addon runs inside | External (LGPL-2.1+) |
| OpenCASCADE | bundled with FreeCAD | Geometry kernel: solids, booleans, fillets, STEP/IGES/BREP export | External, used through FreeCAD's `Part` module |
| PySide6 / Qt | bundled with FreeCAD | AI Activity panel, `QTimer` main-thread dispatch | External, used through FreeCAD's `PySide` shim |
| FreeCAD embedded Python | 3.11.14 | Runs the addon and its tests | External |
| MCP Python SDK (`mcp`, `mcp-types`) | 2.3.0 | MCP server framework (`MCPServer`, formerly FastMCP) | External (MIT) |
| pydantic | 2.14.4 | Tool argument schemas (dependency of the SDK) | External (MIT) |
| Python | 3.13 | Runs the MCP server | External |
| uv | 0.13.6 | Environment and dependency management, launches the server | External |
| pytest | 9.2.0 | Test runner | External (MIT) |
| neka-nat/freecad-mcp | — | Inspiration only: addon + RPC + MCP split, GUI-thread queue + `QTimer` | External idea (MIT). No code copied. |
| Claude Desktop / Claude Code | current | MCP clients (chat UI) | External |
| Claude models (Anthropic) | — | Interpret the requests at runtime. Also used for AI-assisted development of this project (disclosed above). | External service |
| AI Bridge addon, MCP server, tests, scripts, docs | 0.1.0 | Everything in this repository | **Own work** |

## Limitations and incomplete functionality

- **Only three part types:** plate, cylinder/tube and box. Anything else needs `execute_code`, which is off by default.
- **Hole patterns are fixed:** 0, 2 (on the X axis) or 4 (one per corner) through-holes on plates. There are no arbitrary hole positions, counterbores or threads.
- **No PartDesign or sketch editing.** Sketch-based features (pads, pockets, patterns) are not exposed. The escape hatch is `execute_code`.
- **Requirements are per part only.** They are expressions over one part's parameters and derived values. Relations between parts (e.g. "tube centred on plate") are not supported.
- **STEP export writes one compound.** Part names are not kept as separate named solids in the STEP file.
- **Manual changes are detected at AI-call time.** The live document is compared with the last snapshot when the AI makes its next call. FreeCAD does not push changes live.
- **`undo` undoes the last FreeCAD step,** and this may be a manual edit, not the AI's. The button label says "AI step", but it uses FreeCAD's normal undo stack.
- **In the E2E test, the manual edits and the selection are simulated** through a test-only hook (`AIBRIDGE_TEST_HOOKS=1`) that changes the document like the Property editor would. The live NL session did not include manual edits. A real Property-editor edit uses the same snapshot diff (covered by `tests/addon/test_state_export.py`), but no recorded run shows one yet.
- **No chat inside FreeCAD.** The conversation happens in Claude Desktop or Claude Code. The panel shows actions, not chat.
- **Tested on Windows 11 only.** The paths for Linux and macOS exist in the code but were not tested.
- **The demo video is generated from captured frames, not a narrated screen recording.** It shows the real FreeCAD window after each tool call, but no human typing into Claude Desktop.

## Next steps

| Improvement | Estimate |
|---|---|
| Record a narrated live demo with Claude Desktop, following `demo/demo-script.md` | 1 h |
| More part kinds (bracket, flange, enclosure), then a generic "base + features" graph (holes at arbitrary positions, pockets, patterns) | 1–2 days |
| Sketch-based features via PartDesign, using rule-based edge selection to survive topological naming | 2–3 days |
| Requirements across parts (alignment, clearance) and assemblies | 2–3 days |
| Chat panel inside FreeCAD using the Anthropic API, with the same tools in-process | ~0.5–1 day |
| Live document observer (`App.DocumentObserver`) that pushes manual changes to the panel immediately | 0.5 day |
| `undo` that targets only AI steps (skips over interleaved manual edits) | 0.5 day |
| Named solids in STEP export (export via `Import.export` with the document objects) | 2 h |
| Linux/macOS testing and CI with headless FreeCAD | 1 day |
| Reuse as one of the three servers in Task 3 (`../03-multi-app-mcp`). `get_design_state` already works with no document open, for Task 2's "which project is open". | 2–4 h |
