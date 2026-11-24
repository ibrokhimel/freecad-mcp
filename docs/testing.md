# Testing and verification

## Strategy

The tests have three layers. Each layer runs where it is cheapest and still catches its own class of bug.

| Layer | Runs in | Catches | Needs |
|---|---|---|---|
| 1. Addon unit/integration (headless) | FreeCAD's own Python 3.11 (`.venv-fc`, FreeCAD importable, no GUI) | Geometry rules, transactions, rollback, requirements, manual-change diff, export, socket transport, threading | FreeCAD installed |
| 2. MCP server | Server's uv environment (Python 3.13) against a **fake bridge**: a threaded TCP server that speaks the JSON-lines contract | Tool surface vs contract, argument schemas, text the model sees, error formatting, reconnect/token handling, `--check` | Nothing but uv |
| 3a. End-to-end | Real FreeCAD 1.1.4 **GUI** + real MCP server over **stdio**. Scripted tool calls (`demo/e2e_demo.py`). | Main-thread dispatch in the real GUI, screenshots, selection, real files on disk, integration of all parts | FreeCAD GUI |
| 3b. Live NL session | Claude Code headless + real MCP server + real FreeCAD GUI. Only the user prompts are scripted. | Whether a real model picks the right tools, states assumptions and relays errors | Claude Code + Anthropic account |

## Commands

```powershell
# Layers 1 + 2. The first run creates .venv-fc from FreeCAD's bundled python and installs pytest.
.\scripts\run_tests.ps1

# Layer 1 or 2 alone
.\.venv-fc\Scripts\python.exe -m pytest tests/addon tests/transport -q
uv run --directory mcp_server pytest ../tests/mcp -q

# Layer 3a. Close FreeCAD first; the script starts a fresh GUI with the test hook enabled and closes it after.
.\scripts\install_addon.ps1      # once
.\scripts\run_e2e.ps1            # writes docs/e2e-transcript.md, docs/screenshots/e2e-*.png, demo/output/

# Layer 3b (Git Bash). FreeCAD running; MCP_CONFIG points to a JSON file with the "freecad" server entry.
MCP_CONFIG=freecad-mcp.json bash demo/nl_session.sh docs/nl-session-claude-code.md
```

## Results (2026-11-24, Windows 11 Pro, FreeCAD 1.1.4)

| Suite | Result |
|---|---|
| Addon + transport (`tests/addon`, `tests/transport`) | **106 passed, 1 skipped** |
| MCP server (`tests/mcp`) | **55 passed** |
| End-to-end GUI run | **15/15 steps as expected**: [`e2e-transcript.md`](e2e-transcript.md) |
| Live NL session | **8/8 turns correct**, ≈ $0.58 total model cost: [`nl-session-claude-code.md`](nl-session-claude-code.md) |

The one skip is intentional. `test_missing_ops_layer_reports_internal` checks the transport's behaviour when `aibridge.dispatcher` is not present. That is only true in an isolated transport checkout, so in the merged repo the test skips itself.

## What each suite covers

### `tests/addon/` (FreeCAD headless)
- **`test_parts.py`**: tests the `aibridge.parts` validation rules and shape building.
  - Defaults are valid for every kind. Plate, cylinder and box validation messages contain the exact numbers.
  - The suggested corner radius really fits around the holes.
  - Plate and tube volumes match the analytic formula.
  - `execute()` raises a readable `ValueError` on impossible geometry.
  - Features describe design intent (`base_plate`, `mounting_holes`, `rounded_corners`).
- **`test_ops.py`**: tests every operation through `dispatcher.dispatch`, the same entry point the RPC server uses.
  - Create plate, hollow cylinder, and box with fillet. Mutating responses carry `action_id`.
  - An invalid create leaves the document unchanged.
  - Thickness changes keep the holes and corners. Parts can be addressed by label. Holes can be moved closer.
  - Geometry failures roll back. `set_placement`, delete, undo and redo work.
  - Pause rejects mutations. `execute_code` is disabled by default and works when enabled.
  - Info on non-AI objects. Headless selection. Design state with and without a document. Default save path.
- **`test_requirements.py`**: tests the requirement registry and the safe AST evaluator.
  - Unsafe expressions are rejected: `__import__`, dunder attribute access, lists, lambdas, conditionals, strings, non-whitelisted functions.
  - A violating change rolls back. A requirement that is already false is rejected.
  - Unknown names list the available ones.
  - A failed change restores the requirements. Requirements persist across save and reopen.
  - Requirements follow undo, redo and delete.
- **`test_state_export.py`**: tests the manual-change diff and export.
  - A manual parameter change is reported. The diff resets after an AI action. Added and moved objects are reported.
  - Every export format writes a file. Default path and part subsets work. Export errors are reported.
  - The bounding box is exact after display tessellation.

