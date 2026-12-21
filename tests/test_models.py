"""Test (de)serializacie mesiacov; models.py nepotrebuje Home Assistant."""

import importlib.util
import json
from datetime import date
from pathlib import Path

_path = Path(__file__).parent.parent / "custom_components" / "magna" / "models.py"
_spec = importlib.util.spec_from_file_location("magna_models", _path)
models = importlib.util.module_from_spec(_spec)
import sys

sys.modules["magna_models"] = models
_spec.loader.exec_module(models)


def test_month_roundtrip_is_json_safe():
    month = models.MagnaMonth(
        month=date(2026, 11, 1),
        total=123.4,
        cost=5.5,
        cost_label="EUR",
        bands={"VT": 100.0, "NT": 23.4},
        daily={"VT": {date(2026, 11, 1): 3.0, date(2026, 11, 2): 4.5}},
    )
    raw = json.loads(json.dumps(models.month_to_dict(month)))
    assert models.month_from_dict(raw) == month


def test_empty_month_roundtrip():
    month = models.MagnaMonth(month=date(2026, 1, 1))
    assert models.month_from_dict(models.month_to_dict(month)) == month


def test_point_roundtrip():
    p = models.MagnaPoint(label="L", kind="consumption", eic="1", code="C")
    assert models.point_from_dict(models.point_to_dict(p)) == p
