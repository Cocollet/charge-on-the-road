"""Settings, read from the environment. Keys never reach the browser nor the logs."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path("data")
    google_key: str = field(default="", repr=False)
    maps_key: str = ""  # shown to the browser: restrict it to the address of the app and to the map
    skoda_key: str = field(default="", repr=False)
    skoda_vin: str = field(default="", repr=False)
    theme_url: str = ""  # a published theme: manifest.json with its files (tokens.css, logo/, mascots/)
    car_name: str = ""  # shown in the settings, instead of the name the maker gives
    cookie_domain: str = ""  # share the light / dark choice with sister apps, e.g. example.org
    demo: bool = False  # made-up trip, no key needed
    # Monthly ceilings, under the free allowance of each Google price tier (5,000 and 10,000)
    max_traffic_routes: int = 4500
    max_basic_requests: int = 9000

    @classmethod
    def from_env(cls) -> Settings:
        env = os.environ.get
        return cls(
            data_dir=Path(env("COTR_DATA_DIR", "data")),
            google_key=env("GOOGLE_API_KEY", ""),
            maps_key=env("GOOGLE_MAPS_BROWSER_KEY", ""),
            skoda_key=env("SKODA_API_KEY", ""),
            skoda_vin=env("SKODA_VIN", ""),
            theme_url=env("COTR_THEME_URL", "").rstrip("/"),
            car_name=env("COTR_CAR_NAME", ""),
            cookie_domain=env("COTR_COOKIE_DOMAIN", ""),
            demo=env("COTR_DEMO", "") == "1",
        )