### `tests/transport/` (FreeCAD headless, no Qt event loop)
- **`test_server.py`**: tests `aibridge.server`.
  - Request/response round trip with `id`. Token required. Error shapes for unknown methods and `BridgeError`. Exceptions become `INTERNAL`.
  - Malformed requests, null params, large messages. Oversized lines are rejected and the connection closed.
  - Discovery file: written and removed, another instance's file is kept, a new token on each start.
  - Concurrent clients are serialised. Client count is tracked.
  - Manual-pump mode runs on the pumping thread. A busy timeout skips the abandoned job. Stop fails pending jobs. Queue processing is not re-entrant.
  - A port already in use gives a clear message. Module-level start/stop API.
- **`test_view_headless.py`**: `get_view` is registered as GUI-only. Bad parameters are rejected before the GUI is touched. Headless mode returns `GUI_REQUIRED`.

### `tests/mcp/` (fake bridge)
- **`test_bridge_client.py`**: tests the bridge client.
  - The discovery file is read and the token sent. Env vars override it. Missing file falls back to defaults. `None` params are dropped. The connection is reused.
  - Error responses become `BridgeCallError`.
  - Reconnect after a FreeCAD restart with a new token. An `UNAUTHORIZED` response re-reads the token.
  - Unreachable FreeCAD gives an install hint. FreeCAD quitting is reported as unavailable.
  - Timeouts are not retried. File and render methods get a long timeout.
- **`test_server.py`**: tests the MCP server through an in-process MCP client.
  - Every contract method is a tool with the contract's parameters. Tool annotations are set. The plate description maps user vocabulary.
  - Summaries: create reports the action, `set_parameters` reports old → new, rotation shape, design state shows manual changes. `get_view` returns image content. Export summary.
  - Error texts: `GEOMETRY_FAILED` says "rolled back". Requirement violations list the violations. `INVALID_PARAMS` is not called rolled back. Paused gets a default hint. Unreachable FreeCAD is a tool error.
  - The schema rejects bad arguments before FreeCAD is called.
  - Resources and prompts. `--check` for OK and unreachable. Every tool round-trips.

### End-to-end (`demo/e2e_demo.py`, run by `scripts/run_e2e.ps1`)
The script connects to the real MCP server as an MCP client over stdio. It replays the brief's example requests as tool calls and asserts the outcomes. It writes the exact text the model would receive into [`e2e-transcript.md`](e2e-transcript.md).

The 15 steps:
1. Plate with 4 holes.
2. Add a requirement.
3. Round the corners.
4. Manual width change.
5. Thickness 8 mm; manual change detected.
6. Move the holes inward.
7. Change that violates the requirement: refused.
8. Holes through the edge: refused.
9. Oversized corner radius: refused.
10. Hollow tube.
11. User selects the tube.
12. Dimensions of the selection.
13. Edit, then undo.
14. Save + STEP + STL.
15. Full-window screenshot.

The manual steps (4, 11) use a **test-only hook**, `_simulate_user`. It is loaded only when FreeCAD starts with `AIBRIDGE_TEST_HOOKS=1`. It changes the document the way the Property editor or a 3D-view click would. It is registered as read-only on purpose, so the dispatcher does not take an "after AI" snapshot. The change then shows up as a genuine manual change on the next AI call.

Screenshots: [`e2e-01-step1-isometric.png`](screenshots/e2e-01-step1-isometric.png), [`e2e-02-step3-top.png`](screenshots/e2e-02-step3-top.png), [`e2e-03-step6-top.png`](screenshots/e2e-03-step6-top.png), [`e2e-04-step10-isometric.png`](screenshots/e2e-04-step10-isometric.png). Output files from this run are copied to [`../demo/samples/`](../demo/samples/).

### Live natural-language session (`demo/nl_session.sh`)
Eight of the brief's requests go to Claude Code in headless mode, one process per turn, resuming the same conversation. Only `mcp__freecad` tools are allowed. Checked by reading the transcript:
- The model chose the right tools.
- It stated its defaults: Ø6.6 mm M6 clearance holes, 8 mm inset, 5 mm corner radius, tube 40/20 × 30 mm.
- It reported old → new values.
- It declined the impossible 45 mm corner radius with the reason and options, and left the model unchanged.
- It exported STEP.

## Bugs found by integration testing (all fixed)

The unit suites passed while each of these bugs existed. They only appeared when the parts ran together in the real GUI or with a real model.

| # | Found by | Symptom | Root cause | Fix (commit) |
|---|---|---|---|---|
| 1 | Integration review of undo with requirements | After `undo`, the requirements list no longer matched the model | Requirements were stored in `doc.Meta`, which is not part of FreeCAD's undo transactions | Stored as JSON in a hidden `AIRequirements` property on the constrained part, so they follow undo, redo, delete and save (`e1e5d38`) |
| 2 | E2E run | A Ø40 tube was reported as 39.907 mm wide | `BoundBox` of a shape that has been tessellated for display follows the mesh, not the exact surface | Use `shape.optimalBoundingBox()`. Regression test `test_bbox_is_exact_after_display_tessellation` (`067226b`) |
| 3 | Live NL session | (a) A requested top view came back angled. (b) The model exported to its own working directory. | (a) FreeCAD animates camera changes, and the screenshot was taken mid-animation. (b) No sensible default path, and the tool description did not say to omit `path`. | Wait until the camera is stable before capturing. Default export path beside the saved `.FCStd` (else `~/Documents/FreeCAD-AI`). Tool description updated. (`b87f396`) |
| 4 | Running both FreeCAD-side suites in one pytest session | The two suites could not run together | The addon and transport suites were written in separate worktrees, and their `conftest.py` modules conflicted when collected together | Shared helpers moved to `tests/addon/addon_helpers.py`. A single runner, `scripts/run_tests.ps1` (`61dec03`) |

