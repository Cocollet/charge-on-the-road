import pytest

from chargeontheroad.geo import RouteLine, bearing, decode_polyline, distance_m


def test_decodes_googles_own_example():
    assert decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@") == [
        (38.5, -120.2),
        (40.7, -120.95),
        (43.252, -126.453),
    ]


def test_projects_a_point_on_the_route():
    line = RouteLine([(46.0, 6.0), (46.5, 6.0), (47.0, 6.0)])
    place = line.project((46.6, 6.01))

    assert place.along_m == pytest.approx(distance_m((46.0, 6.0), (46.6, 6.0)), rel=1e-3)
    assert place.offset_m == pytest.approx(765, abs=5)


def test_finds_a_place_in_the_middle_of_a_long_segment():
    assert RouteLine([(46.0, 6.0), (48.0, 8.0)]).project((47.0, 7.0)).offset_m < 700


def test_a_point_far_from_the_route_has_no_projection():
    assert RouteLine([(46.0, 6.0), (47.0, 6.0)]).project((46.5, 8.0)) is None


def test_gives_the_point_at_a_distance_and_stays_on_the_route():
    line = RouteLine([(46.0, 6.0), (47.0, 6.0)])

    assert line.at(line.length_m / 2) == pytest.approx((46.5, 6.0))
    assert line.at(-10) == (46.0, 6.0)
    assert line.at(line.length_m + 10) == pytest.approx((47.0, 6.0))


def test_simplifies_without_leaving_the_route():
    points = [(46 + i / 1000, 6 + (0.00001 if i % 2 else 0)) for i in range(500)] + [(46.499, 6.2)]
    short = RouteLine(points).simplified(60)

    assert len(short) == 3
    assert short[0] == points[0] and short[-1] == points[-1]


def test_bearing():
    assert bearing((46.0, 6.0), (47.0, 6.0)) == pytest.approx(0)
    assert bearing((46.0, 6.0), (46.0, 7.0)) == pytest.approx(90, abs=1)
