from chargeontheroad.cities import name_routes
from chargeontheroad.geo import RouteLine


def test_routes_are_named_after_the_cities_only_they_go_by():
    start, end = (46.1, 7.07), (49.7, 5.8)
    east = RouteLine([start, (46.95, 7.45), (47.56, 7.58), (48.57, 7.75), (49.12, 6.18), end])
    west = RouteLine([start, (46.52, 6.63), (47.24, 6.02), (48.69, 6.18), (49.12, 6.18), end])

    assert name_routes([east, west]) == ["Bâle, Strasbourg", "Lausanne, Besançon"]
    assert name_routes([RouteLine([(46.0, 0.0), (46.1, 0.1)])]) == [""]
