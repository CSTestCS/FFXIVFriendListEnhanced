"""Helpers for turning chat senders into character names."""
from __future__ import annotations

import re

from .worlds import split_name_world

# FFXIV uses Unicode private-use glyphs (U+E000-U+F8FF) for icons such as the
# cross-world marker and party-slot numbers. Strip them.
_PRIVATE_USE = re.compile("[\ue000-\uf8ff]")
# Character names are two parts, each 2-15 letters, apostrophes/hyphens allowed.
_NAME = re.compile(r"([A-Z][A-Za-z'\-]{1,14}) ([A-Z][A-Za-z'\-]{1,14})")


def clean(text: str) -> str:
    return _PRIVATE_USE.sub("", text or "").strip()


def extract_name(sender: str) -> str:
    """'Kae YoshiGilgamesh' -> 'Kae Yoshi'; '(1Kae Yoshi)' -> 'Kae Yoshi'."""
    s = clean(sender)
    s = s.strip("()[]<>:* ")
    name, _world = split_name_world(s)
    m = _NAME.search(name)
    if m:
        return f"{m.group(1)} {m.group(2)}"
    return name


def extract_name_world(sender: str) -> tuple[str, str]:
    s = clean(sender).strip("()[]<>:* ")
    name, world = split_name_world(s)
    m = _NAME.search(name)
    return (f"{m.group(1)} {m.group(2)}" if m else name), world


def similar(a: str, b: str) -> float:
    """Cheap similarity ratio in [0, 1] (used to match noisy OCR names)."""
    from difflib import SequenceMatcher

    return SequenceMatcher(None, a.lower(), b.lower()).ratio()


_FULL_NAME = re.compile(r"[A-Z][A-Za-z'\-]{1,14} [A-Z][A-Za-z'\-]{1,14}")


def is_player_name(name: str) -> bool:
    """True for strings shaped like an FFXIV player name ('First Last')."""
    return bool(name) and _FULL_NAME.fullmatch(name) is not None and len(name) <= 21
