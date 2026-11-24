"""End-to-end run of the demo scenario against a REAL FreeCAD GUI through the REAL MCP server.

It plays the AI's side (the tool calls an assistant makes for each demo request) over MCP stdio, and
simulates the user's manual actions (a Property-editor edit, a click to select) through the
test-only hook, so they count as *manual* changes. Writes:
  docs/e2e-transcript.md          every request, tool call and the exact text the AI receives
  docs/screenshots/e2e-*.png      viewport images returned by get_view
  demo/output/                    saved .FCStd and exported STEP/STL

Prerequisites: addon installed (scripts/install_addon.ps1) and FreeCAD started with
AIBRIDGE_TEST_HOOKS=1 and AIBRIDGE_OUTPUT_DIR=<repo>/demo/output (scripts/run_e2e.ps1 does both).
Run: uv run --directory mcp_server python ../demo/e2e_demo.py
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import time
from pathlib import Path

from mcp import Client, StdioServerParameters

from freecad_ai_mcp.bridge_client import BridgeClient

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "docs" / "screenshots"
OUT_MD = ROOT / "docs" / "e2e-transcript.md"
# With E2E_FRAMES=1, FreeCAD grabs its own main window after every call (no desktop recording, so
# nothing else on the screen is captured); demo/make_video.py turns the frames into the demo MP4.
FRAMES = ROOT / "demo" / "video" / "frames" if os.environ.get("E2E_FRAMES") == "1" else None
_frames: list[dict] = []


def grab_frame(user: BridgeClient, step: int, request: str, action: str, result: str, status: str) -> None:
    if FRAMES is None:
        return
    path = FRAMES / f"{len(_frames):03d}.png"
    user.call("_grab_window", {"path": str(path)})  # not logged, so the panel in the video stays clean
    _frames.append({"file": path.name, "step": step, "request": request, "action": action,
                    "result": result, "status": status})

# (user request, [(tool, args)], expectation) — "USER:" entries are manual actions in FreeCAD.
STEPS = [
    ("Create a rectangular plate measuring 100 × 60 × 5 mm with four mounting holes.",
     [("new_document", {"name": "Demo"}),
      ("create_plate", {"length": 100, "width": 60, "thickness": 5, "hole_count": 4}),
      ("get_view", {"direction": "isometric"})], "ok"),
    ("Keep at least 4.5 mm of material between the holes and the plate edge.",
     [("add_requirement", {"part": "Plate", "expr": "hole_edge_clearance >= 4.5",
                           "description": "holes keep >= 4.5 mm material to the plate edge"})], "ok"),
    ("Round the corners of the plate.",
     [("set_parameters", {"part": "Plate", "values": {"corner_radius": 5}}),
      ("get_view", {"direction": "top"})], "ok"),
    ("USER: changes the plate width to 70 mm in the Property editor",
     [("_user", {"code": "doc.getObject('Plate').width = 70"})], "ok"),
    ("Increase its thickness to 8 mm.",
     [("get_design_state", {}),
      ("set_parameters", {"part": "Plate", "values": {"thickness": 8}}),
      ("get_object_info", {"part": "Plate"})], "ok"),
    ("Move the mounting holes closer to the center.",
     [("set_parameters", {"part": "Plate", "values": {"hole_inset": 15}}),
      ("get_view", {"direction": "top"})], "ok"),
    ("Put the holes 7.5 mm from the edges.",
     [("set_parameters", {"part": "Plate", "values": {"hole_inset": 7.5}})], "error"),
    ("Put the holes 2 mm from the edges.",
     [("set_parameters", {"part": "Plate", "values": {"hole_inset": 2}})], "error"),
    ("Make the corner radius 40 mm.",
     [("set_parameters", {"part": "Plate", "values": {"corner_radius": 40}})], "error"),
    ("Create a cylindrical object with a hollow center: 40 mm diameter, 60 mm tall, 10 mm wall, next to the plate.",
     [("create_cylinder", {"diameter": 40, "height": 60, "bore_diameter": 20, "name": "Tube",
                           "position": [140, 35, 0]}),
      ("get_view", {"direction": "isometric"})], "ok"),
    ("USER: clicks the tube in the 3D view",
     [("_user", {"code": "Gui.Selection.clearSelection()\nGui.Selection.addSelection(doc.Name, 'Tube')"})], "ok"),
    ("Tell me the dimensions of the currently selected object.",
     [("get_selection", {}), ("get_object_info", {"part": "Tube"})], "ok"),
    ("Make the tube 80 mm tall... actually no, undo that.",
     [("set_parameters", {"part": "Tube", "values": {"height": 80}}), ("undo", {"steps": 1}),
      ("get_object_info", {"part": "Tube"})], "ok"),
    ("Save the project and export the completed design as STEP and STL.",
     [("save_document", {}), ("export", {"format": "step"}), ("export", {"format": "stl"}),
      ("get_activity_log", {"limit": 30})], "ok"),
    ("(evidence) capture the whole FreeCAD window with the AI Activity panel",
     [("_user", {"code": "Gui.SendMsgToActiveView('ViewFit')\n"
                         f"Gui.getMainWindow().grab().save(r'{SHOTS / 'e2e-freecad-window.png'}')"})], "ok"),
]


def text_of(result) -> str:
    return "\n".join(c.text for c in result.content if getattr(c, "type", "") == "text")


async def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    params = StdioServerParameters(command="uv", args=["--directory", str(ROOT / "mcp_server"), "run",
                                                       "freecad-ai-mcp"])
    user = BridgeClient()
    md = ["# End-to-end transcript (real FreeCAD 1.1.4 GUI + real MCP server over stdio)", "",
          f"Generated by `demo/e2e_demo.py` on {time.strftime('%Y-%m-%d %H:%M')}. Each block shows the request, "
          "the MCP tool calls, and the exact text returned to the AI.", ""]
    failures = 0
    shot_no = 0
    if FRAMES is not None:
        FRAMES.mkdir(parents=True, exist_ok=True)
        for old in FRAMES.glob("*.png"):
            old.unlink()
    async with Client(params, read_timeout_seconds=200) as client:
        tools = await client.list_tools()
        md += [f"MCP server exposes {len(tools.tools)} tools: " +
               ", ".join(f"`{t.name}`" for t in tools.tools), ""]
        for n, (request, calls, expect) in enumerate(STEPS, 1):
            md += [f"## {n}. {request}", ""]
            step_failed = False
            for tool, args in calls:
                if tool == "_user":
                    resp = user.call("_simulate_user", args)
                    md += [f"*(manual action in FreeCAD, not an MCP call)* → {resp.result}", ""]
                    if not request.startswith("(evidence)"):
                        grab_frame(user, n, request, "manual action in FreeCAD", "", "manual")
                    continue
                res = await client.call_tool(tool, args)
                is_err = bool(res.is_error)
                if is_err and expect == "ok":
                    step_failed = True
                body = text_of(res)
                if tool == "get_view":
                    for c in res.content:
                        if getattr(c, "type", "") == "image":
                            shot_no += 1
                            name = f"e2e-{shot_no:02d}-step{n}-{args.get('direction', 'view')}.png"
                            (SHOTS / name).write_bytes(base64.b64decode(c.data))
                            body += f"\n\n![{name}](screenshots/{name})"
                if len(body) > 2500:
                    body = body[:2500] + "\n… (truncated)"
                md += [f"**→ `{tool}`** `{json.dumps(args, ensure_ascii=False)}`" + ("  ✗ error" if is_err else ""),
                       "", "```text", body.split("\n\n![")[0], "```"]
                if "![" in body:
                    md += ["", "![" + body.split("![", 1)[1]]
                md.append("")
                first = body.split("\n", 1)[0]
                grab_frame(user, n, request, tool, first, "error" if is_err else "ok")
            if expect == "error":
                last_err = is_err
                step_failed = not last_err
                md += [f"Expected: the request is refused and the model stays unchanged → "
                       f"{'PASS' if last_err else 'FAIL'}", ""]
            failures += step_failed
            print(f"step {n:2d}: {'FAIL' if step_failed else 'ok'}  {request[:70]}")
    if FRAMES is not None:
        (FRAMES / "frames.json").write_text(json.dumps(_frames, ensure_ascii=False, indent=1), encoding="utf-8")
    user.close()
    md += ["## Result", "", f"{len(STEPS) - failures}/{len(STEPS)} steps behaved as expected.", ""]
    OUT_MD.write_text("\n".join(md), encoding="utf-8")
    print(f"transcript: {OUT_MD}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
