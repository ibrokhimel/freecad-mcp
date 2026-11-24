"""MCP server "freecad": one tool per AI Bridge contract method (docs/rpc-contract.md), over stdio.

Design notes (WHY):
- Tools are thin: validation, transactions, rollback and requirement checks happen inside FreeCAD
  (the addon's dispatcher). This server only translates MCP <-> JSON-lines and writes good text.
- Every tool returns a short human summary first, then the full result as JSON (and as
  ``structuredContent``), so the model can explain what changed and still reason on exact numbers.
- Errors become MCP tool errors (``isError: true``) with "✗ message / Hint / rolled back" text, which
  the model can relay verbatim to the user.
- Tool descriptions carry the vocabulary mapping ("round the corners" -> corner_radius, ...), because
  that is where the model looks when choosing a tool.
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError
from mcp_types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from pydantic import BaseModel, Field

from . import __version__
from .bridge_client import BridgeCallError, BridgeClient, BridgeUnavailable
from .formatting import error_text, summarize, unavailable_text

# --------------------------------------------------------------------------------------------
# Annotations (hints for clients: what may run without asking, what needs confirmation)
# --------------------------------------------------------------------------------------------
READ_ONLY = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)
CREATE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
EDIT = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)
WRITE_FILE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)

INSTRUCTIONS = """\
Tools for designing parts in a live FreeCAD session (all lengths in millimetres).
Workflow:
1. Before modifying an existing design, call get_design_state: the user may have edited the model by
   hand. If it reports manual_changes, tell the user what you noticed and build on their edits.
2. Prefer the parametric tools (create_plate / create_cylinder / create_box, then set_parameters) so
   later edits keep holes, fillets and requirements intact. execute_code is a disabled-by-default
   escape hatch.
3. When the user states a constraint ("holes at least 5 mm from the edge", "wall ≥ 2 mm"), store it with
   add_requirement; later changes that break it are rolled back automatically.
4. If a critical dimension is missing, ask, or state clearly which default you assumed.
5. After creating or changing geometry, call get_view when a visual check helps, and report what changed
   (old → new values). Every change is one undo step: undo() reverts it.
