import pytest

from chargeontheroad.osrm import Way, parse, url

WAYS = [
    Way((48.2, 7.4), 5, (48.23, 7.41), (48.26, 7.42), 20),
    Way((48.2, 7.4), 5, (48.24, 7.42), (48.26, 7.42), 20),
]
# start, first stop, end, second stop
TABLE = [[0, 148.4, 194.6, 90], [0, 0, 243, 0], [0, 0, 0, 0], [0, 0, 110, 0]]


def answer(table=TABLE, distances=(1, 2, 3, 4)):
    return {"durations": table, "sources": [{"distance": d} for d in distances]}


def test_each_point_is_asked_once_with_the_direction_of_travel():
    places, query = url(WAYS).split("/")[-1].split("?")
    assert places.split(";") == [
        "7.400000,48.200000",
        "7.410000,48.230000",
        "7.420000,48.260000",
        "7.420000,48.240000",
    ]
    assert query.endswith("bearings=5,45;0,180;20,45;0,180")


def test_the_way_there_and_back_against_the_direct_one():
    first, second = parse(answer(), WAYS)
    assert first == pytest.approx(196.8)
    assert second is None  # five seconds: placed on the motorway itself


def test_a_point_put_on_a_road_far_away_says_nothing():
    assert parse(answer(distances=(1, 400, 3, 4)), WAYS)[0] is None
    assert parse(answer([[None] * 4] * 4), WAYS) == [None, None]
