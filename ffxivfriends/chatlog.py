"""Reader for the chat log files that the FFXIV client itself writes to disk.

The game saves chat history as binary files in
    Documents/My Games/FINAL FANTASY XIV - A Realm Reborn/FFXIV_CHR<id>/log/*.log

This module only *reads* those files. It never touches the game process,
its memory or its network traffic.

File layout (little endian), as documented by community projects:
    u32 a, u32 b                 header
    u32 offsets[b - a]           end/start offsets of each entry, relative
                                 to the start of the data section
    data section                 entries

Entry layout:
    u32 timestamp                unix seconds
    u8  chat type                (Say = 0x0A, Tell = 0x0D, ...)
    u8  flags
    ... a few header bytes, then "Sender\\x1FMessage" encoded as an FFXIV
    "SeString" (UTF-8 text with 0x02 ... 0x03 control payloads).

Because the exact header semantics are not officially documented, the
parser below tries the plausible interpretations and keeps the one whose
offsets and timestamps make sense.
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
    ts, ctype, flags = struct.unpack_from("<IBB", raw, 0)
    body = raw[6:]
    # skip the remaining fixed header bytes (non-text bytes, never 0x02)
    k = 0
    while k < len(body) and k < 8 and body[k] < 0x20 and body[k] not in (0x02, 0x1F):
        k += 1
    body = body[k:]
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
        if not sender:
            sender = link[0]
    return ChatEntry(ts=ts, type=ctype, flags=flags, sender=sender, text=msg, sender_world=world, linked=bool(link))


def _plausible_ts(ts: int) -> bool:
    return 1356998400 <= ts <= 4102444800  # 2013 .. 2100


def _try_layout(data: bytes, count: int) -> list[ChatEntry] | None:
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
    bad = 0
    for s, e in zip(starts, ends):
        entry = _parse_entry(data[base + s: base + e])
        if entry is None or not _plausible_ts(entry.ts):
            bad += 1
            continue
        entries.append(entry)
    if not entries or bad > max(2, len(starts) // 10):
        return None
    return entries


def parse_log_bytes(data: bytes) -> list[ChatEntry]:
    if len(data) < 8:
        return []
    a, b = struct.unpack_from("<II", data, 0)
    candidates = []
    if b > a:
        candidates.append(b - a)
    candidates += [b, a]
    for count in candidates:
        res = _try_layout(data, count)
        if res is not None:
            return res
    return []


def parse_log_file(path: str | os.PathLike) -> list[ChatEntry]:
    with open(path, "rb") as f:
        return parse_log_bytes(f.read())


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


def _link_bytes(name: str, world: str) -> bytes:
    from .worlds import WORLD_IDS

    wid = WORLD_IDS[world]
    nb = name.encode()
    body = bytes([0x01, 0x01, wid + 1, 0x01, 0xFF, len(nb) + 1]) + nb
    return bytes([0x02, 0x27, len(body) + 1]) + body + b"\x03"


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
        blobs.append(struct.pack("<IBB", ts, ctype, 0) + b"\x00\x00\x00\x00" + sb + b"\x1f" + text.encode())
    ends, pos = [], 0
    for bl in blobs:
        pos += len(bl)
        ends.append(pos)
    return struct.pack("<II", 0, len(blobs)) + struct.pack(f"<{len(ends)}I", *ends) + b"".join(blobs)
