"""Reader for the chat log files that the FFXIV client itself writes to disk.

The game saves chat history as binary files in
    Documents/My Games/FINAL FANTASY XIV - A Realm Reborn/FFXIV_CHR<id>/log/*.log

This module only *reads* those files. It never touches the game process,
its memory or its network traffic.

File layout (little endian), verified against real log files:
    u32 start, u32 end           header; end - start = number of entries (1000)
    u32 offsets[end - start]     end offset of each entry, relative to the
                                 start of the data section
    data section                 entries (old bytes may follow the last one)

Entry layout:
    u32 timestamp                unix seconds
    u16 code                     low 7 bits = chat type (Say = 0x0A, FC = 0x18,
                                 Tell = 0x0D ...); higher bits = sender/target
    u16 0
    0x1F <sender> 0x1F <message> FFXIV "SeString" text (UTF-8 with 0x02 ... 0x03
                                 payloads). Other players' names are player-link
                                 payloads that include their home world ID;
                                 your own name is plain text.

The parser still checks offsets and timestamps for consistency so a damaged
or partly written file is skipped rather than misread.
"""
from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from pathlib import Path

CHAT_TYPES: dict[int, str] = {
    0x03: "Notice",
    0x0A: "Say",
    0x0B: "Shout",
    0x0C: "Tell (out)",
    0x0D: "Tell",
    0x0E: "Party",
    0x0F: "Alliance",
    **{0x10 + i: f"LS{i + 1}" for i in range(8)},
    0x18: "Free Company",
    0x1B: "Novice Network",
    0x1C: "Emote",
    0x1D: "Emote",
    0x1E: "Yell",
    0x20: "Party",
    0x24: "PvP Team",
    0x25: "CWLS1",
    0x38: "Echo",
    0x39: "System",
    0x3A: "System",
    0x3C: "Error",
    0x46: "FC Login",
    0x4E: "PvP Team Login",
    **{0x65 + i: f"CWLS{i + 2}" for i in range(7)},
}

# Channels that contain conversation worth keeping.
CONVERSATION_TYPES = {
    0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, *range(0x10, 0x18), 0x18, 0x1B, 0x1C, 0x1D, 0x1E,
    0x20, 0x24, 0x25, *range(0x65, 0x6C),
}
# Channels that may carry "X has logged in/out" style notifications.
STATUS_TYPES = {0x03, 0x39, 0x3A, 0x46, 0x4E, 0x18}


# Channel groups for "how did I meet this person" and the auto-add settings.
CHANNEL_GROUPS: dict[str, set[int]] = {
    "Tell": {0x0C, 0x0D},
    "Party": {0x0E, 0x20},
    "Alliance": {0x0F},
    "Free Company": {0x18},
    "Linkshell": set(range(0x10, 0x18)),
    "Cross-world Linkshell": {0x25, *range(0x65, 0x6C)},
    "Say": {0x0A},
    "Shout / Yell": {0x0B, 0x1E},
    "Novice Network": {0x1B},
    "PvP Team": {0x24},
    "Emote": {0x1C, 0x1D},
}
DEFAULT_MEET_GROUPS = ["Tell", "Party", "Alliance", "Free Company", "Linkshell", "Cross-world Linkshell"]


def channel_group(ctype: int) -> str:
    for name, types in CHANNEL_GROUPS.items():
        if ctype in types:
            return name
    return ""


@dataclass
class ChatEntry:
    ts: int
    type: int
    flags: int
    sender: str
    text: str
    sender_world: str = ""   # from the player link, when present
    linked: bool = False     # sender was a clickable player link (i.e. not you)

    @property
    def channel(self) -> str:
        return CHAT_TYPES.get(self.type, f"0x{self.type:02X}")


# ------------------------------------------------------------- SeString
def _read_packed_int(buf: bytes, i: int) -> tuple[int, int]:
    """FFXIV variable-length integer. Returns (value, new_index)."""
    marker = buf[i]
    i += 1
    if marker < 0xF0:
        return marker - 1, i
    flags = (marker + 1) & 0x0F
    val = 0
    for shift in (3, 2, 1, 0):
        if flags & (1 << shift):
            if i >= len(buf):
                break
            val |= buf[i] << (8 * shift)
            i += 1
    return val, i


