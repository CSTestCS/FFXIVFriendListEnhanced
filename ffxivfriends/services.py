"""Higher level operations used by the UI (run in background threads)."""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import lodestone
from .db import app_data_dir


def lodestone_fields(name: str, world: str, lodestone_id: str = "", images_dir: Path | None = None) -> dict:
    """Find a character on the Lodestone and return friend fields to store."""
    images_dir = images_dir or (app_data_dir() / "images")
    if not lodestone_id:
        hit = lodestone.find_character(name, world)
        if hit is None:
            raise lodestone.LodestoneError(f"No character named '{name}' found on {world or 'any world'}")
        lodestone_id = hit.lodestone_id
    info = lodestone.fetch_character(lodestone_id)
    avatar_path = ""
    if info.avatar_url:
        dest = images_dir / f"lodestone_{lodestone_id}.jpg"
        try:
            lodestone.download(info.avatar_url, str(dest))
            avatar_path = str(dest)
        except Exception:  # noqa: BLE001 - picture is optional
            avatar_path = str(dest) if dest.exists() else ""
    return {
        "name": info.name or name,
        "world": info.world or world,
        "lodestone_id": lodestone_id,
        "title": info.title,
        "race": info.race,
        "clan": info.clan,
        "gender": info.gender,
        "nameday": info.nameday,
        "guardian": info.guardian,
        "city_state": info.city_state,
        "grand_company": info.grand_company,
        "fc_name": info.fc_name,
        "fc_id": info.fc_id,
        "active_job": info.active_job,
        "active_level": info.active_level,
        "jobs_json": json.dumps(info.jobs),
        "bio": info.bio,
        "avatar_url": info.avatar_url,
        "portrait_url": info.portrait_url,
        "avatar_path": avatar_path,
        "lodestone_updated_at": time.time(),
        "lodestone_error": "",
    }


def search_candidates(name: str, world: str) -> list[lodestone.SearchResult]:
    return lodestone.search(name, world)
