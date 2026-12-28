import csv
import gzip
import importlib.util
import io
from pathlib import Path

import pytest

from chargeontheroad.config import Settings
from chargeontheroad.sources import surroundings
from chargeontheroad.sources.france import Group, Site
from chargeontheroad.store import Store
from chargeontheroad.updates import Updater

spec = importlib.util.spec_from_file_location("tool", Path(__file__).parents[2] / "tools" / "surroundings.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

POINT = {"type": "Point", "coordinates": [5.0, 46.001]}
SQUARE = {
    "type": "MultiPolygon",
    "coordinates": [[[[5.01, 46.0], [5.02, 46.0], [5.02, 46.003], [5.01, 46.0]]]],
}


def feature(geometry, **tags):
    return {"geometry": geometry, "properties": tags}


def file(*rows):
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return gzip.compress(out.getvalue().encode())


def test_the_tool_keeps_what_is_worth_knowing():
    assert tool.row(feature(POINT, amenity="fast_food", name="A", brand="Le  Snack")) == (
        *("food", 46.001, 5.0, 46.001, 5.0),
        "Le Snack",
    )
    assert tool.row(feature(SQUARE, highway="services")) == ("area", 46.0, 5.01, 46.003, 5.02, "")
    assert tool.row(feature(POINT, amenity="toilets", access="private")) is None
    assert tool.row(feature(POINT, amenity="bench")) is None


def test_near_a_charger_to_the_edge_of_a_building():
    here, there = (
        Site(i, "A", "N", 46.0, lng, [Group(300, 1)]) for i, lng in (("here", 5.0), ("there", 5.0095))
    )
    content = file(
        ("food", 46.001, 5.0, 46.001, 5.0, "Le Snack"),
        ("shop", 46.0, 5.01, 46.003, 5.02, "Grand Magasin, SA"),  # its middle is 500 m away, its edge 40 m
        ("toilets", 46.004, 5.0, 46.004, 5.0, ""),  # 450 m
        ("area", 46.0, 5.01, 46.003, 5.02, ""),
        ("area", 47.0, 5.0, 47.0, 5.0, ""),
    )
    found, areas = surroundings.around(surroundings.read(content), [here, there])

    assert found == {"here": {"food": ["Le Snack"]}, "there": {"shop": ["Grand Magasin, SA"]}}
    assert areas[0] == pytest.approx((45.9988, 5.0088, 46.0042, 5.0212))
    assert areas[1] == pytest.approx((46.9965, 4.9965, 47.0035, 5.0035))


def test_the_nightly_update_keeps_them(tmp_path, monkeypatch):
    store = Store(tmp_path / "db.sqlite")
    store.replace_sites("france", [Site("a", "A", "N", 46.0, 5.0, [Group(300, 1)])], {})
    updater = Updater(Settings(data_dir=tmp_path), store)
    rows = [("cafe", 46.0, 5.0, 46.0, 5.0, "Chez Lui"), ("area", 46.0, 5.0, 46.0, 5.0, "")]
    monkeypatch.setattr(surroundings, "download", lambda client: file(*rows))

    updater._surroundings(None)
    assert store.amenities(["a", "b"]) == {"a": {"cafe": ["Chez Lui"]}}
    assert store.on_service_area(46.001, 5.001) and not store.on_service_area(46.01, 5.0)

    monkeypatch.setattr(surroundings, "download", lambda client: file(rows[0]))
    with pytest.raises(ValueError, match="area"):
        updater._surroundings(None)
    assert store.on_service_area(46.0, 5.0)  # what was there stays
