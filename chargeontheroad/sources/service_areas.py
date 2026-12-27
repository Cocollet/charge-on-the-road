"""Motorway service and rest areas, from OpenStreetMap (ODbL)."""

from __future__ import annotations

import httpx

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
# France with its neighbours up to Belgium: the areas do not depend on where prices are known
BOUNDS = "41.3,-5.3,51.6,10.6"
QUERY = f'[out:json][timeout:180];nwr["highway"~"^(services|rest_area)$"]({BOUNDS});out tags bb center;'
MARGIN_DEGREES = 0.0012  # about 100 m: chargers may stand just outside the drawn outline
NODE_DEGREES = 0.0035  # an area drawn as a single point

Box = tuple[float, float, float, float]  # south, west, north, east


def download(client: httpx.Client) -> list[Box]:
    response = client.post(OVERPASS_URL, data={"data": QUERY})
    response.raise_for_status()
    boxes = parse(response.json())
    if not boxes:
        raise ValueError("OpenStreetMap returned no service area")
    return boxes


def parse(payload: dict) -> list[Box]:
    boxes: list[Box] = []
    for element in payload.get("elements") or []:
        bounds = element.get("bounds")
        if bounds:
            m = MARGIN_DEGREES
            boxes.append(
                (bounds["minlat"] - m, bounds["minlon"] - m, bounds["maxlat"] + m, bounds["maxlon"] + m)
            )
        elif "lat" in element and "lon" in element:
            m = NODE_DEGREES
            boxes.append((element["lat"] - m, element["lon"] - m, element["lat"] + m, element["lon"] + m))
    return boxes
