"""Optional theme published elsewhere: a manifest.json listing files and their SHA-256.

The repository ships a neutral look. An instance may set COTR_THEME_URL to wear its own colours, logo
and mascots, which then never enter this repository.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path, PurePosixPath

import httpx

ALLOWED = {".css", ".svg"}


def download(client: httpx.Client, url: str, target: Path) -> None:
    """All or nothing: the previous copy stays until every file is there and matches."""
    manifest = client.get(f"{url}/manifest.json")
    manifest.raise_for_status()
    fresh = target.with_name(target.name + ".new")
    shutil.rmtree(fresh, ignore_errors=True)
    for name, digest in manifest.json()["files"].items():
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or path.suffix not in ALLOWED:
            raise ValueError(f"file refused in the theme: {name}")
        response = client.get(f"{url}/{name}")
        response.raise_for_status()
        if hashlib.sha256(response.content).hexdigest() != digest:
            raise ValueError(f"file altered in the theme: {name}")
        destination = fresh / Path(*path.parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(response.content)
    shutil.rmtree(target, ignore_errors=True)
    fresh.rename(target)
