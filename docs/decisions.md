# Decision records

Short ADRs for the key decisions in Task 1. Dates are 2026-11-24 unless noted. See also [`PLAN.md`](PLAN.md) §11–12 and the contract in [`rpc-contract.md`](rpc-contract.md).

---

## ADR-1: Own addon + own MCP server, with neka-nat/freecad-mcp as the reference design

**Context.** The brief says that installing an existing integration and demoing its defaults is not enough. Existing servers ([`research.md`](research.md)) either expose generic objects and lean on LLM-written Python, or expose ~150 low-level tools. None of them tracks design intent or manual edits.

**Decision.** Write both halves ourselves: a FreeCAD addon (`addon/AIBridge`) and an MCP server (`mcp_server`). Reuse only the *architecture pattern* of neka-nat/freecad-mcp (MIT): an addon in FreeCAD, an RPC thread, a queue on the main thread, and a separate MCP process. Copy no code.

**Alternatives.**
- Fork neka-nat: fast, but its object-level API and XML-RPC would have to be replaced anyway.
- Extend ghbalf/freecad-ai: it has its own LLM loop rather than MCP, and it is LGPL.
- Code-CAD (CadQuery/build123d) + STEP import: loses the live, editable FreeCAD model.

**Consequences.** We own the operation layer, which is where our contribution lives. It costs more code and more tests. The server can be reused in Task 3.

---

## ADR-2: Parametric `Part::FeaturePython` parts instead of PartDesign bodies

**Context.** The plan first proposed PartDesign bodies driven by a Spreadsheet ([`PLAN.md`](PLAN.md) §5). Edits such as "increase thickness" or "round the corners" must keep holes and fillets. PartDesign fillets reference edges by generated names, and these can break after upstream changes (topological naming).

**Decision.** Each AI part is one `Part::FeaturePython` object (`aibridge.parts.AIPart`) with `AIKind` = `plate` | `cylinder` | `box`. Named parameters (`length`, `thickness`, `hole_inset`, `corner_radius`, `bore_diameter`, …) are normal properties in a "Parameters" group. `execute()` rebuilds the whole solid from those parameters on every recompute. Before anything is applied, `validate(kind, params)` returns readable problems.

**Alternatives.**
- PartDesign + Spreadsheet: more native tree, but topological-naming risk and much more code per feature.
- Generic `Part::Box` + booleans: no notion of "holes" or "corners".
- Raw `execute_code`: no structure to preserve.

**Consequences.**
- Edits never lose features, and impossible geometry gets precise messages (`corner_radius 40 mm is too large: must be < 35 mm …`).
- The user can edit the same parameters by hand in the Property editor.
- Derived values (`hole_edge_clearance`, `wall_thickness`, …) are easy to compute.
- Cost: only three part types, fixed hole patterns (0/2/4), and a less "native" model tree. New kinds need code.

---

## ADR-3: Design-intent requirement registry with a safe AST evaluator

**Context.** The brief asks the system to "understand and preserve relevant design requirements". After "move the holes", nothing in FreeCAD checks that they still keep enough material to the edge.

**Decision.** Requirements are boolean expressions over one part's parameters and derived values, for example `hole_edge_clearance >= 4.5`.
- **Storage:** JSON in a hidden `AIRequirements` property on that part. Added by `add_requirement`, checked after every mutating call.
- **Evaluation:** an `ast` whitelist that allows only names, numbers, arithmetic, comparisons, `and`/`or`/`not` and `min`/`max`/`abs`. `eval` is never used.
- **Effect:** a change that would violate a requirement is rolled back with `REQUIREMENT_VIOLATED` and the failing values. Adding a requirement that is already false is rejected.

**Alternatives.**
- Store the requirements only in the chat or the model's memory: lost between sessions, and not enforced.
- FreeCAD expressions or a Spreadsheet: can drive values but cannot veto a change.
- `eval` with a restricted namespace: not safe.
- Store them in `doc.Meta`: this was the first implementation, and it was not covered by undo/redo. It was replaced in `e1e5d38`.

**Consequences.** Requirements persist in the `.FCStd` file and follow undo, redo and delete. They are visible in the panel. The scope is one part, so relations between parts cannot be expressed yet.

---

## ADR-4: Every mutation is one transaction, with validation and rollback

**Context.** LLM requests are often out of range. A half-applied change, or an invalid solid left in the document, would break later turns and the user's trust.

**Decision.** The dispatcher sends every mutating method through one pipeline:
1. Reject if paused.
2. Validate the parameters (`INVALID_PARAMS`, before the model is touched).
3. `openTransaction`.
4. Run the operation.
5. Recompute.
6. Check each touched object: valid, non-null, non-zero-volume shape (`GEOMETRY_FAILED`).
7. Check the requirements (`REQUIREMENT_VIOLATED`).
8. `commitTransaction`, or `abortTransaction` + recompute.
9. Take a snapshot and write an activity log entry.

**Alternatives.**
- Check after the fact and ask the model to fix the model: leaves broken states visible and costs extra turns.
- Undo-based cleanup: interacts badly with the user's own undo history.

**Consequences.**
- A failed request leaves the document exactly as before.
- Each successful AI action is exactly one FreeCAD undo step, and the error text can say "rolled back" truthfully.
- `save_document`, `export`, `undo` and `redo` are logged but do not open their own transaction.

---

## ADR-5: Manual-edit detection by snapshot diff at AI-call time

