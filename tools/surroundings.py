"""OpenStreetMap objects (geojsonseq, from `osmium export`) to the small file that the application reads.

Run every week by .github/workflows/surroundings.yml. One line for each place worth knowing next to a charger:
kind, south, west, north, east, name. No dependency."""

import csv
import gzip
import json
import sys

# our kind -> OpenStreetMap key and values
KINDS = {
    "food": ("amenity", ("restaurant", "fast_food", "food_court")),
    "cafe": ("amenity", ("cafe",)),
    "bakery": ("shop", ("bakery",)),
    "toilets": ("amenity", ("toilets",)),
    "shop": ("shop", ("supermarket", "convenience", "mall", "kiosk")),
    "playground": ("leisure", ("playground",)),
    "hotel": ("tourism", ("hotel", "motel")),
    "area": ("highway", ("services", "rest_area")),
}


def row(feature: dict) -> tuple | None:
    tags = feature.get("properties") or {}
    kind = next((k for k, (key, values) in KINDS.items() if tags.get(key) in values), None)
    if kind is None or tags.get("access") in ("private", "no"):
        return None
    points = list(_points(feature["geometry"]["coordinates"]))
    lngs, lats = [p[0] for p in points], [p[1] for p in points]
    name = " ".join(str(tags.get("brand") or tags.get("name") or "").split())[:40]
    box = (round(v, 5) for v in (min(lats), min(lngs), max(lats), max(lngs)))
    return (kind, *box, name)


def _points(coordinates):
    if isinstance(coordinates[0], int | float):
        yield coordinates
    else:
        for part in coordinates:
            yield from _points(part)


def main(path: str) -> None:
    count = 0
    with gzip.open(path, "wt", newline="") as out:
        write = csv.writer(out).writerow
        for line in sys.stdin:
            found = row(json.loads(line.lstrip("\x1e")))
            if found:
                write(found)
                count += 1
    print(count, "places")
    if count < 100_000:
        sys.exit("far too few: the file is not published")


if __name__ == "__main__":
    main(sys.argv[1])
