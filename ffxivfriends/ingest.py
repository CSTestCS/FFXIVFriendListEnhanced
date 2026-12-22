"""Glue between parsers and the database."""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from . import chatlog
from .chatparse import ParsedLine, login_events
from .db import Database, Message
from .names import extract_name, extract_name_world, is_player_name


def _friend_index(db: Database) -> dict[str, int]:
    return {f.name.lower(): f.id for f in db.list_friends()}


REPLY_WINDOW = 600  # seconds
PARSER_VERSION = 3  # bump to make existing installs re-read all chat logs
PUBLIC_SPAM_TYPES = {0x0B, 0x1E, 0x1B}  # Shout, Yell, Novice Network: only kept for friends


@dataclass
class AutoAdd:
    """Settings for adding players met in chat to the list automatically."""
    enabled: bool = False
    groups: list[str] = field(default_factory=lambda: list(chatlog.DEFAULT_MEET_GROUPS))

    @property
    def types(self) -> set[int]:
        out: set[int] = set()
        for g in self.groups:
            out |= chatlog.CHANNEL_GROUPS.get(g, set())
        return out


@dataclass
class ScanResult:
    files: int = 0
    messages: int = 0
    status_updates: int = 0
    new_friend_ids: list[int] = field(default_factory=list)
    characters: dict[str, str] = field(default_factory=dict)  # folder -> your character name
    total_files: int = 0          # log files found (read now or earlier)
    unreadable: list[str] = field(default_factory=list)  # files whose layout wasn't recognised
    errors: list[str] = field(default_factory=list)      # files that failed to import
    first_ts: float = 0.0         # oldest / newest chat line read in this scan
    last_ts: float = 0.0


def ingest_chat_entries(
    db: Database,
    entries: list[chatlog.ChatEntry],
    source_ref: str,
    friends_only: bool = True,
    me: str = "",
    auto_add: AutoAdd | None = None,
    result: ScanResult | None = None,
) -> tuple[int, int]:
    """Store chat log entries. Returns (messages_added, status_updates).

    ``me`` is the name of your character for this log (never added as a friend,
    and recorded as "Met as"). With ``auto_add`` enabled, players talking to you
    in the chosen channels are added to the list.
    """
    friends = db.list_friends()
    auto_types = auto_add.types if auto_add and auto_add.enabled else set()
    me_l = me.lower()
    msgs: list[Message] = []
    status_updates = 0
    met_updates: dict[int, tuple[float, str]] = {}
    # Your own lines carry no recipient. Attach them to whoever you were talking
    # with in the same channel (who spoke within REPLY_WINDOW before or after).
    last_speaker: dict[int, tuple[str, int | None, float]] = {}  # chat type -> (name, friend id, ts)
    pending_mine: dict[int, list[Message]] = {}                  # chat type -> your lines waiting

    for e in entries:
        name = extract_name(e.sender)
        world = e.sender_world or extract_name_world(e.sender)[1]
        is_me = bool(me_l) and name.lower() == me_l and not e.linked
        friend = None if (not name or is_me) else db.match_friend(name, world, friends)

        if e.type in chatlog.CONVERSATION_TYPES and name and not is_me:
            group = chatlog.channel_group(e.type)
            if (friend is None and e.type in auto_types and is_player_name(name)
                    and not db.is_ignored(name, world)):
                try:
                    friend = db.add_friend(
                        name, world, relink=False, auto_added=1, met_as=me, met_via=group, met_at=float(e.ts)
                    )
                except sqlite3.IntegrityError:
                    friend = db.find_friend(name, world)
                if friend:
                    friends.append(friend)
                    if result is not None:
                        result.new_friend_ids.append(friend.id)
            if friend is not None:
                # Remember the earliest meeting (for manually added friends too).
                prev = met_updates.get(friend.id, (friend.met_at or float("inf"), ""))[0]
                if e.ts < prev and group:
                    met_updates[friend.id] = (float(e.ts), group)
                if world and not friend.world and not db.find_friend(name, world):
                    db.update_friend(friend.id, world=world)
                    friend.world = world

        fid = friend.id if friend else None
        if e.type in chatlog.CONVERSATION_TYPES and is_me:
            mine = Message(friend_id=None, ts=e.ts, channel=e.channel, sender=e.sender, text=e.text,
                           source="chatlog", source_ref=source_ref)
            ls = last_speaker.get(e.type)
            if ls and e.ts - ls[2] <= REPLY_WINDOW:
                mine.partner, mine.friend_id = ls[0], ls[1]
                msgs.append(mine)
            else:
                pending_mine.setdefault(e.type, []).append(mine)
            continue
        if e.type in chatlog.CONVERSATION_TYPES and name and e.type != 0x0C:
            last_speaker[e.type] = (name, fid, e.ts)
            for mine in pending_mine.pop(e.type, []):
                if e.ts - mine.ts <= REPLY_WINDOW:
                    mine.partner, mine.friend_id = name, fid
                    msgs.append(mine)
        if e.type in chatlog.CONVERSATION_TYPES:
            # Keep lines from people not (yet) on your list too, so adding them
            # later brings their history with them. Public spam is skipped.
            if fid is None and (friends_only or e.type in PUBLIC_SPAM_TYPES or not name):
                continue
            msgs.append(Message(friend_id=fid, ts=e.ts, channel=e.channel, sender=e.sender, text=e.text,
                                source="chatlog", source_ref=source_ref, sender_name=name))
            if fid and e.type != 0x0C:  # an outgoing tell doesn't prove they're online
                db.mark_seen(fid, e.ts, f"chat ({e.channel})")
                db.set_status(fid, "online", e.ts)
        if e.type in chatlog.STATUS_TYPES:
            for who, online in login_events([f"{e.sender} {e.text}", e.text]):
                f = db.match_friend(who, "", friends)
                if f:
                    db.set_status(f.id, "online" if online else "offline", e.ts)
                    if online:
                        db.mark_seen(f.id, e.ts, "login message")
                    status_updates += 1
                    break

    if not friends_only:
        msgs.extend(m for ms in pending_mine.values() for m in ms)  # nobody answered: keep anyway
    for fid, (ts, group) in met_updates.items():
        f = next((x for x in friends if x.id == fid), None)
        if f is None or (f.met_at and f.met_at <= ts):
            continue
        db.update_friend(fid, met_at=ts, met_via=group, met_as=me or f.met_as)
    added = db.add_messages(msgs)
    return added, status_updates