def decode_sestring(buf: bytes) -> str:
    """Decode FFXIV SeString bytes into plain text.

    Control payloads (0x02 type len ... 0x03) are dropped, except new-lines.
    The 0x1F unit separator is preserved so the caller can split sender/text.
    """
    out = bytearray()
    i = 0
    n = len(buf)
    while i < n:
        b = buf[i]
        if b == 0x02 and i + 2 < n:
            ptype = buf[i + 1]
            try:
                length, j = _read_packed_int(buf, i + 2)
            except IndexError:
                break
            end = j + max(length, 0)
            if ptype == 0x10:  # new line
                out += b"\n"
            # skip body and the terminating 0x03
            i = end + 1 if end < n and buf[end] == 0x03 else end
            continue
        if b == 0x1F or b >= 0x20 or b in (0x09, 0x0A):
            out.append(b)
        i += 1
    text = out.decode("utf-8", "replace")
    # Strip private-use icon glyphs (cross-world marker, party numbers, ...)
    return "".join(ch for ch in text if not ("\ue000" <= ch <= "\uf8ff")).replace("\ufffd", "")


def _skip_payload(buf: bytes, i: int) -> int:
    """i points at 0x02; return the index just after the payload."""
    length, j = _read_packed_int(buf, i + 2)
    end = j + max(length, 0)
    return end + 1 if end < len(buf) and buf[end] == 0x03 else end


def _split_sender(body: bytes) -> tuple[bytes, bytes] | None:
    """Split at the first 0x1F that is not inside a payload."""
    i = 0
    while i < len(body):
        if body[i] == 0x02 and i + 2 < len(body):
            try:
                i = _skip_payload(body, i)
            except IndexError:
                return None
            continue
        if body[i] == 0x1F:
            return body[:i], body[i + 1:]
        i += 1
    return None


def player_link(buf: bytes) -> tuple[str, str] | None:
    """Find a player link payload (0x02 0x27 ... type 0x01) -> (name, world)."""
    from .worlds import ID_TO_WORLD

    i = 0
    while i < len(buf):
        if buf[i] == 0x02 and i + 2 < len(buf):
            ptype = buf[i + 1]
            try:
                length, j = _read_packed_int(buf, i + 2)
                body = buf[j:j + length]
                if ptype == 0x27 and body and body[0] == 0x01:
                    k = 2  # embedded-info type (PlayerName), unknown byte
                    world_id, k = _read_packed_int(body, k)
                    k += 2  # two unknown bytes
                    name_len, k = _read_packed_int(body, k)
                    name = body[k:k + name_len].decode("utf-8", "replace")
                    return name, ID_TO_WORLD.get(world_id, "")
                i = _skip_payload(buf, i)
            except IndexError:
                return None
            continue
        i += 1
    return None


def _parse_entry(raw: bytes) -> ChatEntry | None:
    if len(raw) < 8:
        return None
    ts, code = struct.unpack_from("<IH", raw, 0)
    # Low 7 bits: chat type (Say = 0x0A ...); the rest says who sent it to whom.
    ctype, flags = code & 0x7F, code >> 7
    body = raw[6:]
    # skip the remaining fixed header bytes (non-text bytes, never 0x02)
    k = 0
    while k < len(body) and k < 8 and body[k] < 0x20 and body[k] not in (0x02, 0x1F):
        k += 1
    body = body[k:]
    # Real logs: "\x1f<sender>\x1f<message>" - drop the leading separator.
    if body[:1] == b"\x1f":
        body = body[1:]
    split = _split_sender(body)
    if split is None:
        sender_b, msg_b = b"", body
    else:
        sender_b, msg_b = split
    link = player_link(sender_b)
    sender = decode_sestring(sender_b).replace("\x1f", " ").strip()
    msg = decode_sestring(msg_b).replace("\x1f", " ").strip()
    world = ""
    if link:
        world = link[1]
        if link[0].strip():
            sender = link[0].strip()  # clean name, without world suffix or markers
    else:
        # strip markers such as the party-leader diamond around plain names
        sender = sender.strip(" \u2666\u2605\u25c6\u25c7*")
    return ChatEntry(ts=ts, type=ctype, flags=flags, sender=sender, text=msg, sender_world=world, linked=bool(link))


def _plausible_ts(ts: int) -> bool:
    return 1356998400 <= ts <= 4102444800  # 2013 .. 2100


