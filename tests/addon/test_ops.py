"""End-to-end through dispatcher.dispatch, the same entry point the RPC server uses."""
import math

import FreeCAD as App
import pytest
from addon_helpers import call, err, ok

from aibridge import activity


def plate_volume(L, W, T, n=0, d=6.6, r=0.0):
    return T * (L * W - n * math.pi * (d / 2) ** 2 - 4 * (r * r - math.pi * r * r / 4))


def test_ping_without_document():
    r = ok("ping")
    assert r["gui"] is False and r["document"] is None and r["paused"] is False


def test_unknown_method():
    resp = call("make_coffee")
    assert resp["error"]["code"] == "UNKNOWN_METHOD"
    assert "create_plate" in resp["error"]["hint"]


def test_needs_document():
    assert err("create_box", length=1, width=1, height=1)["code"] == "NO_DOCUMENT"


def test_create_plate(plate, doc):
    assert plate["kind"] == "plate" and plate["valid"]
    assert plate["bbox"]["x"] == 100 and plate["bbox"]["y"] == 60 and plate["bbox"]["z"] == 5
    assert plate["volume"] == pytest.approx(plate_volume(100, 60, 5, n=4), rel=1e-6)
    assert [f["role"] for f in plate["features"]] == ["base_plate", "mounting_holes"]
    resp = call("get_activity_log")
    entry = resp["result"]["entries"][-1]
    assert entry["status"] == "ok" and entry["summary"] == "Created plate 100×60×5 mm with 4 holes Ø6.6 as Plate"


def test_create_cylinder_hollow(doc):
    r = ok("create_cylinder", diameter=40, height=50, bore_diameter=30, position=[200, 0, 0])
    assert r["derived"]["wall_thickness"] == 5
    assert r["volume"] == pytest.approx(math.pi * (20 ** 2 - 15 ** 2) * 50, rel=1e-6)
    assert r["placement"]["position"] == [200, 0, 0]
    assert r["bbox"]["xmin"] == pytest.approx(180)


def test_create_box_with_fillet(doc):
    r = ok("create_box", length=20, width=30, height=40, edge_fillet=2, name="Block")
    assert r["name"] == "Block" and r["valid"]
    assert r["volume"] < 20 * 30 * 40


def test_mutating_response_has_action_id(doc):
    resp = call("create_box", length=1, width=2, height=3)
    assert resp["ok"] and isinstance(resp["action_id"], int)


@pytest.mark.parametrize("params, fragment", [
    (dict(length=100, width=60, thickness=5, corner_radius=40), "corner_radius 40 mm is too large"),
    (dict(length=100, width=60), "missing required parameter 'thickness'"),
    (dict(length="100", width=60, thickness=5), "length must be a number"),
    (dict(length=100, width=60, thickness=5, hole_count=2.5), "hole_count must be a whole number"),
    (dict(length=100, width=60, thickness=5, colour="red"), "does not accept colour"),
    (dict(length=100, width=60, thickness=5, position=[1, 2]), "position must be a list of 3 numbers"),
])
def test_invalid_create_leaves_doc_unchanged(doc, params, fragment):
    e = err("create_plate", **params)
    assert e["code"] == "INVALID_PARAMS" and fragment in e["message"]
    assert doc.Objects == []


def test_set_parameters_thickness_keeps_holes_and_corners(plate, doc):
    ok("set_parameters", part="Plate", values={"corner_radius": 5})
    r = ok("set_parameters", part="Plate", values={"thickness": 8})
    assert r["changed"] == {"thickness": [5.0, 8.0]}
    p = r["part"]
    assert p["parameters"]["hole_count"] == 4 and p["parameters"]["corner_radius"] == 5
    assert p["bbox"]["z"] == 8
    assert p["volume"] == pytest.approx(plate_volume(100, 60, 8, n=4, r=5), rel=1e-6)
    assert [f["role"] for f in p["features"]] == ["base_plate", "mounting_holes", "rounded_corners"]


def test_set_parameters_by_label_and_holes_closer(plate, doc):
    doc.getObject("Plate").Label = "Mounting plate"
    r = ok("set_parameters", part="Mounting plate", values={"hole_inset": 15})
    assert r["part"]["derived"]["hole_spacing_x"] == 70


