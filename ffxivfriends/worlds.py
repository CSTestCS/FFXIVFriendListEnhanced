"""Data centers and worlds (taken from the Lodestone world status page).

Users can still type any world name in the UI; this list is only used for
drop-downs, data-center filtering and for splitting "NameWorld" strings that
appear in chat logs for cross-world players.
"""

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


def split_name_world(text: str) -> tuple[str, str]:
    """Split strings such as 'Kae YoshiGilgamesh' or 'Kae Yoshi@Gilgamesh'.

    Returns (name, world) where world may be ''.
    """
    t = (text or "").strip()
    if "@" in t:
        a, b = t.split("@", 1)
        return a.strip(), normalize_world(b)
    for w in sorted(ALL_WORLDS, key=len, reverse=True):
        if t.endswith(w) and len(t) > len(w):
            head = t[: -len(w)].rstrip()
            # Only accept if what's left still looks like "First Last"
            if " " in head:
                return head, w
    return t, ""