def _try_layout(data: bytes, count: int, wanted: set[int] | None = None) -> list[ChatEntry] | None:
    if count <= 0 or 8 + count * 4 > len(data):
        return None
    offsets = list(struct.unpack_from(f"<{count}I", data, 8))
    base = 8 + count * 4
    size = len(data) - base
    # offsets are entry *end* positions (monotonic, last == data size) in the
    # files we've seen; accept start-offsets too.
    if any(b < a for a, b in zip(offsets, offsets[1:])) or offsets[-1] > size:
        return None
    if offsets[0] == 0:
        starts = offsets
        ends = offsets[1:] + [size]
    else:
        starts = [0] + offsets[:-1]
        ends = offsets
    entries = []
    bad = good = 0
    for s, e in zip(starts, ends):
        if e <= s:
            continue  # unused slot
        if e - s < 8:
            bad += 1
            continue
        ts, code = struct.unpack_from("<IH", data, base + s)
        if not _plausible_ts(ts):
            bad += 1
            continue
        good += 1
        if wanted is not None and (code & 0x7F) not in wanted:
            continue  # cheap skip: battle spam etc. is never decoded
        entry = _parse_entry(data[base + s: base + e])
        if entry is not None:
            entries.append(entry)
    if not good or bad > max(2, (good + bad) // 10):
        return None
    return entries


def parse_log_bytes(data: bytes, wanted: set[int] | None = None) -> list[ChatEntry]:
    """Parse a log file. With ``wanted`` only entries of those chat types are decoded.

    Raises nothing for damaged data; returns [] when the layout isn't recognised.
    """
    if len(data) < 8:
        return []
    a, b = struct.unpack_from("<II", data, 0)
    candidates = []
    if b > a:
        candidates.append(b - a)
    candidates += [b, a]
    for count in candidates:
        res = _try_layout(data, count, wanted)
        if res is not None:
            return res
    return []


def parse_log_file(path: str | os.PathLike, wanted: set[int] | None = None) -> list[ChatEntry]:
    with open(path, "rb") as f:
        return parse_log_bytes(f.read(), wanted)


def layout_ok(data: bytes) -> bool:
    """True if the bytes look like a valid log file (even with no chat in it)."""
    if len(data) < 8:
        return False
    a, b = struct.unpack_from("<II", data, 0)
    for count in ([b - a] if b > a else []) + [b, a]:
        if _try_layout(data, count, wanted=set()) is not None:
            return True
    return False


# -------------------------------------------------------------- discovery
def default_game_dir() -> Path:
    docs = Path.home() / "Documents"
    if os.name == "nt":
        # Respect a relocated "Documents" folder (OneDrive etc.)
        try:
            import ctypes.wintypes

            buf = ctypes.create_unicode_buffer(ctypes.wintypes.MAX_PATH)
            ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf)  # CSIDL_PERSONAL
            if buf.value:
                docs = Path(buf.value)
        except Exception:
            pass
    return docs / "My Games" / "FINAL FANTASY XIV - A Realm Reborn"


def find_log_files(game_dir: str | os.PathLike | None = None) -> list[Path]:
    root = Path(game_dir) if game_dir else default_game_dir()
    if not root.exists():
        return []
    files = []
    for chr_dir in root.glob("FFXIV_CHR*"):
        files.extend(sorted((chr_dir / "log").glob("*.log")))
    return files


def character_folder(log_path: str | os.PathLike) -> str:
    """'.../FFXIV_CHR0040000123456789/log/00000001.log' -> 'FFXIV_CHR0040000123456789'."""
    return Path(log_path).parent.parent.name


def detect_own_name(entries: list[ChatEntry]) -> str:
    """Guess the name of the character a log folder belongs to.

    Your own lines in Say/Party/FC/... show your name as plain text, while other
    players' names are clickable links. Tells never carry your own name.
    """
    from collections import Counter

    from .names import extract_name, is_player_name

    talk = [e for e in entries if e.type in CONVERSATION_TYPES and e.type not in (0x0C, 0x0D)]
    unlinked = Counter(extract_name(e.sender) for e in talk if not e.linked and is_player_name(extract_name(e.sender)))
    linked_any = any(e.linked for e in entries)
    if unlinked and linked_any:
        return unlinked.most_common(1)[0][0]
    # Fallback (no link information): the most frequent speaker who never sent you a tell.
    tellers = {extract_name(e.sender) for e in entries if e.type == 0x0D}
    counts = Counter(extract_name(e.sender) for e in talk if is_player_name(extract_name(e.sender)))
    for name, _n in counts.most_common():
        if name not in tellers:
            return name
    return ""


