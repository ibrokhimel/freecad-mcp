"""Requirement registry: safe evaluation, rollback on violation, persistence in the .FCStd file."""
import FreeCAD as App
import pytest
from addon_helpers import err, ok

from aibridge import requirements


@pytest.mark.parametrize("expr", [
    "__import__('os').system('echo hi')",
    "thickness.__class__",
    "[1, 2]",
    "lambda: 1",
    "thickness if 1 else 2",
    "'text' == 'text'",
    "round(thickness) > 1",
])
def test_unsafe_expressions_rejected(expr):
    with pytest.raises(ValueError):
        requirements.parse(expr)


def test_evaluator_basics():
    v = {"a": 3.0, "b": 4.0}
    ev = lambda s: requirements.evaluate(requirements.parse(s), v)  # noqa: E731
    assert ev("a + b * 2 == 11") is True
    assert ev("min(a, b) >= 3 and not (b < 1)") is True
    assert ev("abs(a - b) < 0.5 or a / b > 1") is False
    assert ev("1 < a < b") is True


def test_add_requirement_and_violation_rolls_back(plate, doc):
    st = ok("add_requirement", part="Plate", expr="hole_edge_clearance >= 4", description="room for washers")
    assert st["id"] == "R1" and st["ok"] and st["value_summary"] == "hole_edge_clearance=4.7 (needs >= 4)"
    e = err("set_parameters", part="Plate", values={"hole_inset": 7})
    assert e["code"] == "REQUIREMENT_VIOLATED"
    v = e["details"]["violations"][0]
    assert v["id"] == "R1" and v["value_summary"] == "hole_edge_clearance=3.7 (needs >= 4)"
    assert doc.getObject("Plate").hole_inset.Value == 8  # rolled back
    assert ok("check_requirements")["all_ok"] is True


def test_add_requirement_already_false_is_rejected(plate, doc):
    e = err("add_requirement", part="Plate", expr="thickness >= 6")
    assert e["code"] == "REQUIREMENT_VIOLATED" and "thickness=5" in e["message"]
    assert ok("list_requirements")["requirements"] == []


def test_unknown_names_list_available(plate, doc):
    e = err("add_requirement", part="Plate", expr="wall >= 2")
    assert e["code"] == "INVALID_PARAMS" and "wall" in e["message"]
    assert "hole_edge_clearance" in e["hint"] and "thickness" in e["hint"]


def test_remove_requirement(plate, doc):
    ok("add_requirement", part="Plate", expr="thickness >= 5")
    assert ok("remove_requirement", id="R1") == {"removed": "R1"}
    assert err("remove_requirement", id="R1")["code"] == "NOT_FOUND"


def test_failed_change_restores_requirements(plate, doc):
    """Meta is outside FreeCAD's undo transaction, so the dispatcher restores it on rollback."""
    from aibridge import activity

    ok("add_requirement", part="Plate", expr="thickness >= 5")
    before = requirements.raw(doc)
    activity.log.code_execution_enabled = True
    code = "from aibridge import requirements\nrequirements.save(doc, [])\nraise RuntimeError('late failure')"
    assert "late failure" in err("execute_code", code=code)["message"]
    assert requirements.raw(doc) == before and len(requirements.load(doc)) == 1


def test_requirements_persist_across_save_and_reopen(plate, doc, tmp_path):
    ok("add_requirement", part="Plate", expr="hole_edge_clearance >= 4")
    path = ok("save_document", path=str(tmp_path / "persist.FCStd"))["path"]
    App.closeDocument(doc.Name)
    reopened = App.openDocument(path)
    App.setActiveDocument(reopened.Name)
    reqs = ok("list_requirements")["requirements"]
    assert [r["expr"] for r in reqs] == ["hole_edge_clearance >= 4"] and reqs[0]["ok"]
    # The proxy survived too: parameters still drive the shape and the requirement still guards it.
    assert err("set_parameters", part="Plate", values={"hole_inset": 7})["code"] == "REQUIREMENT_VIOLATED"
    r = ok("set_parameters", part="Plate", values={"thickness": 8})
    assert r["part"]["bbox"]["z"] == 8


def test_delete_part_drops_its_requirements(plate, doc):
    ok("add_requirement", part="Plate", expr="thickness >= 5")
    assert ok("delete_object", part="Plate")["removed_requirements"] == ["R1"]
    assert ok("list_requirements")["requirements"] == []


def test_requirements_follow_undo_redo_and_delete(plate, doc):
    """Requirements live on the part, so FreeCAD's own undo/redo and delete keep them consistent."""
    ok("add_requirement", part="Plate", expr="thickness >= 4")
    assert len(requirements.load(doc)) == 1
    ok("undo")
    assert requirements.load(doc) == []
    ok("redo")
    assert [r["expr"] for r in requirements.load(doc)] == ["thickness >= 4"]
    ok("delete_object", part="Plate")
    assert requirements.load(doc) == []
    ok("undo")
    assert [r["id"] for r in requirements.load(doc)] == ["R1"]
    e = err("set_parameters", part="Plate", values={"thickness": 3})
    assert e["code"] == "REQUIREMENT_VIOLATED"


@pytest.mark.parametrize("expr", ["thickness >= " + "9" * 400, "(" * 200 + "thickness" + ")" * 200 + " > 1"])
def test_pathological_expressions_give_clean_errors(plate, expr):
    """Huge literals / deep nesting must not escape as INTERNAL errors."""
    e = err("add_requirement", part="Plate", expr=expr)
    assert e["code"] in ("INVALID_PARAMS", "REQUIREMENT_VIOLATED")
