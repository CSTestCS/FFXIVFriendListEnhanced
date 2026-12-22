"""Turn OCR'd text from an FFXIV chat window (or friend list) into structured data."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from .names import extract_name, similar
from .ocr import OcrLine

NAME = r"[A-Z][A-Za-z'\-]{1,14} [A-Z][A-Za-z'\-]{1,14}(?:\s?@?\s?[A-Z][a-z]+)?"

_TS = re.compile(r"^\s*[\[\(]?\s*(\d{1,2})[:.](\d{2})\s*([AaPp][Mm])?\s*[\]\)]\s*")

# (regex, channel). Order matters: most specific first.
_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(rf"^>>\s*(?P<s>{NAME})\s*:\s*(?P<m>.*)$"), "Tell (out)"),
    (re.compile(rf"^(?P<s>{NAME})\s*>>\s*(?P<m>.*)$"), "Tell"),
    (re.compile(rf"^\[FC\]\s*<\s*(?P<s>{NAME})\s*>\s*(?P<m>.*)$", re.I), "Free Company"),
    (re.compile(rf"^\[(?:CW)?LS\s*(?P<n>\d)\]\s*<\s*(?P<s>{NAME})\s*>\s*(?P<m>.*)$", re.I), "CWLS"),
    (re.compile(rf"^\[(?P<n>\d)\]\s*<\s*(?P<s>{NAME})\s*>\s*(?P<m>.*)$"), "LS"),
    (re.compile(rf"^\[NOVICE\]\s*<\s*(?P<s>{NAME})\s*>\s*(?P<m>.*)$", re.I), "Novice Network"),
    (re.compile(rf"^\(\(\s*\S?\s*(?P<s>{NAME})\s*\)\)\s*(?P<m>.*)$"), "Alliance"),
    (re.compile(rf"^\(\s*\S?\s*(?P<s>{NAME})\s*\)\s*(?P<m>.*)$"), "Party"),
    (re.compile(rf"^(?P<s>{NAME})\s+shouts\s*:\s*(?P<m>.*)$"), "Shout"),
    (re.compile(rf"^(?P<s>{NAME})\s+yells\s*:\s*(?P<m>.*)$"), "Yell"),
    (re.compile(rf"^(?P<s>{NAME})\s*:\s*(?P<m>.*)$"), "Say"),
]
_LOGIN = re.compile(rf"(?P<s>{NAME})\s+has\s+logged\s+(?P<io>in|out)", re.I)


@dataclass
class ParsedLine:
    ts: float
    channel: str
    sender: str
    text: str


def _apply_time(h: int, m: int, ampm: str | None, ref: datetime) -> datetime:
    if ampm:
        h = h % 12 + (12 if ampm.lower() == "pm" else 0)
    t = ref.replace(hour=min(h, 23), minute=min(m, 59), second=0, microsecond=0)
    if t > ref + timedelta(minutes=5):  # message from "yesterday"
        t -= timedelta(days=1)
    return t


def parse_chat_text(lines: list[str], ref_time: datetime) -> list[ParsedLine]:
    """Parse chat lines. Lines that don't look like a new message are treated as
    a wrapped continuation of the previous message."""
    out: list[ParsedLine] = []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        ts = None
        m = _TS.match(line)
        if m:
            ts = _apply_time(int(m.group(1)), int(m.group(2)), m.group(3), ref_time)
            line = line[m.end():].strip()
        parsed = None
        for rx, channel in _PATTERNS:
            mm = rx.match(line)
            if mm:
                ch = channel
                if channel in ("LS", "CWLS"):
                    ch = f"{channel}{mm.group('n')}"
                parsed = ParsedLine(
                    ts=(ts or ref_time).timestamp(), channel=ch, sender=extract_name(mm.group("s")), text=mm.group("m").strip()
                )
                break
        if parsed is None:
            lm = _LOGIN.search(line)
            if lm:
                parsed = ParsedLine((ts or ref_time).timestamp(), "System", extract_name(lm.group("s")), line)
        if parsed is None:
            if out and ts is None:
                out[-1].text = (out[-1].text + " " + line).strip()
                continue
            parsed = ParsedLine((ts or ref_time).timestamp(), "Other", "", line)
        out.append(parsed)
    # Lines without their own timestamp inherit the previous one
    for prev, cur in zip(out, out[1:]):
        if cur.ts == ref_time.timestamp() and prev.ts < cur.ts:
            cur.ts = prev.ts
    return out


def login_events(lines: list[str]) -> list[tuple[str, bool]]:
    """Find 'Name has logged in/out' in free text. Returns [(name, online)]."""
    out = []
    for line in lines:
        m = _LOGIN.search(line)
        if m:
            out.append((extract_name(m.group("s")), m.group("io").lower() == "in"))
    return out


# ------------------------------------------------------------ friend list
def group_rows(lines: list[OcrLine]) -> list[str]:
    """Merge OCR fragments that sit on the same visual row (table columns)."""
    items = sorted((ln for ln in lines if ln.text.strip()), key=lambda l: l.y + l.h / 2)
    rows: list[list[OcrLine]] = []
    for ln in items:
        cy = ln.y + ln.h / 2
        if rows:
            last = rows[-1]
            ref = sum(l.y + l.h / 2 for l in last) / len(last)
            tol = max(4.0, 0.6 * max(l.h for l in last))
            if abs(cy - ref) <= tol:
                last.append(ln)
                continue
        rows.append([ln])
    return ["   ".join(l.text.strip() for l in sorted(r, key=lambda l: l.x)) for r in rows]


@dataclass
class FriendListMatch:
    friend_name: str
    row_text: str
    location: str
    score: float


def match_friend_rows(rows: list[str], friend_names: list[str], threshold: float = 0.82) -> list[FriendListMatch]:
    """Find known friends in friend-list rows and guess their location.

    The in-game friend list shows the zone for online friends; for offline
    friends the location column is empty.
    """
    out: list[FriendListMatch] = []
    for row in rows:
        best, best_score, best_span = None, 0.0, (0, 0)
        words = row.split()
        for name in friend_names:
            n = len(name.split())
            for i in range(0, max(1, len(words) - n + 1)):
                cand = " ".join(words[i:i + n])
                sc = similar(cand, name)
                if sc > best_score:
                    best, best_score, best_span = name, sc, (i, i + n)
        if best and best_score >= threshold:
            rest = words[best_span[1]:]
            loc = " ".join(rest).strip(" -|·•")
            # drop trailing job/level fragments like "Lv. 90" or "90"
            loc = re.sub(r"\s*(Lv\.?\s*)?\d{1,3}\s*$", "", loc).strip()
            out.append(FriendListMatch(best, row, loc, best_score))
    return out