def test_set_parameters_validation(plate, doc):
    before = doc.getObject("Plate").Shape.Volume
    e = err("set_parameters", part="Plate", values={"corner_radius": 40})
    assert e["code"] == "INVALID_PARAMS" and "must be < 30 mm" in e["message"]
    e = err("set_parameters", part="Plate", values={"diameter": 3})
    assert "has no parameter(s) diameter" in e["message"] and "thickness" in e["hint"]
    assert doc.getObject("Plate").Shape.Volume == before
    assert err("set_parameters", part="Nope", values={"thickness": 3})["code"] == "NOT_FOUND"


def test_geometry_failure_rolls_back(plate, doc, monkeypatch):
    """Validation is the first line of defence; if OpenCascade still fails, the transaction is aborted."""
    from aibridge import parts

    real = parts.build_shape

    def broken(kind, p):
        if p["thickness"] == 7:
            raise ValueError("simulated kernel failure")
        return real(kind, p)

    monkeypatch.setattr(parts, "build_shape", broken)
    e = err("set_parameters", part="Plate", values={"thickness": 7})
    assert e["code"] == "GEOMETRY_FAILED" and "simulated kernel failure" in e["message"]
    obj = doc.getObject("Plate")
    assert obj.thickness.Value == 5 and obj.isValid()
    assert obj.Shape.BoundBox.ZLength == pytest.approx(5)
    assert ok("get_activity_log")["entries"][-1]["status"] == "error"


def test_set_placement_and_delete(plate, doc):
    r = ok("set_placement", part="Plate", position=[10, 20, 0], rotation={"axis": [0, 0, 1], "angle_deg": 90})
    assert r["placement"]["position"] == [10, 20, 0]
    assert r["placement"]["rotation"]["angle_deg"] == pytest.approx(90)
    assert ok("delete_object", part="Plate")["deleted"] == "Plate"
    assert doc.Objects == []


def test_undo_redo(plate, doc):
    ok("set_parameters", part="Plate", values={"thickness": 8})
    r = ok("undo")
    assert r["undone"] == 1 and r["available_redo"] == 1
    assert doc.getObject("Plate").Shape.BoundBox.ZLength == pytest.approx(5)
    r = ok("redo")
    assert r["redone"] == 1
    assert doc.getObject("Plate").Shape.BoundBox.ZLength == pytest.approx(8)
    ok("undo", steps=5)
    assert doc.getObject("Plate") is None
    assert ok("undo")["undone"] == 0


def test_paused_rejects_mutations(doc):
    activity.log.paused = True
    e = err("create_box", length=1, width=1, height=1)
    assert e["code"] == "AI_PAUSED"
    assert ok("get_activity_log")["entries"][-1]["status"] == "rejected"
    assert doc.Objects == []


def test_execute_code_disabled_by_default(doc):
    assert err("execute_code", code="result = 1")["code"] == "CODE_EXECUTION_DISABLED"


def test_execute_code_when_enabled(plate, doc):
    activity.log.code_execution_enabled = True
    r = ok("execute_code", code="print('hi')\nresult = len(doc.Objects)")
    assert r == {"stdout": "hi\n", "result": 1}
    e = err("execute_code", code="doc.getObject('Plate').thickness = 9\nraise RuntimeError('boom')")
    assert "boom" in e["message"]
    assert doc.getObject("Plate").thickness.Value == 5  # rolled back


def test_get_object_info_non_ai_object(doc):
    box = doc.addObject("Part::Box", "Handmade")
    doc.recompute()
    r = ok("get_object_info", part="Handmade")
    assert r["kind"] is None and r["type"] == "Part::Box" and r["volume"] == pytest.approx(1000)
    assert box.Name == "Handmade"


def test_get_selection_headless(doc):
    assert ok("get_selection") == {"items": [], "gui": False}


def test_design_state(plate, doc):
    s = ok("get_design_state")
    assert s["document"]["label"] == "Test" and s["units"] == "mm"
    assert [p["name"] for p in s["parts"]] == ["Plate"]
    assert s["manual_changes"] == []


def test_design_state_without_document():
    assert ok("get_design_state")["document"] is None


def test_save_document_default_path(plate, doc, tmp_path):
    r = ok("save_document")
    assert r["path"].endswith("Test.FCStd") and str(tmp_path / "out") in r["path"]
    assert doc.FileName == r["path"]
    assert ok("save_document")["path"] == r["path"]  # second save goes to the same file