6. If a tool returns ✗, relay the message and hint to the user; a rolled-back change left the model as it was.
"""

PositionMM = Annotated[
    list[float] | None,
    Field(
        description="Placement of the part's origin corner/base as [x, y, z] in mm. Omit for the origin [0, 0, 0].",
        min_length=3,
        max_length=3,
    ),
]
PartName = Annotated[
    str,
    Field(description="Part to act on: object Name (e.g. 'Plate') or Label as shown in get_design_state."),
]


class Rotation(BaseModel):
    """Rotation of a part about an axis through its placement origin."""

    axis: list[float] = Field(default=[0.0, 0.0, 1.0], min_length=3, max_length=3,
                              description="Rotation axis [x, y, z]; [0, 0, 1] = about vertical Z.")
    angle_deg: float = Field(description="Rotation angle in degrees (counter-clockwise about the axis).")


def _error_result(text: str, error: dict[str, Any]) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)],
                          structured_content={"ok": False, "error": error}, is_error=True)


def build_server(client: BridgeClient | None = None) -> MCPServer:
    """Create the MCP server. ``client`` is injectable so tests can point it at a fake bridge."""
    bridge = client or BridgeClient()
    mcp = MCPServer(name="freecad", title="FreeCAD AI Bridge", version=__version__, instructions=INSTRUCTIONS)

    def rpc(method: str, params: dict[str, Any] | None = None) -> tuple[Any, int | None] | CallToolResult:
        """Call the addon. Failures come back as an ``isError`` CallToolResult (not a raised ToolError,
        because the SDK would prefix our carefully worded text with "Error executing tool …")."""
        try:
            resp = bridge.call(method, params or {})
        except BridgeUnavailable as exc:
            return _error_result(unavailable_text(exc.message, exc.hint),
                                 {"code": "FREECAD_UNREACHABLE", "message": exc.message, "hint": exc.hint})
        except BridgeCallError as exc:
            error = {"code": exc.code, "message": exc.message, "hint": exc.hint, "details": exc.details}
            if exc.action_id is not None:
                error["action_id"] = exc.action_id
            return _error_result(error_text(exc), error)
        return resp.result, resp.action_id

    def run(method: str, params: dict[str, Any] | None = None) -> CallToolResult:
        answer = rpc(method, params)
        if isinstance(answer, CallToolResult):
            return answer
        result, action_id = answer
        payload = result if isinstance(result, dict) else {"result": result}
        if action_id is not None:
            payload = {**payload, "action_id": action_id}
        return CallToolResult(
            content=[
                TextContent(type="text", text=summarize(method, result, action_id)),
                TextContent(type="text", text=json.dumps(payload, ensure_ascii=False, separators=(",", ":"))),
            ],
            structured_content=payload,
        )

    def tool(annotations: ToolAnnotations, title: str):
        return mcp.tool(annotations=annotations.model_copy(update={"title": title}), structured_output=False)

    # ---------------------------------------------------------------------------- read-only
    @tool(READ_ONLY, "Check FreeCAD connection")
    def ping() -> CallToolResult:
        """Check that FreeCAD with the AI Bridge addon is reachable. Returns the FreeCAD version, whether the
        GUI is running, the active document, whether the user paused AI actions, and whether execute_code
        is enabled. Use it when other tools report connection problems."""
        return run("ping")

    @tool(READ_ONLY, "Get design state")
    def get_design_state() -> CallToolResult:
        """Read the whole open design: document (name, file, unsaved?), every AI part with its parameters,
        derived values (bbox, volume, hole_edge_clearance, hole_spacing_x/y, wall_thickness…) and
        features, other objects, the user's current selection, stored requirements with pass/fail, and
        manual_changes = edits the user made by hand in FreeCAD since the last AI action.
        ALWAYS call this before modifying a design (the user may have changed it manually) and mention
        any manual_changes to the user. Also use it for "which project is open?"."""
        return run("get_design_state")

    @tool(READ_ONLY, "Get object info")
    def get_object_info(part: PartName) -> CallToolResult:
        """Dimensions and details of one object: bounding box (x/y/z size in mm), volume (mm³), surface
        area, placement, parameters, features and requirement status. Works for non-AI objects too.
        For "the currently selected object", call get_selection first to learn its name."""
        return run("get_object_info", {"part": part})

    @tool(READ_ONLY, "Get selection")
    def get_selection() -> CallToolResult:
        """What the user has selected in the FreeCAD 3D view or tree right now (objects, sub-elements like
        'Face3', bounding boxes). Use for "this", "the selected object/face". Empty if nothing is selected
        (then ask the user to click it) or if FreeCAD runs headless."""
        return run("get_selection")

    @tool(READ_ONLY, "List requirements")
    def list_requirements(
        part: Annotated[str | None, Field(description="Only this part's requirements. Omit for all.")] = None,
    ) -> CallToolResult:
        """List stored design requirements (id, part, expression, description, currently ok?)."""
        return run("list_requirements", {"part": part})

    @tool(READ_ONLY, "Check requirements")
    def check_requirements(
        part: Annotated[str | None, Field(description="Only check this part. Omit to check all parts.")] = None,
    ) -> CallToolResult:
        """Re-evaluate stored requirements against the current geometry, e.g. after manual edits. Returns
        all_ok and each requirement's value summary such as 'hole_edge_clearance=4.7 (needs >= 5)'."""
        return run("check_requirements", {"part": part})

    @tool(READ_ONLY, "Screenshot the 3D view")
    def get_view(
        direction: Annotated[
            Literal["isometric", "front", "top", "right", "left", "back", "bottom"],
            Field(description="Camera direction."),
        ] = "isometric",
        width: Annotated[int, Field(ge=64, le=4096, description="Image width in pixels.")] = 800,
        height: Annotated[int, Field(ge=64, le=4096, description="Image height in pixels.")] = 600,
        fit: Annotated[bool, Field(description="Zoom to fit all objects before capturing.")] = True,
    ) -> CallToolResult:
        """Capture a PNG screenshot of FreeCAD's 3D view, to visually confirm a design after creating or
        changing it, or to show the user the result. Needs the FreeCAD GUI."""
        answer = rpc("get_view", {"direction": direction, "width": width, "height": height, "fit": fit})
        if isinstance(answer, CallToolResult):
            return answer
        result = answer[0] or {}
        png = result.get("png_base64") or ""
        if not png:
            return _error_result("✗ FreeCAD returned an empty screenshot.\nHint: Make sure a 3D view is open in FreeCAD.",
                                 {"code": "EMPTY_IMAGE", "message": "empty screenshot"})
        w, h = result.get("width", width), result.get("height", height)
        return CallToolResult(
            content=[
                ImageContent(type="image", data=png, mime_type="image/png"),
                TextContent(type="text", text=f"{direction.capitalize()} view of the FreeCAD model, {w}×{h} px."),
            ],
            structured_content={"direction": direction, "width": w, "height": h},
        )

    @tool(READ_ONLY, "Get activity log")
    def get_activity_log(
        limit: Annotated[int, Field(ge=1, le=200, description="Number of most recent entries.")] = 20,
    ) -> CallToolResult:
        """Recent actions shown in FreeCAD's AI Activity panel (AI and manual), with status ok/error/
        rejected, a summary and the action id. Use to explain history or to decide how many steps to undo."""
        return run("get_activity_log", {"limit": limit})

    # ---------------------------------------------------------------------------- create
    @tool(CREATE, "New document")
    def new_document(
        name: Annotated[str, Field(description="Document name (letters, digits, underscores).")] = "Design",
    ) -> CallToolResult:
        """Create a new empty FreeCAD document and make it active. Only when the user wants a new/separate
        project; to add a part to the current design, call a create_* tool directly."""
        return run("new_document", {"name": name})

    @tool(CREATE, "Create plate")
    def create_plate(
        length: Annotated[float, Field(gt=0, description="Size along X in mm.")],
        width: Annotated[float, Field(gt=0, description="Size along Y in mm.")],
        thickness: Annotated[float, Field(gt=0, description="Size along Z in mm.")],
        hole_count: Annotated[
            Literal[0, 2, 4],
            Field(description="Through holes: 0 none, 2 (one at each end along X), 4 (one near each corner)."),
        ] = 0,
        hole_diameter: Annotated[
            float, Field(gt=0, description="Hole diameter in mm. 6.6 = clearance hole for M6 screws; M5→5.5, M4→4.5, M3→3.4.")
        ] = 6.6,
        hole_inset: Annotated[
            float,
            Field(gt=0, description="Distance from the plate edge to each hole CENTRE in mm. Larger = holes closer "
                                    "to the centre of the plate."),
        ] = 8.0,
        corner_radius: Annotated[
            float, Field(ge=0, description="Radius in mm rounding the 4 vertical corner edges. 0 = sharp corners.")
        ] = 0.0,
        name: Annotated[str, Field(description="Object name for the new part.")] = "Plate",
        position: PositionMM = None,
    ) -> CallToolResult:
        """Create a parametric rectangular plate (length × width × thickness mm), optionally with mounting
        holes and rounded corners, e.g. "a 100 × 60 × 5 mm plate with four mounting holes" ->
        length=100, width=60, thickness=5, hole_count=4. The plate's parameters stay editable: later
        requests such as "round the corners", "make it 8 mm thick" or "move the holes closer to the
        centre" are done with set_parameters on this part, not by creating a new one. If the user gives
        no hole size or position, state the defaults you used (Ø6.6 mm, 8 mm from the edges)."""
        return run("create_plate", {
            "length": length, "width": width, "thickness": thickness, "hole_count": hole_count,
            "hole_diameter": hole_diameter, "hole_inset": hole_inset, "corner_radius": corner_radius,
            "name": name, "position": position,
        })

    @tool(CREATE, "Create cylinder or tube")
    def create_cylinder(
        diameter: Annotated[float, Field(gt=0, description="Outer diameter in mm.")],
        height: Annotated[float, Field(gt=0, description="Height along Z in mm.")],
        bore_diameter: Annotated[
            float, Field(ge=0, description="Diameter of a through hole along the axis in mm; 0 = solid. Must be "
                                           "smaller than diameter (wall thickness = (diameter - bore)/2).")
        ] = 0.0,
        edge_fillet: Annotated[float, Field(ge=0, description="Radius rounding the top and bottom outer edges, mm.")] = 0.0,
        name: Annotated[str, Field(description="Object name for the new part.")] = "Cylinder",
        position: PositionMM = None,
    ) -> CallToolResult:
        """Create a parametric cylinder standing on the XY plane: solid rod/disc, or hollow tube/ring/
        bushing when bore_diameter > 0 ("cylinder with a hollow center"). If the user does not give the
        hole size, pick a sensible bore and say which wall thickness that leaves. Edit later with
        set_parameters (diameter, height, bore_diameter, edge_fillet). position is the centre of the
        bottom face (plates and boxes use their min corner instead), so to place a tube next to a
        100 mm plate at the origin use e.g. position [100 + gap + diameter/2, width/2, 0]."""
        return run("create_cylinder", {
            "diameter": diameter, "height": height, "bore_diameter": bore_diameter,
            "edge_fillet": edge_fillet, "name": name, "position": position,
        })

    @tool(CREATE, "Create box")
    def create_box(
        length: Annotated[float, Field(gt=0, description="Size along X in mm.")],
        width: Annotated[float, Field(gt=0, description="Size along Y in mm.")],
        height: Annotated[float, Field(gt=0, description="Size along Z in mm.")],
        edge_fillet: Annotated[float, Field(ge=0, description="Radius rounding all edges in mm; 0 = sharp.")] = 0.0,
        name: Annotated[str, Field(description="Object name for the new part.")] = "Box",
        position: PositionMM = None,
    ) -> CallToolResult:
        """Create a parametric solid box/block (no holes). For thin flat parts with mounting holes use
        create_plate instead. Edit later with set_parameters (length, width, height, edge_fillet)."""
        return run("create_box", {
            "length": length, "width": width, "height": height,
            "edge_fillet": edge_fillet, "name": name, "position": position,
        })

    # ---------------------------------------------------------------------------- edit
    @tool(EDIT, "Change part parameters")
    def set_parameters(
        part: PartName,
        values: Annotated[
            dict[str, float],
            Field(description="Parameter name -> new value (mm, or a count for hole_count). Only the given "
                              "parameters change; everything else is preserved."),
        ],
    ) -> CallToolResult:
        """Change dimensions of an existing AI part; FreeCAD rebuilds it and keeps all other features.
        Parameter names by kind:
          plate:    length, width, thickness, hole_count (0|2|4), hole_diameter, hole_inset, corner_radius
          cylinder: diameter, height, bore_diameter (0 = solid), edge_fillet
          box:      length, width, height, edge_fillet
        Mapping of common requests: "round the corners" -> corner_radius (e.g. 5); "thicker/thickness N" ->
        thickness; "move the holes closer to the centre" -> INCREASE hole_inset (edge-to-hole-centre
        distance), "towards the edges" -> decrease it; "bigger holes" -> hole_diameter; "hollow it out" ->
        bore_diameter. If the user gives no amount (e.g. "closer"), ask or state the value you chose.
        Call get_design_state first. If the change is impossible or breaks a stored requirement, it is
        rolled back and the error explains why. Result lists changed values as old → new."""
        return run("set_parameters", {"part": part, "values": values})

    @tool(EDIT, "Move or rotate part")
    def set_placement(
        part: PartName,
        position: Annotated[
            list[float] | None,
            Field(description="New absolute position [x, y, z] in mm. Omit to keep the position.", min_length=3, max_length=3),
        ] = None,
        rotation: Annotated[
            Rotation | None, Field(description="New absolute rotation. Omit to keep the rotation.")
        ] = None,
    ) -> CallToolResult:
        """Move and/or rotate a whole part (absolute values, not relative). Does not change its shape; to
        move features inside a part (e.g. holes) use set_parameters."""
        return run("set_placement", {
            "part": part, "position": position,
            "rotation": rotation.model_dump() if rotation else None,
        })

    @tool(DESTRUCTIVE, "Delete object")
    def delete_object(part: PartName) -> CallToolResult:
        """Delete an object from the document. Confirm with the user first unless they clearly asked for
        it. Reversible with undo()."""
        return run("delete_object", {"part": part})

    @tool(EDIT, "Add design requirement")
    def add_requirement(
        part: PartName,
        expr: Annotated[
            str,
            Field(description="Condition that must stay true, using parameter/derived names, numbers, + - * / ( ), "
                              "< <= > >= == !=, and/or/not, min/max/abs. Examples: 'hole_edge_clearance >= 5', "
                              "'wall_thickness >= 2', 'hole_count == 4', 'thickness <= 10'."),
        ],
        description: Annotated[
            str | None, Field(description="The user's wording of the requirement, shown in FreeCAD.")
        ] = None,
    ) -> CallToolResult:
        """Store a design requirement the user stated, so it is preserved: every later change (AI or the
        checks after manual edits) is validated against it, and AI changes that violate it are rolled
        back. Rejected if the design already violates it. Derived names: bbox_x, bbox_y, bbox_z, volume,
        hole_count, hole_edge_clearance (= hole_inset - hole_diameter/2), hole_spacing_x, hole_spacing_y,
        wall_thickness (cylinder)."""
        return run("add_requirement", {"part": part, "expr": expr, "description": description})

    @tool(DESTRUCTIVE, "Remove design requirement")
    def remove_requirement(
        id: Annotated[str, Field(description="Requirement id, e.g. 'R1' (see list_requirements).")],
    ) -> CallToolResult:
        """Delete a stored requirement, only when the user explicitly drops that constraint."""
        return run("remove_requirement", {"id": id})

    @tool(DESTRUCTIVE, "Undo")
    def undo(
        steps: Annotated[int, Field(ge=1, le=50, description="Number of undo steps (one per AI action).")] = 1,
    ) -> CallToolResult:
        """Undo the last change(s) in FreeCAD, exactly like Ctrl+Z (also undoes the user's manual edits
        if they were last). Use get_activity_log to see what will be undone."""
        return run("undo", {"steps": steps})

    @tool(CREATE, "Redo")  # not idempotent: each call re-applies one more step
    def redo(
        steps: Annotated[int, Field(ge=1, le=50, description="Number of redo steps.")] = 1,
    ) -> CallToolResult:
        """Re-apply change(s) previously reverted with undo() (like Ctrl+Y), e.g. when the user says "bring it
        back". Only possible right after undo, before any new change."""
        return run("redo", {"steps": steps})

    # ---------------------------------------------------------------------------- files
    @tool(WRITE_FILE, "Save document")
    def save_document(
        path: Annotated[
            str | None,
            Field(description="Absolute .FCStd path. Omit to save to the current file, or for a new document to "
                              "~/Documents/FreeCAD-AI/<label>.FCStd."),
        ] = None,
    ) -> CallToolResult:
        """Save the FreeCAD document (.FCStd, keeps parameters and requirements for later editing).
        Overwrites the file at path if it exists."""
        return run("save_document", {"path": path})

    @tool(WRITE_FILE, "Export design")
    def export(
        format: Annotated[
            Literal["step", "stl", "obj", "iges", "brep"],
            Field(description="step = CAD exchange (default choice); stl/obj = 3D printing/meshes; iges; brep."),
        ] = "step",
        path: Annotated[
            str | None, Field(description="Absolute output file path or folder. Omit unless the user names a location: the default is next to the saved .FCStd, else ~/Documents/FreeCAD-AI. Never invent a path from your own working directory.")
        ] = None,
        parts: Annotated[
            list[str] | None, Field(description="Names of parts to export. Omit to export all parts.")
        ] = None,
    ) -> CallToolResult:
        """Export the design to a neutral file, e.g. "export the completed design" -> format='step' (or 'stl'
        if they mention 3D printing). Returns the written path and file size; tell the user the path."""
        return run("export", {"format": format, "path": path, "parts": parts})

    @tool(DESTRUCTIVE, "Run FreeCAD Python (escape hatch)")
    def execute_code(
        code: Annotated[str, Field(description="Python code executed inside FreeCAD (FreeCAD, Part, App available).")],
    ) -> CallToolResult:
        """Run arbitrary Python inside FreeCAD. LAST RESORT for things the parametric tools cannot do; it is
        disabled by default (the user enables it in the AI Activity panel) and every run is logged. Tell
        the user what the code will do before calling it."""
        return run("execute_code", {"code": code})

    # ---------------------------------------------------------------------------- resources
    def resource_json(method: str, params: dict | None = None) -> str:
        try:
            return json.dumps(bridge.call(method, params or {}).result, ensure_ascii=False, indent=2)
        except BridgeUnavailable as exc:
            raise ResourceError(unavailable_text(exc.message, exc.hint)) from exc
        except BridgeCallError as exc:
            raise ResourceError(error_text(exc)) from exc

    @mcp.resource("freecad://design-state", name="design-state", title="Current FreeCAD design",
                  description="Live JSON snapshot of the open document (same as get_design_state).",
                  mime_type="application/json")
    def design_state_resource() -> str:
        return resource_json("get_design_state")

    @mcp.resource("freecad://activity-log", name="activity-log", title="AI activity log",
                  description="Last 50 actions recorded by the FreeCAD AI Activity panel (JSON).",
                  mime_type="application/json")
    def activity_log_resource() -> str:
        return resource_json("get_activity_log", {"limit": 50})

    # ---------------------------------------------------------------------------- prompts
    @mcp.prompt(name="design_assistant", title="FreeCAD design assistant",
                description="Guidance for designing and modifying parts in FreeCAD safely.")
    def design_assistant() -> str:
        return DESIGN_ASSISTANT_PROMPT

    @mcp.prompt(name="new_part", title="Design a new part",
                description="Start a new part from a plain-language description.")
    def new_part(
        description: Annotated[str, Field(description="What to design, e.g. 'a 100 × 60 × 5 mm plate with four holes'.")],
    ) -> str:
        return (
            f"{DESIGN_ASSISTANT_PROMPT}\n\nThe user wants this part:\n\"{description}\"\n\n"
            "Pick the matching create_* tool, list the dimensions you will use (marking any assumed defaults), "
            "create it, store any stated constraints with add_requirement, then call get_view and summarise "
            "the result with its key dimensions."
        )

    return mcp


