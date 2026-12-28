"""Google Routes and Places. Results are used for the trip in progress and never written to disk."""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from .geo import Point, RouteLine, decode_polyline
from .store import Store

log = logging.getLogger(__name__)

REFUSALS = {
    "SERVICE_DISABLED": "Une API Google n’est pas activée dans le projet (Routes API ou Places API New).",
    "API_KEY_SERVICE_BLOCKED": "La clé Google n’autorise pas cette API (Routes API ou Places API New).",
    "API_KEY_INVALID": "La clé Google n’est pas valide.",
    "API_KEY_IP_ADDRESS_BLOCKED": "La clé Google refuse l’adresse IP du serveur.",
    "API_KEY_HTTP_REFERRER_BLOCKED": "La clé Google est limitée à des sites web, pas à un serveur.",
    "BILLING_DISABLED": "La facturation n’est pas activée sur le projet Google.",
    "RATE_LIMIT_EXCEEDED": "Quota Google atteint pour aujourd’hui.",
}

ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
PAUSE_S = 600  # once the daily quota is reached, detours wait: no point in asking again each time
PLACES_URL = "https://places.googleapis.com/v1/places:autocomplete"


class GoogleError(Exception):
    """Google could not answer; the message is safe to show."""


@dataclass
class Route:
    line: RouteLine
    seconds: float  # with traffic
    profile: list[tuple[float, float]]  # metres from the start, seconds from the start with traffic
    destination: Point
    name: str = ""  # the main roads, as Google names the route

    def seconds_at(self, along_m: float) -> float:
        previous = self.profile[0]
        for current in self.profile[1:]:
            if along_m <= current[0]:
                span = current[0] - previous[0]
                ratio = (along_m - previous[0]) / span if span else 1.0
                return previous[1] + (current[1] - previous[1]) * ratio
            previous = current
        return self.profile[-1][1]


@dataclass(frozen=True)
class Place:
    id: str
    name: str
    detail: str


