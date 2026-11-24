"""MCP server end-to-end: in-process MCP client -> tools -> TCP -> fake bridge."""
from __future__ import annotations

import asyncio
import base64
import json

import pytest
from conftest import fail, free_port, ok

from freecad_ai_mcp.bridge_client import BridgeClient
from freecad_ai_mcp.server import build_server, check
from mcp import Client

# Contract methods (docs/rpc-contract.md) -> (all params, required params)
CONTRACT = {
    "ping": (set(), set()),
    "get_design_state": (set(), set()),
    "get_object_info": ({"part"}, {"part"}),
    "get_selection": (set(), set()),
    "list_requirements": ({"part"}, set()),
    "check_requirements": ({"part"}, set()),
    "get_view": ({"direction", "width", "height", "fit"}, set()),
    "get_activity_log": ({"limit"}, set()),
    "new_document": ({"name"}, set()),
    "create_plate": ({"length", "width", "thickness", "hole_count", "hole_diameter", "hole_inset",
                      "corner_radius", "name", "position"}, {"length", "width", "thickness"}),
    "create_cylinder": ({"diameter", "height", "bore_diameter", "edge_fillet", "name", "position"},
                        {"diameter", "height"}),
    "create_box": ({"length", "width", "height", "edge_fillet", "name", "position"}, {"length", "width", "height"}),
    "set_parameters": ({"part", "values"}, {"part", "values"}),
    "set_placement": ({"part", "position", "rotation"}, {"part"}),
    "delete_object": ({"part"}, {"part"}),
    "add_requirement": ({"part", "expr", "description"}, {"part", "expr"}),
    "remove_requirement": ({"id"}, {"id"}),
    "undo": ({"steps"}, set()),
    "redo": ({"steps"}, set()),
    "save_document": ({"path"}, set()),
    "export": ({"format", "path", "parts"}, set()),
    "execute_code": ({"code"}, {"code"}),
}

PLATE_INFO = {
    "name": "Plate", "label": "Plate", "kind": "plate", "type": "Part::FeaturePython",
    "parameters": {"length": 100, "width": 60, "thickness": 5, "hole_count": 4, "hole_diameter": 6.6,
                   "hole_inset": 8, "corner_radius": 0},
    "derived": {"hole_edge_clearance": 4.7},
    "features": [{"role": "base_plate", "description": "100 × 60 × 5 mm"},
                 {"role": "mounting_holes", "description": "4 × Ø6.6 through, 8 mm from edges"}],
    "bbox": {"xmin": 0, "ymin": 0, "zmin": 0, "xmax": 100, "ymax": 60, "zmax": 5, "x": 100, "y": 60, "z": 5},
    "volume": 29316.0, "area": 13000.0,
    "placement": {"position": [0, 0, 0], "rotation": {"axis": [0, 0, 1], "angle_deg": 0}},
    "valid": True, "requirements": [],
}


def mcp_call(client: BridgeClient, name: str, args: dict | None = None):
    async def go():
        async with Client(build_server(client)) as c:
            return await c.call_tool(name, args or {})
    return asyncio.run(go())


def text_of(result) -> str:
    return "\n".join(c.text for c in result.content if c.type == "text")


# ------------------------------------------------------------------------------- tool surface
def test_every_contract_method_is_a_tool_with_contract_params(client):
    async def go():
        async with Client(build_server(client)) as c:
            return (await c.list_tools()).tools
    tools = {t.name: t for t in asyncio.run(go())}
    assert set(tools) == set(CONTRACT)
    for name, (params, required) in CONTRACT.items():
        schema = tools[name].input_schema
        assert set(schema.get("properties", {})) == params, name
        assert set(schema.get("required", [])) == required, name
        assert len(tools[name].description or "") > 60, f"{name} needs a useful description"


def test_tool_annotations(client):
    async def go():
        async with Client(build_server(client)) as c:
            return {t.name: t.annotations for t in (await c.list_tools()).tools}
    ann = asyncio.run(go())
    for name in ("ping", "get_design_state", "get_object_info", "get_selection", "get_view", "get_activity_log",
                 "list_requirements", "check_requirements"):
        assert ann[name].read_only_hint is True, name
    for name in ("delete_object", "undo", "remove_requirement", "execute_code"):
        assert ann[name].destructive_hint is True, name
    assert ann["create_plate"].read_only_hint is False and ann["create_plate"].destructive_hint is False
    assert ann["set_parameters"].idempotent_hint is True


def test_plate_description_maps_user_vocabulary(client):
    async def go():
        async with Client(build_server(client)) as c:
            return {t.name: t for t in (await c.list_tools()).tools}
    tools = asyncio.run(go())
    inset = tools["create_plate"].input_schema["properties"]["hole_inset"]["description"]
    assert "CENTRE" in inset and "closer" in inset
    sp = tools["set_parameters"].description
    assert "round the corners" in sp and "corner_radius" in sp and "INCREASE hole_inset" in sp


