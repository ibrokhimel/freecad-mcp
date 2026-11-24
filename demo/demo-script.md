# Demo script (≈5 min)

Setup before recording: FreeCAD open with the **AI Activity** panel visible on the right, Claude Desktop
on the left, `freecad` MCP server connected (hammer icon shows the tools). Empty document.

Each step lists what to say to Claude, what should happen, and which requirement it proves.

| # | Say to Claude | Expected result | Proves |
|---|---|---|---|
| 1 | "Create a rectangular plate measuring 100 × 60 × 5 mm with four mounting holes." | Plate appears with 4 × Ø6.6 holes, 8 mm from the edges. Panel: ✓ *Create plate*. Claude states the hole size and inset it assumed and shows a screenshot. | NL → 3D design #1, UX feedback |
| 2 | "Keep at least 4.5 mm of material between the holes and the plate edge." | Claude stores requirement `hole_edge_clearance >= 4.5` (default holes leave 4.7 mm, so 5 mm would be refused as already violated). Panel lists it as ✓. | Design requirements preserved |
| 3 | "Round the corners of the plate." | `corner_radius` set (e.g. 5 mm). Holes kept. | Modify design |
| 4 | *(manual)* In FreeCAD, select the plate and change `width` to 70 in the Property editor. | Plate updates by hand. | Manual interaction |
| 5 | "Increase its thickness to 8 mm." | Claude first reads the state and mentions the manual width change; thickness 8, holes and fillets kept. | Continue after manual edit |
| 6 | "Move the mounting holes closer to the center." | Claude asks how far or picks a value and says so; `hole_inset` increases. | Modify with intent |
| 7 | "Put the holes 7.5 mm from the edges." (→ requirement violation; "2 mm" instead → invalid geometry) | ✗ rejected: violates requirement R1; model unchanged. Panel shows ✗ in red ("Failed") with the reason; amber ⊘ is reserved for Pause AI / code-execution refusals. | Error identification + communication |
| 8 | "Make the corner radius 40 mm." | ✗ INVALID_PARAMS: "corner_radius 40 mm is too large: must be < 35 mm…". | Clear failure message |
| 9 | "Create a cylindrical object with a hollow center, 40 mm diameter, 60 mm tall, 10 mm wall, next to the plate." | Tube placed beside the plate. | NL → 3D design #2 |
| 10 | *(manual)* Click the tube in FreeCAD. "Tell me the dimensions of the currently selected object." | Claude reports diameter, bore, height, wall, volume, bounding box. | Retrieve design info |
| 11 | "Undo that last change" / panel **Undo last AI step** button | Previous step reverted. | User control |
| 12 | "Save the project and export the completed design as STEP and STL." | Files in `~/Documents/FreeCAD-AI/`; Claude reports paths and sizes. | Save + export |

Fallback if the live run fails: show `docs/testing.md` evidence and the screenshots in `docs/screenshots/`.
