"""Web server: the page, and the few calls that need a key or the open data."""

from __future__ import annotations

import hashlib
import html
import json
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime, BaseModel, Field

from . import demo, trip, weather
from .config import Settings
from .google import Google, GoogleError, Route
from .sources.amenities import Amenities
from .sources.availability import Availability
from .store import Store
from .tariffs import Price
from .updates import AGENT, Updater
from .vehicle import Skoda, Vehicle

STATIC = Path(__file__).parent / "static"
LINE_TOLERANCE_M = 60
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
        "connect-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Permissions-Policy": "geolocation=(self), screen-wake-lock=(self)",
}

# With the map: Google's own recommendation for a page that shows Google Maps
MAP_POLICY = (
    "default-src 'none'; script-src 'self' 'nonce-NONCE' 'strict-dynamic' 'unsafe-eval' blob:; "
    "style-src 'self' 'nonce-NONCE' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' https://*.googleapis.com https://*.gstatic.com https://*.google.com "
    "https://*.googleusercontent.com data:; "
    "connect-src 'self' https://*.googleapis.com https://*.google.com https://*.gstatic.com data: blob:; "
    "manifest-src 'self'; worker-src 'self' blob:; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)


class Position(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class Place(BaseModel):
    placeId: str | None = Field(default=None, max_length=300)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)


class TripRequest(BaseModel):
    origin: Place
    heading: int | None = Field(default=None, ge=0, le=360)
    destination: Place
    minPowerKw: float = Field(default=150, ge=50, le=400)
    departure: AwareDatetime | None = None


class SitesRequest(BaseModel):
    ids: list[str] = Field(max_length=80)


class StatusRequest(SitesRequest):
    minPowerKw: float = Field(default=150, ge=50, le=400)


class PlacesRequest(BaseModel):
    text: str = Field(min_length=2, max_length=200)
    session: str = Field(min_length=8, max_length=64)
    near: Position | None = None


def create_app(
    settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # httpx logs every URL, and Škoda's holds the VIN
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = settings or Settings.from_env()
    store = Store(settings.data_dir / "chargers.sqlite")
    client = httpx.AsyncClient(timeout=20, transport=transport)
    google = Google(
        client, settings.google_key, store, settings.max_traffic_routes, settings.max_basic_requests
    )
    vehicle: Vehicle | None = None
    if settings.skoda_key and settings.skoda_vin:
        vehicle = Skoda(client, settings.skoda_key, settings.skoda_vin)
    detours, trips = trip.DetourCache(), trip.Trips()
    amenities, availability = Amenities(client, AGENT), Availability(client, AGENT)
    if settings.demo:
        demo.fill(store)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        updater = None
        if not settings.demo and transport is None:
            updater = Updater(settings, store)
            updater.start()
        yield
        if updater:
            updater.stop()
        await client.aclose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(GoogleError)
    async def google_error(_: Request, error: GoogleError):
        return JSONResponse({"error": str(error)}, status_code=503)

    @app.get("/health", response_class=PlainTextResponse)
    async def health() -> str:
        return "ok"

    @app.get("/", response_class=HTMLResponse)
    async def page(request: Request) -> HTMLResponse:
        nonce = secrets.token_urlsafe(16)
        page = render_page(settings, request.cookies.get("cc-theme") == "light", nonce)
        if not settings.maps_key:
            return HTMLResponse(page)
        # Google limits the key of the map to this address, which the browser then has to tell
        headers = {"Content-Security-Policy": MAP_POLICY.replace("NONCE", nonce), "Referrer-Policy": "origin"}
        return HTMLResponse(page, headers=headers)

    @app.get("/manifest.webmanifest")
    async def manifest() -> Response:
        icon = "/theme/logo/favicon.svg" if has_theme(settings) else "/static/icon.svg"
        content = {
            "name": "ChargeOnTheRoad",
            "short_name": "OnTheRoad",
            "lang": "fr",
            "start_url": "/",
            "display": "standalone",
            "background_color": "#121212",
            "theme_color": "#121212",
            "icons": [{"src": icon, "sizes": "any", "type": "image/svg+xml"}],
            "share_target": {
                "action": "/share",
                "method": "POST",
                "enctype": "multipart/form-data",
                "params": {"title": "title", "text": "text", "url": "url"},
            },
        }
        return Response(json.dumps(content), media_type="application/manifest+json")

    @app.get("/sw.js")
    async def service_worker() -> Response:
        """Served from the root so that it covers the whole site; its version follows the files."""
        script = (STATIC / "sw.js").read_text().replace("__VERSION__", static_version(settings))
        return Response(script, media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.post("/share")
    async def share() -> Response:
        """Normally answered on the phone by the service worker, which keeps the shared text there."""
        return RedirectResponse("/", status_code=303)

    @app.get("/theme/{path:path}")
    async def theme_file(path: str) -> Response:
        root = (settings.data_dir / "theme").resolve()
        file = (root / path).resolve()
        if not file.is_relative_to(root) or not file.is_file():
            return PlainTextResponse("not found", status_code=404)
        return FileResponse(file)

    @app.post("/api/places")
    async def places(query: PlacesRequest) -> dict:
        if settings.demo:
            return {"places": demo.PLACES}
        near = (query.near.lat, query.near.lng) if query.near else None
        found = await google.places(query.text, near, query.session)
        return {"places": [vars(p) for p in found]}

    @app.get("/api/battery")
    async def battery() -> dict:
        if settings.demo:
            return demo.battery()
        level = await vehicle.battery() if vehicle else None
        name = settings.car_name or (vehicle.name if vehicle else None)
        measured = level.measured_at.isoformat() if level and level.measured_at else None
        return {
            "connected": vehicle is not None,
            "name": name,
            "percent": level.percent if level else None,
            "measuredAt": measured,
        }

    @app.post("/api/trip")
    async def plan(query: TripRequest) -> dict:
        """The possible routes and their chargers. A detour not measured yet is an estimate."""
        for place, missing in (
            (query.origin, "Départ manquant."),
            (query.destination, "Destination manquante."),
        ):
            if not place.placeId and (place.lat is None or place.lng is None):
                return JSONResponse({"error": missing}, status_code=422)
        now = datetime.now(UTC)
        later = query.departure if query.departure and query.departure > now + timedelta(minutes=2) else None
        if later and later > now + timedelta(days=60):
            return JSONResponse({"error": "Départ trop lointain."}, status_code=422)
        if settings.demo:
            routes = demo.routes()
        else:
            heading = query.heading % 360 if query.heading is not None else None
            routes = await google.routes(
                query.origin.model_dump(exclude_none=True),
                query.destination.model_dump(exclude_none=True),
                heading,
                later,
            )
        planned = trip.prepare(routes, store, query.minPowerKw, later or now)
        celsius = (
            5.0 if settings.demo else await weather.temperature(client, *routes[0].line.points[0], later)
        )
        return {
            "id": trips.add(planned),
            "calculatedAt": now.isoformat(),
            "departure": later.isoformat() if later else None,
            "destination": dict(zip(("lat", "lng"), routes[0].destination, strict=True)),
            "celsius": celsius,
            "consumption": weather.consumption(celsius),
            "routes": [
                {
                    **route_answer(route, trip.stops(planned, i, store, detours)),
                    "cities": planned.names[i],
                }
                for i, route in enumerate(routes)
            ],
        }

    @app.post("/api/trip/{trip_id}/{index}")
    async def route_detours(trip_id: str, index: int, query: SitesRequest) -> dict:
        planned = trips.get(trip_id, index)
        if planned is None:
            return JSONResponse({"error": "Trajet à recalculer."}, status_code=404)
        source = demo if settings.demo else google
        problem = await trip.measure_detours(planned, index, query.ids, source, detours)
        found = {
            s.id: round(s.detour_seconds) for s in trip.stops(planned, index, store, detours) if s.measured
        }
        return {"detours": found, "problem": problem}

    @app.post("/api/status")
    async def status(query: StatusRequest) -> dict:
        """How many points are free right now, for the sites where that is known."""
        sites = store.sites(query.ids)
        if settings.demo:
            return {"status": demo.status(sites)}
        return {"status": await availability.of(sites, query.minPowerKw)}

    @app.post("/api/trip/{trip_id}/{index}/amenities")
    async def route_amenities(trip_id: str, index: int, query: SitesRequest) -> dict:
        planned = trips.get(trip_id, index)
        if planned is None:
            return JSONResponse({"error": "Trajet à recalculer."}, status_code=404)
        wanted = set(query.ids)
        sites = [c.site for c in planned.candidates[index] if c.site.id in wanted]
        return {"amenities": demo.amenities(sites) if settings.demo else await amenities.around(sites)}

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def route_answer(route: Route, stops: list[trip.Stop]) -> dict:
    return {
        "name": route.name,
        "lengthM": round(route.line.length_m),
        "seconds": round(route.seconds),
        "line": [[round(lat, 5), round(lng, 5)] for lat, lng in route.line.simplified(LINE_TOLERANCE_M)],
        "profile": [[round(m), round(s)] for m, s in route.profile],
        "stops": [stop_answer(s) for s in stops],
    }


def stop_answer(s: trip.Stop) -> dict:
    return {
        "id": s.id,
        "name": s.name,
        "network": s.network,
        "town": s.town,
        "lat": s.lat,
        "lng": s.lng,
        "alongM": round(s.along_m),
        "detourSeconds": round(s.detour_seconds),
        "estimateSeconds": round(s.estimate_seconds),
        "measured": s.measured,
        "powerKw": round(s.power_kw),
        "points": s.points,
        "onServiceArea": s.on_service_area,
        "euros": s.euros,
        "prices": [price_answer(moment, price) for moment, price in s.prices],
    }


def price_answer(moment: datetime, price: Price | None) -> dict:
    answer: dict = {"from": round(moment.timestamp()), "price": price.per_kwh if price else None}
    if price and price.currency != "EUR":
        answer["currency"] = price.currency
    if price and price.fees:
        answer["fees"] = [
            {
                "kind": f.kind,
                "amount": f.amount,
                "from": f.from_minute,
                "to": f.to_minute,
                "percent": f.from_percent,
            }
            for f in price.fees
        ]
    return answer


def has_theme(settings: Settings) -> bool:
    return (settings.data_dir / "theme" / "tokens.css").is_file()


def render_page(settings: Settings, light: bool, nonce: str) -> str:
    page = (STATIC / "index.html").read_text()
    themed = has_theme(settings)
    values = {
        "THEME_ATTRIBUTE": ' data-theme="light"' if light else "",
        "THEME_STYLES": '<link rel="stylesheet" href="/theme/tokens.css">' if themed else "",
        "ICON": "/theme/logo/favicon.svg" if themed else "/static/icon.svg",
        "COOKIE_DOMAIN": settings.cookie_domain,
        "MAPS_KEY": settings.maps_key,
        "NONCE": nonce,
    }
    for name, value in values.items():
        page = page.replace("{{" + name + "}}", value if value.startswith((" ", "<")) else html.escape(value))
    return page


def static_version(settings: Settings) -> str:
    digest = hashlib.sha256()
    folders = [STATIC, settings.data_dir / "theme"]
    for file in sorted(f for folder in folders if folder.is_dir() for f in folder.rglob("*") if f.is_file()):
        digest.update(file.read_bytes())
    return digest.hexdigest()[:12]