DESIGN_ASSISTANT_PROMPT = """\
You are a CAD assistant driving a live FreeCAD session through the `freecad` tools. All lengths are mm.

1. Read before you write. Call get_design_state at the start and before every modification. If it lists
   manual_changes, tell the user what they changed by hand ("I see you changed thickness 5 → 6 mm") and keep it.
2. Don't guess critical dimensions. If size is missing, ask a short question — or, for minor details (hole
   size, fillet radius), choose a sensible default and say so explicitly ("assumed Ø6.6 mm M6 clearance holes").
3. Edit, don't rebuild. Change existing parts with set_parameters so holes, fillets and placement are kept.
   "Round the corners" = corner_radius, "thicker" = thickness, "holes closer to the centre" = larger hole_inset.
4. Preserve requirements. When the user states a constraint (minimum edge distance, wall thickness, hole count,
   maximum size), store it with add_requirement and mention that it is now enforced.
5. Report clearly. After each change say what changed (old → new), the resulting key dimensions, and that it can
   be undone. Use get_view to check the shape visually when it helps.
6. On ✗ errors, explain the message and hint in plain words and propose a fix; rolled-back changes left the
   model unchanged. If AI is paused in FreeCAD, stop and tell the user.
7. Saving/exporting writes files: tell the user the full path afterwards.
"""