## Manual GUI checks

- **AI Activity panel** ([`screenshots/panel-activity.png`](screenshots/panel-activity.png)), checked during the E2E run:
  - The status pill shows `● Running on 127.0.0.1:9890` with client count and time of the last request.
  - Entries show symbol, status word, duration and summary.
  - The count of failed/rejected entries is correct (3 of 28).
  - Stop server and Pause AI are present. Code execution is off.
- **Whole FreeCAD window** ([`screenshots/e2e-freecad-window.png`](screenshots/e2e-freecad-window.png)):
  - The plate has rounded corners and 4 holes. The tube has a bore.
  - The selected Tube shows its `Parameters` group in the Property editor (`bore_diameter 20`, `diameter 40`, `height 60`).
  - The requirements list shows `R1 … OK — hole_edge_clearance=11.7 (needs >= 4.5)`.
  - The *Undo last AI step* button is visible.
- **Not covered by an automated or recorded run:**
  - The confirmation dialog for *Allow code execution*.
  - The *Pause AI* button clicked by hand. Pausing is covered at dispatcher level by `test_paused_rejects_mutations`.
  - A Property-editor edit typed by a person. The same diff path is covered by the test hook and by `test_state_export.py`.

## Final code review (2026-11-24)

After integration, a separate review agent read the whole codebase. 12 findings: each one was
checked by the integrator, 10 were fixed in commit `d50c807`, and 2 were rejected after testing them
against FreeCAD 1.1.4:

| Finding | Outcome |
|---|---|
| MCP client could resend a mutating request after a dropped connection (duplicate parts) | Fixed: only read-only calls are retried; reused connections are probed with `ping` first. Tests `test_mutating_call_is_never_sent_twice_when_connection_drops`, `test_mutating_call_after_freecad_restart_reconnects_before_sending` |
| Client timeout (30 s) shorter than the addon's queue wait (120 s) | Fixed: default 130 s |
| A failed rollback was reported as "model unchanged" | Fixed: error says the rollback failed and asks the AI to re-read the state |
| `delete_object` did not validate objects built on the deleted part | Fixed: dependents are validated; a broken result is rolled back |
| `save_document` turned `rev 2.5` into `rev 2.FCStd` (could overwrite) | Fixed for save and export; test `test_save_appends_suffix_instead_of_replacing` |
| Panel requirements refresh crashed with no document open | Fixed: `NO_DOCUMENT` |
| Full-document snapshot on every `ping` | Fixed: skipped for `ping` / `get_activity_log` |
| Overflow / deep nesting in requirement expressions escaped as `INTERNAL` | Fixed; test `test_pathological_expressions_give_clean_errors` |
| NaN / inf screenshot size | Fixed |
| Test hook ignored "Pause AI" | Fixed (hook stays env-gated and test-only) |
| Second `Plate` resolved to the first by label | Rejected: FreeCAD 1.1.4 makes labels unique (`Plate001`) |
| `undo` reported the oldest step names | Rejected: `UndoNames` is newest-first (checked) |

Known and accepted: `get_view` pumps Qt events while waiting for the camera animation, so a panel
button clicked during those ≤2 s runs mid-call. The server queue itself cannot re-enter.

The full suites and the E2E run were repeated after these fixes: 106 + 55 tests passed, E2E 15/15.

## Final smoke test (2026-11-25)

After the review fixes and the demo-video pipeline:

- `scripts/run_tests.ps1`: addon + transport **106 passed, 1 skipped**; MCP server **55 passed**.
- `scripts/run_e2e.ps1`: **15/15** steps against the real FreeCAD GUI; frames captured for `demo/video/demo.mp4`.
- `freecad-ai-mcp --check` against a freshly started FreeCAD: reachable, GUI, 1.1.4.
- Live single-turn session, Claude Code headless with **Sonnet**: "Create a hollow cylinder 30 mm
  diameter, 40 mm tall with a 12 mm bore in a new document called Smoke, show me a top view, save the
  project and export it as STL." The model called `new_document`, `create_cylinder`,
  `get_view(direction="top")`, `save_document()`, `export(format="stl")`. No path was invented:
  files went to the default `~/Documents/FreeCAD-AI/` (the fix from `b87f396`), and the top view showed
  the ring correctly (camera-animation fix).