# ------------------------------------------------------------------------------- success path
def test_create_plate_forwards_params_and_reports_action(fake, client):
    fake.handlers["create_plate"] = lambda p: ok(PLATE_INFO, action_id=7)
    r = mcp_call(client, "create_plate", {"length": 100, "width": 60, "thickness": 5, "hole_count": 4})
    assert not r.is_error
    sent = fake.last("create_plate")["params"]
    assert sent == {"length": 100, "width": 60, "thickness": 5, "hole_count": 4, "hole_diameter": 6.6,
                    "hole_inset": 8.0, "corner_radius": 0.0, "name": "Plate"}  # position omitted -> addon default
    t = text_of(r)
    assert "Created Plate [plate]: 100 × 60 × 5 mm; 4 × Ø6.6 through" in t
    assert "action #7" in t and "Undo with undo()" in t
    assert r.structured_content["action_id"] == 7
    assert r.structured_content["parameters"]["thickness"] == 5


def test_set_parameters_reports_old_to_new(fake, client):
    fake.handlers["set_parameters"] = lambda p: ok(
        {"part": {**PLATE_INFO, "parameters": {**PLATE_INFO["parameters"], "thickness": 8}},
         "changed": {"thickness": [5, 8]}}, action_id=8)
    r = mcp_call(client, "set_parameters", {"part": "Plate", "values": {"thickness": 8}})
    assert fake.last("set_parameters")["params"] == {"part": "Plate", "values": {"thickness": 8.0}}
    assert "Updated Plate: thickness 5 → 8 (mm)." in text_of(r)


def test_set_placement_rotation_shape(fake, client):
    fake.handlers["set_placement"] = lambda p: ok(PLATE_INFO, action_id=3)
    mcp_call(client, "set_placement", {"part": "Plate", "rotation": {"angle_deg": 90}})
    assert fake.last("set_placement")["params"] == {
        "part": "Plate", "rotation": {"axis": [0.0, 0.0, 1.0], "angle_deg": 90.0}}


def test_design_state_surfaces_manual_changes(fake, client):
    fake.handlers["get_design_state"] = lambda p: ok({
        "document": {"name": "Design", "label": "Design", "file": "", "modified": True},
        "parts": [PLATE_INFO], "other_objects": [], "selection": [], "units": "mm",
        "requirements": [{"id": "R1", "part": "Plate", "expr": "hole_edge_clearance >= 5", "description": "",
                          "ok": False, "value_summary": "hole_edge_clearance=4.7 (needs >= 5)"}],
        "manual_changes": [{"object": "Plate", "kind": "parameter", "detail": "thickness 5 → 6", "old": 5, "new": 6}],
    })
    t = text_of(mcp_call(client, "get_design_state"))
    assert "1 manual change(s)" in t and "Plate: thickness 5 → 6" in t
    assert "1 violated" in t and "hole_edge_clearance=4.7 (needs >= 5)" in t


def test_get_view_returns_image_content(fake, client):
    png = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
    fake.handlers["get_view"] = lambda p: ok({"png_base64": png, "width": p["width"], "height": p["height"]})
    r = mcp_call(client, "get_view", {"direction": "top", "width": 400, "height": 300})
    assert not r.is_error
    img = [c for c in r.content if c.type == "image"][0]
    assert img.mime_type == "image/png" and img.data == png
    assert "Top view" in text_of(r) and "400×300" in text_of(r)
    assert fake.last("get_view")["params"] == {"direction": "top", "width": 400, "height": 300, "fit": True}


def test_export_summary(fake, client):
    fake.handlers["export"] = lambda p: ok({"path": "C:/out/Plate.step", "format": "step", "bytes": 20480,
                                            "parts": ["Plate"]}, action_id=11)
    t = text_of(mcp_call(client, "export", {"format": "step"}))
    assert "Exported Plate as STEP to C:/out/Plate.step (20.0 kB)." in t
    assert "Undo with undo()" not in t  # a written file cannot be undone


# ------------------------------------------------------------------------------- error mapping
def test_geometry_failed_text_says_rolled_back(fake, client):
    fake.handlers["set_parameters"] = lambda p: fail(
        "GEOMETRY_FAILED", "Corner radius 40 mm is too large for a 60 mm wide plate.",
        "Use corner_radius below 30 mm.", action_id=12)
    r = mcp_call(client, "set_parameters", {"part": "Plate", "values": {"corner_radius": 40}})
    assert r.is_error
    assert text_of(r).startswith(
        "✗ Corner radius 40 mm is too large for a 60 mm wide plate.\n"
        "Hint: Use corner_radius below 30 mm.\n"
        "Change was rolled back; the model is unchanged.")
    assert r.structured_content["error"]["code"] == "GEOMETRY_FAILED"


