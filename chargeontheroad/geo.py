"""Geometry on a route: decoding, distances, position of a point along the line."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass

EARTH_RADIUS_M = 6_371_000
CELL_DEGREES = 0.05  # grid used to look only at the segments near a point

Point = tuple[float, float]  # latitude, longitude


def distance_m(a: Point, b: Point) -> float:
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(h))


def bearing(a: Point, b: Point) -> float:
    """Direction from a to b, in degrees clockwise from north."""
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    y = math.sin(lng2 - lng1) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(lng2 - lng1)
    return math.degrees(math.atan2(y, x)) % 360


def decode_polyline(encoded: str) -> list[Point]:
    """Google's encoded polyline format, precision 5."""
    points: list[Point] = []
    values = [0, 0]
    index = 0
    while index < len(encoded):
        for axis in (0, 1):
            shift = result = 0
            while True:
                byte = ord(encoded[index]) - 63
                index += 1
                result |= (byte & 0x1F) << shift
                shift += 5
                if byte < 0x20:
                    break
            values[axis] += ~(result >> 1) if result & 1 else result >> 1
        points.append((values[0] / 1e5, values[1] / 1e5))
    return points


@dataclass(frozen=True)
class Projection:
    along_m: float  # distance from the start of the route
    offset_m: float  # distance from the route


class RouteLine:
    """A route as a line, with the distance from its start at every vertex."""

    def __init__(self, points: list[Point]):
        if len(points) < 2:
            raise ValueError("a route needs at least two points")
        self.points = points
        self.cumulative = [0.0]
        for a, b in zip(points, points[1:], strict=False):
            self.cumulative.append(self.cumulative[-1] + distance_m(a, b))
        self._grid: dict[tuple[int, int], list[int]] = defaultdict(list)
        for i, (a, b) in enumerate(zip(points, points[1:], strict=False)):
            for cell in _cells(a, b):
                self._grid[cell].append(i)

    @property
    def length_m(self) -> float:
        return self.cumulative[-1]

    def project(self, point: Point) -> Projection | None:
        """Nearest place on the route, or None when the point is more than a grid cell away."""
        row, column = _cell(point)
        candidates = {
            i for dr in (-1, 0, 1) for dc in (-1, 0, 1) for i in self._grid.get((row + dr, column + dc), ())
        }
        best: Projection | None = None
        for i in candidates:
            found = self._project_on_segment(point, i)
            if best is None or found.offset_m < best.offset_m:
                best = found
        return best

    def at(self, along_m: float) -> Point:
        """The point at this distance from the start, clamped to the route."""
        along_m = min(max(along_m, 0.0), self.length_m)
        i = min(bisect_right(self.cumulative, along_m), len(self.points) - 1)
        start, end = self.cumulative[i - 1], self.cumulative[i]
        ratio = (along_m - start) / (end - start) if end > start else 0.0
        a, b = self.points[i - 1], self.points[i]
        return a[0] + (b[0] - a[0]) * ratio, a[1] + (b[1] - a[1]) * ratio

    def simplified(self, tolerance_m: float) -> list[Point]:
        """Fewer points for the phone, never further than the tolerance from the route."""
        keep = {0, len(self.points) - 1}
        stack = [(0, len(self.points) - 1)]
        while stack:
            first, last = stack.pop()
            worst, worst_offset = None, tolerance_m
            for i in range(first + 1, last):
                offset = _segment_offset(self.points[i], self.points[first], self.points[last])[0]
                if offset > worst_offset:
                    worst, worst_offset = i, offset
            if worst is not None:
                keep.add(worst)
                stack += [(first, worst), (worst, last)]
        return [self.points[i] for i in sorted(keep)]

    def _project_on_segment(self, point: Point, i: int) -> Projection:
        offset, ratio = _segment_offset(point, self.points[i], self.points[i + 1])
        length = self.cumulative[i + 1] - self.cumulative[i]
        return Projection(self.cumulative[i] + ratio * length, offset)


def _segment_offset(point: Point, a: Point, b: Point) -> tuple[float, float]:
    """Distance from the segment and position on it (0 to 1), on a local flat plane."""
    scale = math.cos(math.radians(point[0]))
    metre = math.radians(1) * EARTH_RADIUS_M
    ax, ay = (a[1] - point[1]) * scale * metre, (a[0] - point[0]) * metre
    bx, by = (b[1] - point[1]) * scale * metre, (b[0] - point[0]) * metre
    dx, dy = bx - ax, by - ay
    squared = dx * dx + dy * dy
    ratio = min(max(-(ax * dx + ay * dy) / squared, 0.0), 1.0) if squared else 0.0
    return math.hypot(ax + ratio * dx, ay + ratio * dy), ratio


def _cell(point: Point) -> tuple[int, int]:
    return math.floor(point[0] / CELL_DEGREES), math.floor(point[1] / CELL_DEGREES)


def _cells(a: Point, b: Point) -> set[tuple[int, int]]:
    steps = max(1, math.ceil(max(abs(a[0] - b[0]), abs(a[1] - b[1])) / (CELL_DEGREES / 2)))
    return {
        _cell((a[0] + (b[0] - a[0]) * k / steps, a[1] + (b[1] - a[1]) * k / steps)) for k in range(steps + 1)
    }
