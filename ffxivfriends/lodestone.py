"""Read-only scraping of the public Lodestone website (no login, no game access).

Requests are throttled to be polite to Square Enix's servers.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode

import requests
from bs4 import BeautifulSoup

BASE = "https://na.finalfantasyxiv.com"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) FFXIVFriendListEnhanced/1.0"
_MIN_INTERVAL = 1.5  # seconds between requests
_lock = threading.Lock()
_last_request = 0.0


class LodestoneError(Exception):
    pass


@dataclass
class SearchResult:
    lodestone_id: str
    name: str
    world: str
    data_center: str
    avatar_url: str


@dataclass
class CharacterInfo:
    lodestone_id: str = ""
    name: str = ""
    world: str = ""
    data_center: str = ""
    title: str = ""
    race: str = ""
    clan: str = ""
    gender: str = ""
    nameday: str = ""
    guardian: str = ""
    city_state: str = ""
    grand_company: str = ""
    fc_name: str = ""
    fc_id: str = ""
    active_job: str = ""
    active_level: int = 0
    jobs: dict[str, int] = field(default_factory=dict)
    bio: str = ""
    avatar_url: str = ""
    portrait_url: str = ""


def _get(url: str, session: requests.Session | None = None) -> str:
    global _last_request
    with _lock:
        wait = _MIN_INTERVAL - (time.time() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.time()
    s = session or requests
    try:
        r = s.get(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US"}, timeout=20)
    except requests.RequestException as e:
        raise LodestoneError(f"Network error: {e}") from e
    if r.status_code == 404:
        raise LodestoneError("Not found on the Lodestone (404)")
    if r.status_code == 503:
        raise LodestoneError("The Lodestone is under maintenance (503)")
    if r.status_code != 200:
        raise LodestoneError(f"Lodestone returned HTTP {r.status_code}")
    return r.text


def _split_world(text: str) -> tuple[str, str]:
    # "Gilgamesh [Aether]" (sometimes with non-breaking spaces)
    t = text.replace("\xa0", " ").strip()
    m = re.match(r"(.+?)\s*\[(.+?)\]", t)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return t, ""


_BASE_CLASSES = {
    "Gladiator", "Pugilist", "Marauder", "Lancer", "Archer", "Rogue",
    "Conjurer", "Thaumaturge", "Arcanist",
}


# ---------------------------------------------------------------- search
def parse_search(html: str) -> list[SearchResult]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for entry in soup.select("div.entry a.entry__link"):
        href = entry.get("href", "")
        m = re.search(r"/lodestone/character/(\d+)/", href)
        name_el = entry.select_one(".entry__name")
        if not m or not name_el:
            continue
        world_el = entry.select_one(".entry__world")
        world, dc = _split_world(world_el.get_text(strip=True)) if world_el else ("", "")
        img = entry.select_one(".entry__chara__face img")
        out.append(
            SearchResult(
                lodestone_id=m.group(1),
                name=name_el.get_text(strip=True),
                world=world,
                data_center=dc,
                avatar_url=img.get("src", "") if img else "",
            )
        )
    return out


def search(name: str, world: str = "") -> list[SearchResult]:
    params = {"q": f'"{name.strip()}"'}
    if world:
        params["worldname"] = world.strip()
    html = _get(f"{BASE}/lodestone/character/?{urlencode(params)}")
    return parse_search(html)


def find_character(name: str, world: str) -> SearchResult | None:
    """Exact (case-insensitive) name + world match, or None.

    Without a world the name must be unique across all worlds; otherwise
    LodestoneError explains which worlds have a character of that name.
    """
    results = search(name, world)
    exact = [r for r in results if r.name.lower() == name.strip().lower()
             and (not world or r.world.lower() == world.strip().lower())]
    if not exact:
        return None
    if world or len(exact) == 1:
        return exact[0]
    worlds = ", ".join(sorted({r.world for r in exact}))
    raise LodestoneError(f"World unknown and several characters share this name ({worlds}). "
                         "Right-click > 'Link to a different Lodestone character' to pick one.")


# ------------------------------------------------------------- character
def parse_character(html: str, lodestone_id: str = "") -> CharacterInfo:
    soup = BeautifulSoup(html, "lxml")
    info = CharacterInfo(lodestone_id=lodestone_id)

    el = soup.select_one(".frame__chara__name")
    if not el:
        raise LodestoneError("Could not read character page (layout changed or private)")
    info.name = el.get_text(strip=True)
    el = soup.select_one(".frame__chara__title")
    info.title = el.get_text(strip=True) if el else ""
    el = soup.select_one(".frame__chara__world")
    if el:
        info.world, info.data_center = _split_world(el.get_text(" ", strip=True))
    el = soup.select_one(".frame__chara__face img")
    info.avatar_url = el.get("src", "") if el else ""
    el = soup.select_one(".character__detail__image img")
    info.portrait_url = el.get("src", "") if el else ""
    if not lodestone_id:
        link = soup.select_one("a.frame__chara__link")
        m = re.search(r"/character/(\d+)/", link.get("href", "")) if link else None
        info.lodestone_id = m.group(1) if m else ""

    # Profile blocks: Race/Clan/Gender, Nameday + Guardian, City-state, Grand Company
    for block in soup.select(".character-block"):
        titles = block.select(".character-block__title")
        for t in titles:
            label = t.get_text(strip=True).lower()
            # value is the next sibling element with a value class
            val_el = t.find_next_sibling(["p", "div"])
            if val_el is None:
                continue
            if "race" in label:
                parts = [s.strip() for s in val_el.get_text("\n", strip=True).split("\n") if s.strip()]
                if parts:
                    info.race = parts[0]
                if len(parts) > 1:
                    cg = parts[1].split("/")
                    info.clan = cg[0].strip()
                    if len(cg) > 1:
                        g = cg[1].strip()
                        info.gender = {"♀": "Female", "♂": "Male"}.get(g, g)
            elif "nameday" in label:
                info.nameday = val_el.get_text(" ", strip=True)
            elif "guardian" in label:
                info.guardian = val_el.get_text(" ", strip=True)
            elif "city" in label:
                info.city_state = val_el.get_text(" ", strip=True)
            elif "grand company" in label:
                info.grand_company = val_el.get_text(" ", strip=True)

    fc = soup.select_one(".character__freecompany__name h4 a") or soup.select_one(
        ".character__freecompany__name a"
    )
    if fc:
        info.fc_name = fc.get_text(strip=True)
        m = re.search(r"/freecompany/(\d+)/", fc.get("href", ""))
        info.fc_id = m.group(1) if m else ""

    bio = soup.select_one(".character__selfintroduction")
    if bio:
        b = bio.get_text("\n", strip=True)
        info.bio = "" if b == "-" else b

    for li in soup.select(".character__level__list li"):
        img = li.find("img")
        job = img.get("data-tooltip", "") if img else ""
        lvl_txt = li.get_text(strip=True)
        if job and lvl_txt.isdigit():
            # Tooltips like "Gladiator / Paladin" -> keep the job name
            job = job.split("/")[-1].strip()
            info.jobs[job] = int(lvl_txt)

    lvl = soup.select_one(".character__class__data p")
    if lvl:
        m = re.search(r"(\d+)", lvl.get_text())
        info.active_level = int(m.group(1)) if m else 0
    # The active job's icon tooltip isn't reliable; derive it from the job list
    if info.active_level and info.jobs:
        cands = [j for j, l in info.jobs.items() if l == info.active_level]
        jobs_only = [j for j in cands if j not in _BASE_CLASSES]
        cands = jobs_only or cands
        info.active_job = cands[0] if len(cands) == 1 else ""
    return info


def fetch_character(lodestone_id: str) -> CharacterInfo:
    html = _get(f"{BASE}/lodestone/character/{lodestone_id}/")
    return parse_character(html, lodestone_id)


def download(url: str, dest: str) -> str:
    global _last_request
    r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
    r.raise_for_status()
    with open(dest, "wb") as f:
        f.write(r.content)
    return dest