WANTED_TYPES = chatlog.CONVERSATION_TYPES | chatlog.STATUS_TYPES
DETECT_SAMPLE_FILES = 60


def scan_chat_logs(
    db: Database,
    game_dir: str | None,
    friends_only: bool = True,
    auto_add: AutoAdd | None = None,
    progress=None,
) -> ScanResult:
    """Read new/changed log files (oldest first, so "met" dates are the earliest).

    ``progress(done, total)`` is called after every file. A file that can't be
    read is reported in the result and skipped; it never stops the scan.
    """
    res = ScanResult()
    if (db.get_setting("chatlog_parser_version", 1) or 1) < PARSER_VERSION:
        # Earlier versions misread real log files: read everything again and
        # forget character names that were detected (not typed in) by them.
        db.reset_logfiles()
        chars = db.get_setting("my_characters", {}) or {}
        db.set_setting("my_characters", {k: v for k, v in chars.items() if v.get("manual")})
        db.set_setting("chatlog_parser_version", PARSER_VERSION)
    my_chars: dict = db.get_setting("my_characters", {}) or {}
    by_folder: dict[str, list[Path]] = {}
    for path in chatlog.find_log_files(game_dir):
        by_folder.setdefault(chatlog.character_folder(path), []).append(path)

    def mtime(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0

    todo: list[tuple[str, Path]] = []
    for folder, paths in by_folder.items():
        paths.sort(key=lambda p: (mtime(p), p.name))
        res.total_files += len(paths)
        if not (my_chars.get(folder) or {}).get("name"):
            # Work out whose logs these are from the most recent files.
            sample: list[chatlog.ChatEntry] = []
            for p in paths[-DETECT_SAMPLE_FILES:]:
                try:
                    sample.extend(chatlog.parse_log_file(p, chatlog.CONVERSATION_TYPES))
                except Exception:  # noqa: BLE001 - reported later when the file is read
                    continue
            me = chatlog.detect_own_name(sample)
            if me:
                my_chars[folder] = {"name": me, "manual": False}
                db.set_setting("my_characters", my_chars)
        res.characters[folder] = (my_chars.get(folder) or {}).get("name", "")
        for p in paths:
            try:
                st = p.stat()
            except OSError:
                continue
            if db.logfile_state(str(p)) != (st.st_size, st.st_mtime):
                todo.append((folder, p))

    for i, (folder, path) in enumerate(todo):
        try:
            st = path.stat()
            data = path.read_bytes()
            entries = chatlog.parse_log_bytes(data, WANTED_TYPES)
            if not entries and not chatlog.layout_ok(data):
                res.unreadable.append(str(path))
            else:
                with db.batch():
                    a, s = ingest_chat_entries(db, entries, str(path), friends_only, res.characters[folder],
                                               auto_add, res)
                res.messages += a
                res.status_updates += s
                if entries:
                    first, last = entries[0].ts, entries[-1].ts
                    res.first_ts = min(res.first_ts or first, first)
                    res.last_ts = max(res.last_ts, last)
            res.files += 1
            db.set_logfile_state(str(path), st.st_size, st.st_mtime)
        except OSError:
            pass  # the game may be writing it right now; retry next scan
        except Exception as e:  # noqa: BLE001 - never let one file stop the scan
            res.errors.append(f"{path.name}: {e.__class__.__name__}: {e}")
        if progress:
            progress(i + 1, len(todo))
    if res.new_friend_ids:
        db.relink_messages()
    return res


def save_screenshot_messages(
    db: Database, lines: list[ParsedLine], screenshot: str, assign_to: int | None = None
) -> int:
    """Store parsed screenshot lines.

    Lines are linked to the friend who sent them; with ``assign_to`` every line
    (including your own replies) is attached to that friend's conversation.
    """
    idx = _friend_index(db)
    msgs = []
    for ln in lines:
        fid = idx.get(ln.sender.lower()) if ln.sender else None
        if assign_to:
            fid = assign_to
        msgs.append(Message(friend_id=fid, ts=ln.ts, channel=ln.channel, sender=ln.sender, text=ln.text,
                            source="screenshot", source_ref=os.path.basename(screenshot)))
        sender_fid = idx.get(ln.sender.lower()) if ln.sender else None
        if sender_fid and ln.channel not in ("Tell (out)", "Other"):
            db.mark_seen(sender_fid, ln.ts, f"screenshot ({ln.channel})")
            if ln.channel != "System":
                db.set_status(sender_fid, "online", ln.ts)
    for who, online in login_events([l.text for l in lines]):
        f_id = idx.get(who.lower())
        if f_id:
            ts = max((l.ts for l in lines), default=0)
            db.set_status(f_id, "online" if online else "offline", ts)
    return db.add_messages(msgs)


def list_images(folder: str) -> list[Path]:
    p = Path(folder)
    if not p.is_dir():
        return []
    return sorted(
        (x for x in p.iterdir() if x.suffix.lower() in (".png", ".jpg", ".jpeg", ".bmp")),
        key=lambda x: x.stat().st_mtime,
    )
