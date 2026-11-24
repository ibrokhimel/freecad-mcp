# Live natural-language session (Claude Code headless + freecad MCP server + FreeCAD 1.1.4 GUI)

Recorded 2026-11-24 with `claude -p ... --mcp-config <freecad server> --resume <session>` (one process per turn, same conversation). Only the user prompts were scripted; every tool choice and reply is the model's own. Script: `demo/nl_session.sh`.

Findings from this run that led to fixes (commit b87f396): the requested top view came back angled (camera animation; fixed by waiting for the camera), and the model exported to its own working directory (tool description + default path fixed). The export path below is therefore the old behaviour.

### User

> Create a rectangular plate measuring 100 × 60 × 5 mm with four mounting holes.

### Claude

I made the plate in a new FreeCAD document called **MountingPlate**, and the model is valid. It's 100 × 60 × 5 mm with four through-holes, one near each corner. You didn't give a hole size or position, so I used these defaults:

- **Hole size:** Ø6.6 mm, which is the clearance size for M6 screws.
- **Hole position:** each hole centre is 8 mm in from both edges. That leaves 4.7 mm of material between each hole and the plate edge.
- **Hole spacing:** 84 mm between centres along the 100 mm side and 44 mm along the 60 mm side.
- **Corners:** sharp.

The document hasn't been saved yet.

All of these can still be changed on the same part, for example: a different screw size (M5 → Ø5.5, M4 → Ø4.5, M3 → Ø3.4), moving the holes further in, rounding the corners, or changing the thickness. I can also save it or export it as STEP or STL.

_(turns: 8, cost: $0.204)_

---

### User

> Round the corners of the plate.

### Claude

The plate's four corners are now rounded to a 5 mm radius (corner radius **0 → 5 mm**), and the model is still valid. You didn't give a radius, so I chose 5 mm.

Nothing else changed: the plate is still 100 × 60 × 5 mm with four Ø6.6 mm holes 8 mm in from the edges. The holes keep 4.7 mm of material to the straight edges, and the rounded corners don't bring the edge any closer to them.

If you want a different radius, I'd keep it at 8 mm or less so the holes stay well clear of the curved edge. I can also undo the change, or save or export the part. The document still hasn't been saved.

_(turns: 5, cost: $0.277)_

---

### User

> Increase its thickness to 8 mm.

### Claude

The plate is now 8 mm thick (**5 → 8 mm**), and the model is valid.

- **Size:** 100 × 60 × 8 mm.
- **Volume:** about 29.2 cm³ → 46.7 cm³. In steel that's roughly 367 g; in aluminium, about 126 g.
- **Unchanged:** the four Ø6.6 mm holes are still through-holes 8 mm in from the edges, and the corners are still rounded to 5 mm.

The document still hasn't been saved. I can save it or export it as STEP or STL whenever you like.

_(turns: 3, cost: $0.317)_

---

### User

> Move the mounting holes closer to the center.

### Claude

I moved each mounting hole 4 mm closer to the centre. You didn't give an amount, so I chose this. The model is valid.

| | Before | After |
|---|---|---|
| Edge to hole centre | 8 mm | **12 mm** |
| Material between hole and edge | 4.7 mm | **8.7 mm** |
| Hole spacing along the 100 mm side | 84 mm | **76 mm** |
| Hole spacing along the 60 mm side | 44 mm | **36 mm** |

Nothing else changed: the plate is 100 × 60 × 8 mm with R5 corners and four Ø6.6 mm through-holes. I asked for a top view to check it, but FreeCAD returned an angled view. The holes do sit further in.

If the holes need to match an existing bolt pattern, give me the spacing and I'll set it exactly. The document still hasn't been saved.

_(turns: 4, cost: $0.377)_

---

### User

> Create a cylindrical object with a hollow center next to the plate.

### Claude

I added a hollow cylinder called **Tube** next to the plate, and the model is valid. You didn't give any sizes, so all of these are my choices:

- **Size:** 40 mm outer diameter, 30 mm tall.
- **Hole:** a 20 mm hole runs all the way through the centre, which leaves a 10 mm wall.
- **Position:** it stands on the same base as the plate, lined up with the plate's centre along the 60 mm side. There's a 20 mm gap between the plate's right edge and the tube, which ends at x = 160 mm.
- **Edges:** sharp; no rounding on the top or bottom.

The plate is unchanged: 100 × 60 × 8 mm with R5 corners and four Ø6.6 mm holes 12 mm in from the edges.

All the tube's sizes and its position can still be changed, for example to match a particular shaft or bearing. The document still hasn't been saved.

_(turns: 5, cost: $0.452)_

---

### User

> Tell me the dimensions of the cylinder.

### Claude

These are the Tube's current dimensions, read from the model. Nothing has been changed by hand since I made it.

| | Value |
|---|---|
| Outer diameter | 40 mm |
| Inner diameter (through-hole) | 20 mm |
| Wall thickness | 10 mm |
| Height | 30 mm |
| Edge rounding | none (sharp edges) |
| Volume | ≈ 28.3 cm³ |
| Base centre | (140, 30, 0) mm |
| Overall extent | x 120–160 mm, y 10–50 mm, z 0–30 mm |

The tube is 20 mm from the plate's right edge and lined up with the plate's centre along the 60 mm side.

_(turns: 2, cost: $0.486)_

---

### User

> Make the plate corners rounded with a 45 mm radius.

### Claude

I haven't changed anything, because a 45 mm corner radius won't fit on this plate.

- **Too big for the plate:** each rounded corner uses up its radius along both edges. The plate is only 60 mm wide, so two corners on the same short side can't be more than 30 mm each (60 ÷ 2). 45 mm would need a plate at least 90 mm wide.
- **The holes also limit it:** the holes are 12 mm in from the edges. Above about 26 mm, the curved edge comes within 3 mm of the holes. At 30 mm, only about 1.2 mm of material would be left there.

You can choose one of these:

1. **About 25 mm:** this is about the largest rounding that keeps the holes and still leaves roughly 3 mm of material around them.
2. **4.5 mm:** if you meant this rather than 45, it's a small change from the current 5 mm.
3. **45 mm on a bigger plate:** this means making the plate at least about 100 mm wide, or moving the holes much further in.

The corners are still at a 5 mm radius. Which option do you want?

_(turns: 1, cost: $0.515)_

---

### User

> Export the completed design as STEP.

### Claude

I exported both parts, the plate and the tube, to one STEP file (about 21 KB):

`C:\Users\User\AppData\Local\Temp\claude\860781f4aaf776b8\0cb4ea7c-af0a-4566-a157-52a729173f80\scratchpad\MountingPlate.step`

It contains the design as it stands now. The plate corners are still at a 5 mm radius, because the 45 mm change wasn't made.

- **Plate:** 100 × 60 × 8 mm, with 5 mm rounded corners and four Ø6.6 mm through-holes 12 mm in from the edges.
- **Tube:** 40 mm outer diameter, 20 mm through-hole, 30 mm tall, placed 20 mm from the plate's right edge.

The file is in a temporary folder, which may get cleaned up, so move it somewhere permanent. I can also re-export to a folder you choose, or export each part as its own file.

The FreeCAD document itself still isn't saved, so its editable parameters would be lost if FreeCAD closes. Do you want me to save it as a `.FCStd` file too?

_(turns: 4, cost: $0.578)_

---

