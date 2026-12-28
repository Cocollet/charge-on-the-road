# ChargeOnTheRoad

The next EV chargers **on your route**, in the order you will meet them: time to reach them, battery
left on arrival, price per kWh. A web app for one phone, to look at while Waze or Google Maps guides you.

- **On the route, not around you.** Chargers on the other side of the motorway or behind a long detour are left out.
- **The price is shown when it is public**, and says "unknown" otherwise. It is never guessed.
- **It keeps working without a network**: the list, the distances and the battery estimate stay on the phone.
- **As few charges as possible, then the best price.** A cheap charger that would cost one more stop says so,
  and you can change any stop: the rest of the plan follows.
- **How many points are free right now**, where the operator says so.
- **Nothing about your trips is stored on the server.** Route and position live in its memory only.
  Google gets the route, and a public OSRM server points of the motorway when a detour looks long.

The interface is in French. France and Switzerland for now, because their data is open. See the
[milestones](../../milestones) for what comes next.

## Where the data comes from

| Data | Source | Licence |
|---|---|---|
| Chargers in France | [Consolidated IRVE file](https://transport.data.gouv.fr/), transport.data.gouv.fr | Licence Ouverte 2.0 |
| Prices in France | [QualiCharge tariffs](https://www.data.gouv.fr/), data.gouv.fr | Licence Ouverte 2.0 |
| Free points in France | [Dynamic IRVE file](https://transport.data.gouv.fr/), transport.data.gouv.fr | Licence Ouverte 2.0 |
| Chargers, prices and free points in Switzerland | [Charging points for electric cars](https://opendata.swiss/en/dataset/ladestationen-fuer-elektroautos), Swiss Federal Office of Energy and operators | Non-commercial use, source named |
| Franc to euro | European Central Bank reference rate | Source named |
| Names of cities | [GeoNames](https://www.geonames.org/) | CC BY 4.0 |
| Motorway service areas, food, toilets and shops nearby | [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors | ODbL |
| Temperature | [Open-Meteo](https://open-meteo.com/) | CC BY 4.0 |
| Long detours, checked | [OSRM](https://project-osrm.org/), server of [FOSSGIS](https://routing.openstreetmap.de/about.html) | ODbL, one request a second at most |
| Route, traffic, detours, place search | Google Maps Platform, with your own key | Google terms |
| Battery level (optional) | Škoda public API, with your own key | Škoda terms |

Open data is refreshed every night, free points every five minutes while a trip is open. Not every operator
reports to these sources yet. Prices are the public ones, for a payment without subscription.
On 27 December 2026, about half of the French points of 150 kW and more had one.

## Try it

```sh
uv sync
COTR_DEMO=1 uv run uvicorn --factory chargeontheroad.app:create_app
```

Then open <http://localhost:8000>. The demo uses an invented route and needs no key.

## Install

On Debian 13, as root, with `git`, `python3` and [`uv`](https://docs.astral.sh/uv/) in `/usr/local/bin`:

```sh
git clone https://github.com/Cocollet/charge-on-the-road.git /opt/charge-on-the-road
/opt/charge-on-the-road/deploy/update.sh
nano /etc/charge-on-the-road.env      # keys, see deploy/example.env
systemctl restart charge-on-the-road
```

`deploy/update.sh` is also the update command.

⚠️ **The app has no login of its own.** Put it behind a reverse proxy with HTTPS and authentication: whoever
reaches it uses your Google quota and sees your battery level. `/health` can stay open for monitoring.
Browsers only give the position over HTTPS.

The map needs a second Google key, `GOOGLE_MAPS_BROWSER_KEY`. The browser can read it: restrict it to
Maps JavaScript API and to the address of your app. Without it, the app shows the list only.

The app counts its Google requests and stops below the free monthly allowance. Set a quota in the
Google Cloud console too: that is the only real limit.

## Code

| File | Role |
|---|---|
| `chargeontheroad/sources/` | reads the open data |
| `chargeontheroad/trip.py` | from a route to the chargers worth showing |
| `chargeontheroad/tariffs.py` | price of a tariff at a given time |
| `chargeontheroad/google.py`, `vehicle.py`, `weather.py` | outside services |
| `chargeontheroad/static/engine.js` | position, time, battery and charging plan, computed on the phone |
| `chargeontheroad/static/map.js`, `text.js` | the map, the words |
| `chargeontheroad/static/app.js` | the screens |

```sh
uv run pytest && node --test tests/js/*.mjs
uv run --group browser pytest tests/browser -n auto   # the screens, in Chrome
uv run ruff check . && uv run ruff format --check .
```

Ideas and bugs are welcome in the [issues](../../issues). Outside code is not accepted for now.

## Licence

[PolyForm Noncommercial 1.0.0](LICENSE): free to use, change and share, except for any commercial purpose.
This is source-available, not open source in the strict sense. The fonts Inter and Lora keep their own
licence (SIL Open Font License, next to the files). Not affiliated with Google, Waze or Škoda.