**Context.** The user may edit by hand between AI turns. Without detection, the AI works from stale assumptions and may silently revert the user's work.

**Decision.** After each AI action the addon takes a snapshot of every object: label, kind, parameters, placement, bounding box and volume. Before the next AI call, it compares the live document with that snapshot. Differences are returned as `manual_changes` (e.g. `Plate.width changed 60 → 70`), logged once in the panel as `manual_edit` (source `manual`), and highlighted in the `get_design_state` text with the instruction to build on them.

**Alternatives.**
- A live `DocumentObserver` that pushes changes: more immediate, but MCP over stdio has no good channel to push changes into the chat, and it adds threading complexity.
- Compare against the saved file: wrong whenever the user has not saved.

**Consequences.** Simple and robust. Changes are reported when the AI next acts, not when they happen. Shape changes are only reported when no parameter or placement change already explains them.

---

## ADR-6: JSON lines over localhost TCP with a token discovery file; all work on the Qt main thread

**Context.** FreeCAD embeds its own Python 3.11, and the MCP client launches the MCP server as a separate process, so the two need IPC. FreeCAD's document and GUI APIs are not thread-safe. Any local process or web page could try to reach a listening port.

**Decision.**
- **Transport:** one JSON object per line over TCP, bound to `127.0.0.1:9890` (`AIBRIDGE_PORT` to change).
- **Discovery and auth:** on start the addon writes `%APPDATA%\FreeCAD\aibridge.json` with host, port and a fresh random token. Every request must carry the token, compared with `hmac.compare_digest`. The MCP client re-reads the file on reconnect.
- **Threading:** socket threads only parse and authenticate. They put a job on a `queue.Queue` and wait. A `QTimer` on the Qt main thread runs up to 10 jobs every 30 ms.
- **Timeouts:** jobs that time out are abandoned safely if they have not started yet.

**Alternatives.**
- XML-RPC (neka-nat): no structured errors, verbose.
- HTTP + JSON: more machinery for no gain.
- Named pipes: Windows-specific.
- Running the MCP server inside FreeCAD: ties the server to FreeCAD's Python and blocks a stdio launch by the client.

**Consequences.**
- The protocol is easy to test with a fake bridge ([`testing.md`](testing.md)).
- Restarting FreeCAD needs no client restart.
- The GUI stays responsive and FreeCAD calls stay safe.
- One extra hop (MCP to TCP), which is negligible locally.

---

## ADR-7: Small high-level tool surface; good text over raw JSON

**Context.** Every tool schema costs tokens on every turn. Many low-level tools invite long, fragile call chains (sketch by sketch, constraint by constraint), and that is where natural-language edits break.

**Decision.**
- **22 tools**, one per contract method: reads (`get_design_state`, `get_object_info`, `get_selection`, `get_view`, …), part creators, `set_parameters`, `set_placement`, requirements, undo/redo, save/export and `execute_code`. There are also 2 resources and 2 prompts.
- **Descriptions** carry the user's vocabulary ("round the corners" → `corner_radius`, "move holes closer to the center" → larger `hole_inset`).
- **Results:** every result starts with a one-line human summary (old → new, action id), followed by the full JSON.
- **Errors:** MCP tool errors with message, hint, rollback status and code.
- **Annotations:** tools are marked read-only, destructive or idempotent for client approval UIs.

**Alternatives.**
- Mirror FreeCAD's API (~150 tools, as in the spkane server).
- One `execute_code` tool.

**Consequences.**
- Better tool choice and fewer turns in the live session: 1–8 agent turns per request (see the transcript).
- Requests outside the three part types cannot be served without the escape hatch.

---

## ADR-8: `execute_code` exists but is off by default, behind a confirmed opt-in

**Context.** Some requests will always fall outside the parametric tools. Arbitrary Python inside FreeCAD can read and write any file the user's account can reach.

**Decision.** Keep `execute_code`, but return `CODE_EXECUTION_DISABLED` unless the user ticks **Allow code execution** in the AI Activity panel. Ticking it shows a warning dialog that the user must confirm. While it is on, a persistent amber banner is shown. Code that does run goes through the same transaction, validation and requirement checks as any other change, and it is logged in the panel.

**Alternatives.**
- Leave it out completely: users get no way past the tool limits.
- Enable it by default, as several existing servers do: unsafe, and it makes the model skip the parametric tools.

**Consequences.** Safe default, with the user in control. The server instructions tell the model to prefer parametric tools.

---

## ADR-9: Chat lives in Claude Desktop / Claude Code; FreeCAD gets an activity panel, not a chat

**Context.** The brief asks for a clean interface for talking to the AI and for inspecting results inside FreeCAD. A chat inside FreeCAD needs an API key, a provider layer and about half a day more.

**Decision.** Use existing MCP clients for the conversation. Inside FreeCAD, add the **AI Activity** dock panel with:
- a status pill;
- a live log with symbol + colour + word;
- details of each action;
- the requirements list;
- Undo, Pause AI, Start/Stop server and the code-execution opt-in.

**Alternatives.**
- Chat panel inside FreeCAD (ghbalf/freecad-ai does this).
- No FreeCAD-side UI at all, as in most MCP servers.

**Consequences.**
- No secrets to manage.
- Any MCP client works, and the same server serves Task 3.
- The user works in two windows. A chat panel inside FreeCAD is listed as a next step.
