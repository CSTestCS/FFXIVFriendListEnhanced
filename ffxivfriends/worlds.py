"""Data centers and worlds (taken from the Lodestone world status page).

Users can still type any world name in the UI; this list is only used for
drop-downs, data-center filtering and for splitting "NameWorld" strings that
appear in chat logs for cross-world players.
"""

import re

DATA_CENTERS: dict[str, list[str]] = {
    # North America
    "Aether": ["Adamantoise", "Cactuar", "Faerie", "Gilgamesh", "Jenova", "Midgardsormr", "Sargatanas", "Siren"],
    "Crystal": ["Balmung", "Brynhildr", "Coeurl", "Diabolos", "Goblin", "Malboro", "Mateus", "Zalera"],
    "Dynamis": ["Cuchulainn", "Golem", "Halicarnassus", "Kraken", "Maduin", "Marilith", "Rafflesia", "Seraph"],
    "Primal": ["Behemoth", "Excalibur", "Exodus", "Famfrit", "Hyperion", "Lamia", "Leviathan", "Ultros"],
    # Europe
    "Chaos": ["Cerberus", "Louisoix", "Moogle", "Omega", "Phantom", "Ragnarok", "Sagittarius", "Spriggan"],
    "Light": ["Alpha", "Lich", "Odin", "Phoenix", "Raiden", "Shiva", "Twintania", "Zodiark"],
    # Oceania
    "Materia": ["Bismarck", "Ravana", "Sephirot", "Sophia", "Zurvan"],
    # Japan
    "Elemental": ["Aegis", "Atomos", "Carbuncle", "Garuda", "Gungnir", "Kujata", "Tonberry", "Typhon"],
    "Gaia": ["Alexander", "Bahamut", "Durandal", "Fenrir", "Ifrit", "Ridill", "Tiamat", "Ultima"],
    "Mana": ["Anima", "Asura", "Chocobo", "Hades", "Ixion", "Masamune", "Pandaemonium", "Titan"],
    "Meteor": ["Belias", "Mandragora", "Ramuh", "Shinryu", "Unicorn", "Valefor", "Yojimbo", "Zeromus"],
}

# Game-internal world IDs (from the game's World sheet). Chat log player links
# carry these, which lets us know a player's home world.
WORLD_IDS: dict[str, int] = {
    "Ravana": 21,
    "Bismarck": 22,
    "Asura": 23,
    "Belias": 24,
    "Pandaemonium": 28,
    "Shinryu": 29,
    "Unicorn": 30,
    "Yojimbo": 31,
    "Zeromus": 32,
    "Twintania": 33,
    "Brynhildr": 34,
    "Famfrit": 35,
    "Lich": 36,
    "Mateus": 37,
    "Omega": 39,
    "Jenova": 40,
    "Zalera": 41,
    "Zodiark": 42,
    "Alexander": 43,
    "Anima": 44,
    "Carbuncle": 45,
    "Fenrir": 46,
    "Hades": 47,
    "Ixion": 48,
    "Kujata": 49,
    "Typhon": 50,
    "Ultima": 51,
    "Valefor": 52,
    "Exodus": 53,
    "Faerie": 54,
    "Lamia": 55,
    "Phoenix": 56,
    "Siren": 57,
    "Garuda": 58,
    "Ifrit": 59,
    "Ramuh": 60,
    "Titan": 61,
    "Diabolos": 62,
    "Gilgamesh": 63,
    "Leviathan": 64,
    "Midgardsormr": 65,
    "Odin": 66,
    "Shiva": 67,
    "Atomos": 68,
    "Bahamut": 69,
    "Chocobo": 70,
    "Moogle": 71,
    "Tonberry": 72,
    "Adamantoise": 73,
    "Coeurl": 74,
    "Malboro": 75,
    "Tiamat": 76,
    "Ultros": 77,
    "Behemoth": 78,
    "Cactuar": 79,
    "Cerberus": 80,
    "Goblin": 81,
    "Mandragora": 82,
    "Louisoix": 83,
    "Spriggan": 85,
    "Sephirot": 86,
    "Sophia": 87,
    "Zurvan": 88,
    "Aegis": 90,
    "Balmung": 91,
    "Durandal": 92,
    "Excalibur": 93,
    "Gungnir": 94,
    "Hyperion": 95,
    "Masamune": 96,
    "Ragnarok": 97,
    "Ridill": 98,
    "Sargatanas": 99,
    "Sagittarius": 400,
    "Phantom": 401,
    "Alpha": 402,
    "Raiden": 403,
    "Marilith": 404,
    "Seraph": 405,
    "Halicarnassus": 406,
    "Maduin": 407,
    "Cuchulainn": 408,
    "Kraken": 409,
    "Rafflesia": 410,
    "Golem": 411,
}
ID_TO_WORLD: dict[int, str] = {i: w for w, i in WORLD_IDS.items()}

WORLD_TO_DC: dict[str, str] = {w: dc for dc, ws in DATA_CENTERS.items() for w in ws}
ALL_WORLDS: list[str] = sorted(WORLD_TO_DC)


def normalize_world(name: str) -> str:
    """Return the canonical capitalisation of a world name if known."""
    n = (name or "").strip()
    for w in ALL_WORLDS:
        if w.lower() == n.lower():
            return w
    return n


def data_center_for(world: str) -> str:
    return WORLD_TO_DC.get(normalize_world(world), "")


_WORLD_SUFFIX = re.compile(
    r"^(?P<head>.*\S)\s*(?P<world>" + "|".join(sorted(ALL_WORLDS, key=len, reverse=True)) + r")$"
)


def split_name_world(text: str) -> tuple[str, str]:
    """Split strings such as 'Kae YoshiGilgamesh' or 'Kae Yoshi@Gilgamesh'.

    Returns (name, world) where world may be ''.
    """
    t = (text or "").strip()
    if "@" in t:
        a, b = t.split("@", 1)
        return a.strip(), normalize_world(b)
    m = _WORLD_SUFFIX.match(t)
    # Only accept if what's left still looks like "First Last"
    if m and " " in m.group("head"):
        return m.group("head").rstrip(), m.group("world")
    return t, ""
