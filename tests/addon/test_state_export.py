"""Manual-change detection and file export."""
import pytest
from addon_helpers import err, ok


def test_manual_parameter_change_is_reported(plate, doc):
    obj = doc.getObject("Plate")
    obj.thickness = 7  # what the user does in the Property editor
    doc.recompute()
    changes = ok("get_design_state")["manual_changes"]
    assert {"object": "Plate", "kind": "parameter", "detail": "Plate.thickness changed 5 → 7",
            "old": 5.0, "new": 7.0} in changes
    # Only parameter/placement changes are listed when they explain the new shape.
    assert all(c["kind"] != "shape" for c in changes)
    entries = ok("get_activity_log")["entries"]
    assert any(e["source"] == "manual" and "thickness changed 5 → 7" in e["summary"] for e in entries)


def test_manual_changes_reset_after_ai_action(plate, doc):
    doc.getObject("Plate").thickness = 7
    doc.recompute()
    ok("set_parameters", part="Plate", values={"hole_inset": 10})
    assert ok("get_design_state")["manual_changes"] == []


def test_manual_added_object_and_move(plate, doc):
    import FreeCAD as App

    doc.addObject("Part::Cylinder", "HandCyl")
    doc.getObject("Plate").Placement = App.Placement(App.Vector(5, 0, 0), App.Rotation())
    doc.recompute()
    kinds = {(c["object"], c["kind"]) for c in ok("get_design_state")["manual_changes"]}
    assert ("HandCyl", "added") in kinds and ("Plate", "placement") in kinds


@pytest.mark.parametrize("fmt", ["step", "iges", "brep", "stl", "obj"])
def test_export_each_format(plate, doc, tmp_path, fmt):
    ok("create_cylinder", diameter=20, height=10, bore_diameter=8, position=[150, 0, 0])
    r = ok("export", format=fmt, path=str(tmp_path / f"design.{fmt}"))
    assert r["format"] == fmt and r["bytes"] > 0 and r["parts"] == ["Plate", "Cylinder"]
    assert (tmp_path / f"design.{fmt}").stat().st_size == r["bytes"]


def test_export_default_path_and_subset(plate, doc, tmp_path):
    r = ok("export", format="STEP", parts=["Plate"])
    assert r["path"] == str(tmp_path / "out" / "Test.step") and r["parts"] == ["Plate"]


def test_export_errors(doc):
    assert err("export", format="dwg")["code"] == "INVALID_PARAMS"
    assert "nothing to export" in err("export", format="step")["message"]


def test_bbox_is_exact_after_display_tessellation(doc):
    """The GUI meshes shapes for display; dimensions must still come from exact geometry."""
    ok("create_cylinder", diameter=40, height=60, bore_diameter=20, name="Tube")
    doc.getObject("Tube").Shape.tessellate(0.5)
    info = ok("get_object_info", part="Tube")
    assert info["bbox"]["x"] == 40 and info["bbox"]["y"] == 40 and info["bbox"]["z"] == 60


def test_save_appends_suffix_instead_of_replacing(plate, tmp_path):
    path = ok("save_document", path=str(tmp_path / "rev 2.5"))["path"]
    assert path.endswith("rev 2.5.FCStd")