class Google:
    def __init__(self, client: httpx.AsyncClient, key: str, store: Store, max_traffic: int, max_basic: int):
        self._client = client
        self._key = key
        self._store = store
        self._max_traffic = max_traffic
        self._max_basic = max_basic
        self._paused_until = 0.0

    async def routes(
        self, origin: dict, destination: dict, heading: int | None = None, departure: datetime | None = None
    ) -> list[Route]:
        """Up to three routes with traffic, now or at the departure time, the one Google prefers first.
        Both ends: {"placeId": …} or {"lat": …, "lng": …}."""
        start = _end(origin)
        if heading is not None and "location" in start:
            start["location"]["heading"] = heading
        body = {
            "origin": start,
            "destination": _end(destination),
            "travelMode": "DRIVE",
            "routingPreference": "TRAFFIC_AWARE",
            "computeAlternativeRoutes": True,
            "languageCode": "fr",
        }
        if departure:
            body["departureTime"] = departure.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        fields = (
            "routes.duration,routes.description,routes.polyline.encodedPolyline,"
            "routes.legs.steps.distanceMeters,routes.legs.steps.staticDuration"
        )
        data = await self._post(ROUTES_URL, body, fields, "traffic", self._max_traffic)
        routes = [r for r in data.get("routes") or [] if (r.get("polyline") or {}).get("encodedPolyline")]
        if not routes:
            raise GoogleError("Aucun itinéraire trouvé vers cette destination.")
        return [parse_route(r) for r in routes]

    async def seconds_via(
        self, start: Point, stop: Point | None, end: Point, headings: tuple[int, int] | None = None
    ) -> float | None:
        """Driving time start → end, through the stop if any, without traffic; None if there is no route.
        `headings`, at both ends: on the carriageway followed, and the stop on a road where a car can stop,
        never on the motorway itself. Dearer."""
        if time.monotonic() < self._paused_until:
            raise GoogleError(REFUSALS["RATE_LIMIT_EXCEEDED"])
        waypoint, origin, destination = _waypoint(stop) if stop else None, _waypoint(start), _waypoint(end)
        if headings:
            origin["location"]["heading"], destination["location"]["heading"] = headings
            if waypoint:
                waypoint["vehicleStopover"] = True
        body = {
            "origin": origin,
            "destination": destination,
            "intermediates": [waypoint] if waypoint else [],
            "travelMode": "DRIVE",
            "routingPreference": "TRAFFIC_UNAWARE",
        }
        data = await self._post(ROUTES_URL, body, "routes.duration", *self._tier(headings is not None))
        routes = data.get("routes")
        return _seconds(routes[0].get("duration")) if routes else None

    def _tier(self, advanced: bool) -> tuple[str, int]:
        """Options of a waypoint may be billed as an advanced request: counted as such, to be safe."""
        return ("traffic", self._max_traffic) if advanced else ("basic", self._max_basic)

    async def places(self, text: str, near: Point | None, session: str) -> list[Place]:
        body: dict = {"input": text, "languageCode": "fr", "sessionToken": session}
        if near:
            circle = {"center": {"latitude": near[0], "longitude": near[1]}, "radius": 50_000}
            body["locationBias"] = {"circle": circle}
        fields = "suggestions.placePrediction.placeId,suggestions.placePrediction.structuredFormat"
        data = await self._post(PLACES_URL, body, fields, "places", self._max_basic)
        found = []
        for suggestion in data.get("suggestions") or []:
            prediction = suggestion.get("placePrediction") or {}
            layout = prediction.get("structuredFormat") or {}
            name = (layout.get("mainText") or {}).get("text")
            if prediction.get("placeId") and name:
                found.append(
                    Place(prediction["placeId"], name, (layout.get("secondaryText") or {}).get("text", ""))
                )
        return found

    async def _post(self, url: str, body: dict, fields: str, kind: str, ceiling: int) -> dict:
        if not self._key:
            raise GoogleError("La clé Google n’est pas configurée sur le serveur.")
        if not self._store.count_request(kind, ceiling):
            raise GoogleError("Plafond mensuel de calculs atteint.")
        try:
            response = await self._client.post(
                url, json=body, headers={"X-Goog-Api-Key": self._key, "X-Goog-FieldMask": fields}
            )
        except httpx.HTTPError as error:
            raise GoogleError("Google ne répond pas.") from error
        if response.status_code != 200:
            reason = _reason(response)
            log.warning(
                "google refused a %s request: %s %s", kind, response.status_code, reason or "no reason"
            )
            if reason == "RATE_LIMIT_EXCEEDED" and kind != "places":
                self._paused_until = time.monotonic() + PAUSE_S
            raise GoogleError(REFUSALS.get(reason) or f"Google a refusé la demande ({response.status_code}).")
        return response.json()


def _reason(response: httpx.Response) -> str | None:
    """Google's code for the refusal. Its message stays out: it can name the project or the key."""
    try:
        details = response.json()["error"].get("details") or []
        reasons = [d["reason"] for d in details if re.fullmatch(r"[A-Z_]{3,60}", str(d.get("reason")))]
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return reasons[0] if reasons else None


def parse_route(data: dict) -> Route:
    line = RouteLine(decode_polyline(data["polyline"]["encodedPolyline"]))
    seconds = _seconds(data.get("duration")) or 0.0
    # Steps only carry the time without traffic: the delay is spread over the whole route
    steps = [
        (float(step.get("distanceMeters") or 0), _seconds(step.get("staticDuration")) or 0.0)
        for leg in data.get("legs") or []
        for step in leg.get("steps") or []
    ]
    metres, static = sum(s[0] for s in steps), sum(s[1] for s in steps)
    profile = [(0.0, 0.0)]
    if metres and static:
        done_m = done_s = 0.0
        for step_m, step_s in steps:
            done_m, done_s = done_m + step_m, done_s + step_s
            profile.append((done_m / metres * line.length_m, done_s / static * seconds))
    else:
        profile.append((line.length_m, seconds))
    return Route(line, seconds, profile, line.points[-1], str(data.get("description") or "")[:60])


def _end(place: dict) -> dict:
    if place.get("placeId"):
        return {"placeId": place["placeId"]}
    return _waypoint((place["lat"], place["lng"]))


def _waypoint(point: Point) -> dict:
    return {"location": {"latLng": {"latitude": point[0], "longitude": point[1]}}}


def _seconds(value: str | None) -> float | None:
    try:
        return float((value or "").removesuffix("s"))
    except ValueError:
        return None
