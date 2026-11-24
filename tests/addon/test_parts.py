"""Pure validation rules and shape building of aibridge.parts."""
import math

import FreeCAD as App
import pytest

from aibridge import parts


def plate(**kw):
    return {**parts.defaults("plate"), **kw}


def plate_volume(L, W, T, n=0, d=6.6, r=0.0):
    return T * (L * W - n * math.pi * (d / 2) ** 2 - 4 * (r * r - math.pi * r * r / 4))


def test_defaults_are_valid_for_every_kind():
    for kind in parts.KINDS:
        assert parts.validate(kind, parts.defaults(kind)) == []


@pytest.mark.parametrize("params, fragment", [
    (plate(corner_radius=40), "corner_radius 40 mm is too large: must be < 30 mm (half the plate width 60 mm)"),
    (plate(hole_count=3), "hole_count must be 0, 2 or 4, got 3"),
    (plate(hole_count=4, hole_inset=3), "hole_inset must be > 3.3 mm"),
    (plate(hole_count=4, hole_inset=27), "holes overlap along the width"),
    (plate(hole_count=4, corner_radius=20), "hole_inset must be at least 8.2 mm"),
    (plate(thickness=0), "thickness must be greater than 0 mm"),
    (plate(hole_count=2, hole_diameter=0), "hole_diameter must be greater than 0"),
])
def test_plate_validation_messages(params, fragment):
    problems = parts.validate("plate", params)
    assert any(fragment in p for p in problems), problems


def test_corner_hole_suggestion_really_fits():
    bad = plate(hole_count=4, corner_radius=20)
    assert parts.validate("plate", {**bad, "hole_inset": 8.2}) == []


def test_cylinder_and_box_validation():
    cyl = {**parts.defaults("cylinder"), "diameter": 30}
    assert "smaller than the outer diameter 30 mm" in parts.validate("cylinder", {**cyl, "bore_diameter": 30})[0]
    assert "must be < 5 mm" in parts.validate("cylinder", {**cyl, "bore_diameter": 20, "edge_fillet": 5})[0]
    box = {**parts.defaults("box"), "height": 10}
    assert "must be < 5 mm (half the smallest side 10 mm)" in parts.validate("box", {**box, "edge_fillet": 5})[0]


def test_build_plate_volume_matches_analytic():
    shape = parts.build_shape("plate", plate(hole_count=4, corner_radius=5))
    assert shape.isValid()
    assert shape.Volume == pytest.approx(plate_volume(100, 60, 5, n=4, r=5), rel=1e-6)


def test_build_tube_volume():
    shape = parts.build_shape("cylinder", {"diameter": 30, "height": 40, "bore_diameter": 20, "edge_fillet": 0})
    assert shape.Volume == pytest.approx(math.pi * (15 ** 2 - 10 ** 2) * 40, rel=1e-6)


def test_execute_raises_value_error_on_impossible_geometry():
    doc = App.newDocument("Raw")
    obj = parts.create_part(doc, "plate", "Plate", {}, (0, 0, 0))
    doc.recompute()
    assert obj.isValid()
    obj.corner_radius = 40
    doc.recompute()
    assert not obj.isValid()
    assert "corner_radius 40 mm is too large" in obj.Proxy.last_error


def test_create_part_rejects_invalid_params():
    doc = App.newDocument("Raw")
    with pytest.raises(ValueError, match="bore_diameter"):
        parts.create_part(doc, "cylinder", "C", {"bore_diameter": 99}, (0, 0, 0))
    assert doc.Objects == []


def test_features_describe_design_intent():
    doc = App.newDocument("Raw")
    obj = parts.create_part(doc, "plate", "Plate", {"hole_count": 4, "corner_radius": 5}, (0, 0, 0))
    doc.recompute()
    roles = [f["role"] for f in parts.features(obj)]
    assert roles == ["base_plate", "mounting_holes", "rounded_corners"]
    assert parts.features(obj)[1]["description"].startswith("4 × Ø6.6 through, 8 mm from edges")
    assert parts.derived(obj)["hole_edge_clearance"] == pytest.approx(4.7)