def _pack_int(v: int) -> bytes:
    if v < 0xCF:
        return bytes([v + 1])
    return bytes([0xF2, (v >> 8) & 0xFF, v & 0xFF])


def _link_bytes(name: str, world: str) -> bytes:
    """Player link exactly as the game writes it, followed by the visible name."""
    from .worlds import WORLD_IDS

    nb = name.encode()
    body = bytes([0x01, 0x11]) + _pack_int(WORLD_IDS[world]) + bytes([0x01, 0xFF]) + _pack_int(len(nb)) + nb
    start = bytes([0x02, 0x27]) + _pack_int(len(body)) + body + b"\x03"
    end = b"\x02\x27\x07\xcf\x01\x01\x01\xff\x01\x03"
    return start + nb + end


def build_log_bytes(entries: list[tuple]) -> bytes:
    """Create a log file in the same layout (used by tests and the demo).

    entries: (ts, type, sender, text) or (ts, type, sender, text, world) where a
    world makes the sender a player link, like the game does for other players.
    """
    blobs = []
    for ent in entries:
        ts, ctype, sender, text = ent[:4]
        world = ent[4] if len(ent) > 4 else ""
        sb = (_link_bytes(sender, world) + sender.encode()) if world else sender.encode()
        # real layout: u32 time, u16 type, u16 0, 0x1F sender 0x1F message
        blobs.append(struct.pack("<IHH", ts, ctype, 0) + b"\x1f" + sb + b"\x1f" + text.encode())
    ends, pos = [], 0
    for bl in blobs:
        pos += len(bl)
        ends.append(pos)
    return struct.pack("<II", 0, len(blobs)) + struct.pack(f"<{len(ends)}I", *ends) + b"".join(blobs)


@dataclass
class FolderReport:
    folder: str
    files: int = 0
    readable: int = 0
    lines: int = 0
    first_ts: int = 0
    last_ts: int = 0
    unreadable: list[str] | None = None
    file_list: list[tuple[str, int, int, int, float]] | None = None  # name, first ts, last ts, lines, mtime


def time_range(data: bytes) -> tuple[int, int, int] | None:
    """(oldest ts, newest ts, number of lines) of a log file, or None if unrecognised."""
    if len(data) < 8:
        return None
    a, b = struct.unpack_from("<II", data, 0)
    for count in ([b - a] if b > a else []) + [b, a]:
        if count <= 0 or 8 + count * 4 > len(data) or _try_layout(data, count, wanted=set()) is None:
            continue
        offsets = struct.unpack_from(f"<{count}I", data, 8)
        base = 8 + count * 4
        starts = list(offsets) if offsets[0] == 0 else [0] + list(offsets[:-1])
        ends = list(offsets[1:]) + [len(data) - base] if offsets[0] == 0 else list(offsets)
        stamps = [struct.unpack_from("<I", data, base + s)[0] for s, e in zip(starts, ends) if e - s >= 8]
        stamps = [t for t in stamps if _plausible_ts(t)]
        if stamps:
            return min(stamps), max(stamps), len(stamps)
    return None


def folder_reports(game_dir: str | os.PathLike | None = None) -> list[FolderReport]:
    """Summarise every character's log folder (for the "Chat log report" window)."""
    reports: dict[str, FolderReport] = {}
    for path in find_log_files(game_dir):
        r = reports.setdefault(character_folder(path),
                               FolderReport(character_folder(path), unreadable=[], file_list=[]))
        r.files += 1
        try:
            rng = time_range(path.read_bytes())
            mt = path.stat().st_mtime
        except OSError:
            rng, mt = None, 0.0
        if rng is None:
            r.unreadable.append(path.name)
            continue
        r.file_list.append((path.name, rng[0], rng[1], rng[2], mt))
        r.readable += 1
        r.lines += rng[2]
        r.first_ts = min(r.first_ts or rng[0], rng[0])
        r.last_ts = max(r.last_ts, rng[1])
    return sorted(reports.values(), key=lambda r: r.folder)