def test_requirement_violation_lists_violations(fake, client):
    fake.handlers["set_parameters"] = lambda p: fail(
        "REQUIREMENT_VIOLATED", "The change would break 1 requirement.", "Keep hole_inset >= 8.3 mm.",
        {"violations": [{"id": "R1", "part": "Plate", "expr": "hole_edge_clearance >= 5", "description": "edge distance",
                         "ok": False, "value_summary": "hole_edge_clearance=3.7 (needs >= 5)"}]})
    t = text_of(mcp_call(client, "set_parameters", {"part": "Plate", "values": {"hole_inset": 7}}))
    assert "✗ The change would break 1 requirement." in t
    assert "R1 on Plate: hole_edge_clearance >= 5 — edge distance [hole_edge_clearance=3.7 (needs >= 5)]" in t
    assert "Change was rolled back; the model is unchanged." in t


def test_invalid_params_is_not_called_rolled_back(fake, client):
    fake.handlers["create_cylinder"] = lambda p: fail(
        "INVALID_PARAMS", "bore_diameter (30) must be smaller than diameter (20).", "Use a bore below 20 mm.")
    r = mcp_call(client, "create_cylinder", {"diameter": 20, "height": 10, "bore_diameter": 30})
    assert r.is_error
    assert "rolled back" not in text_of(r)
    assert "Hint: Use a bore below 20 mm." in text_of(r)


def test_paused_gets_default_hint(fake, client):
    fake.handlers["create_box"] = lambda p: fail("AI_PAUSED", "AI actions are paused.")
    t = text_of(mcp_call(client, "create_box", {"length": 1, "width": 1, "height": 1}))
    assert "Pause AI" in t and "do not retry" in t


def test_unreachable_freecad_is_a_tool_error(tmp_path):
    f = tmp_path / "aibridge.json"
    f.write_text(json.dumps({"port": free_port(), "token": "x"}))
    r = mcp_call(BridgeClient(discovery_file=f), "get_design_state")
    assert r.is_error
    t = text_of(r)
    assert t.startswith("✗ FreeCAD is not reachable") and "install_addon.ps1" in t


def test_schema_rejects_bad_arguments_before_freecad(fake, client):
    r = mcp_call(client, "create_plate", {"length": -5, "width": 60, "thickness": 5})
    assert r.is_error
    assert not [q for q in fake.requests if q["method"] == "create_plate"]


# ------------------------------------------------------------------------------- resources / prompts / --check
def test_resources_and_prompts(fake, client):
    fake.handlers["get_design_state"] = lambda p: ok({"document": {"name": "Design"}, "parts": []})
    fake.handlers["get_activity_log"] = lambda p: ok({"entries": [{"id": 1, "method": "create_plate"}]})

    async def go():
        async with Client(build_server(client)) as c:
            uris = {str(r.uri) for r in (await c.list_resources()).resources}
            state = await c.read_resource("freecad://design-state")
            log = await c.read_resource("freecad://activity-log")
            prompts = {p.name for p in (await c.list_prompts()).prompts}
            guide = await c.get_prompt("design_assistant")
            part = await c.get_prompt("new_part", {"description": "a 40 mm tube"})
            return uris, state, log, prompts, guide, part

    uris, state, log, prompts, guide, part = asyncio.run(go())
    assert uris == {"freecad://design-state", "freecad://activity-log"}
    assert json.loads(state.contents[0].text)["document"]["name"] == "Design"
    assert json.loads(log.contents[0].text)["entries"][0]["method"] == "create_plate"
    assert fake.last("get_activity_log")["params"] == {"limit": 50}
    assert prompts == {"design_assistant", "new_part"}
    assert "get_design_state" in guide.messages[0].content.text
    assert "a 40 mm tube" in part.messages[0].content.text


def test_check_ok(fake, client, capsys):
    assert check(client) == 0
    out = capsys.readouterr().out
    assert "reachable" in out and "1.1.4" in out and "Design" in out and str(fake.port) in out


def test_check_unreachable(tmp_path, capsys):
    f = tmp_path / "aibridge.json"
    f.write_text(json.dumps({"port": free_port(), "token": "x"}))
    assert check(BridgeClient(discovery_file=f)) == 1
    err = capsys.readouterr().err
    assert "not reachable" in err and "install_addon.ps1" in err


@pytest.mark.parametrize("method", sorted(CONTRACT))
def test_every_tool_round_trips(fake, client, method):
    """Each tool reaches the bridge with the contract method name and returns non-error content."""
    fake.handlers[method] = lambda p: ok({"png_base64": "iVBORw0KGgo=", "width": 800, "height": 600}
                                         if method == "get_view" else {})
    args = {name: _sample(name) for name in CONTRACT[method][1]}
    r = mcp_call(client, method, args)
    assert not r.is_error, text_of(r)
    assert fake.requests[-1]["method"] == method
    assert r.content


def _sample(param: str):
    return {"part": "Plate", "values": {"thickness": 8}, "expr": "thickness >= 1", "id": "R1",
            "code": "print(1)"}.get(param, 10)
