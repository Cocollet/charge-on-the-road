"""Outside temperature from Open-Meteo (CC BY 4.0): a first consumption, until the car shows its own."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx

URL = "https://api.open-meteo.com/v1/forecast"

COLD_C, MILD_C = 5.0, 20.0
COLD_PER_100KM, MILD_PER_100KM = 29.0, 23.0  # battery percent, large electric SUV on the motorway


async def temperature(
    client: httpx.AsyncClient, lat: float, lng: float, when: datetime | None = None
) -> float | None:
    """Now, or forecast for a departure in the coming days."""
    # rounded to about 10 km: the exact position is nobody's business
    params = {"latitude": round(lat, 1), "longitude": round(lng, 1)}
    if when is None:
        params["current"] = "temperature_2m"
    else:
        hour = when.astimezone(UTC).strftime("%Y-%m-%dT%H:00")
        params |= {"hourly": "temperature_2m", "start_hour": hour, "end_hour": hour}
    try:
        response = await client.get(URL, params=params, timeout=5)
        response.raise_for_status()
        answer = response.json()
        value = answer["hourly"]["temperature_2m"][0] if when else answer["current"]["temperature_2m"]
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
        return None
    return float(value) if isinstance(value, int | float) else None


def consumption(celsius: float | None) -> float:
    """Battery percent for 100 km. Unknown temperature: the cold value, so as not to promise too much."""
    if celsius is None:
        return COLD_PER_100KM
    ratio = min(max((celsius - COLD_C) / (MILD_C - COLD_C), 0.0), 1.0)
    return round(COLD_PER_100KM + (MILD_PER_100KM - COLD_PER_100KM) * ratio, 1)
