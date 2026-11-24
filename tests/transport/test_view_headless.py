"""get_view registration and parameter checks without a GUI."""
from __future__ import annotations

import pytest

from aibridge import protocol, registry, view


def test_registered_as_gui_only():
    spec = registry.get("get_view")
    assert spec is not None and spec.gui_only and spec.needs_document and not spec.mutating


@pytest.mark.parametrize("params", [{"direction": "diagonal"}, {"width": 10}, {"height": 5000},
                                    {"width": "big"}, {"width": 800.5}, {"fit": "yes"}])
def test_bad_params_rejected_before_touching_gui(params):
    with pytest.raises(protocol.BridgeError) as exc:
        view.get_view(params)
    assert exc.value.code == protocol.INVALID_PARAMS


def test_headless_needs_gui():
    pytest.importorskip("FreeCAD")
    with pytest.raises(protocol.BridgeError) as exc:
        view.get_view({})
    assert exc.value.code == protocol.GUI_REQUIRED