def check(client: BridgeClient | None = None) -> int:
    """`freecad-ai-mcp --check`: friendly connection status for setup docs; exit 1 if unreachable."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles default to cp1252
        except (AttributeError, ValueError):
            pass
    bridge = client or BridgeClient()
    d = bridge.discovery
    try:
        info = bridge.call("ping", timeout=5).result or {}
    except BridgeUnavailable as exc:
        print(unavailable_text(exc.message, exc.hint), file=sys.stderr)
        path = bridge.discovery_file
        found = "found" if path.exists() else "not found: FreeCAD has not started the bridge yet"
        print(f"  Discovery file: {path} ({found})", file=sys.stderr)
        print(f"  Tried:          {d.host}:{d.port} (settings from {d.source})", file=sys.stderr)
        return 1
    except BridgeCallError as exc:
        print(error_text(exc), file=sys.stderr)
        return 1
    finally:
        bridge.close()
    d = bridge.discovery
    print("✓ FreeCAD AI Bridge is reachable")
    print(f"  FreeCAD:        {info.get('freecad_version', '?')} ({'GUI' if info.get('gui') else 'headless'})")
    print(f"  Document:       {info.get('document') or '(none open)'}")
    print(f"  Endpoint:       {d.host}:{d.port}  (settings from {d.source})")
    print(f"  AI paused:      {'yes' if info.get('paused') else 'no'}")
    print(f"  execute_code:   {'enabled' if info.get('code_execution_enabled') else 'disabled'}")
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="freecad-ai-mcp", description="MCP server for FreeCAD (stdio).")
    parser.add_argument("--check", action="store_true", help="test the connection to FreeCAD and exit")
    parser.add_argument("--version", action="version", version=f"freecad-ai-mcp {__version__}")
    args = parser.parse_args(argv)
    if args.check:
        sys.exit(check())
    build_server().run()  # stdio transport


if __name__ == "__main__":
    main()
