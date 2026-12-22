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
PARSER_VERSION = 2  # bump to make existing installs re-read all chat logs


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
    # Your own lines carry no recipient. Attach them to the friend you were
    # talking with in the same channel (who spoke within REPLY_WINDOW before or after).
    last_friend: dict[int, tuple[int, float]] = {}   # chat type -> (friend id, ts)
    pending_mine: dict[int, list[Message]] = {}       # chat type -> your lines waiting for a friend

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
                if world and not friend.world:
                    db.update_friend(friend.id, world=world)
                    friend.world = world

        fid = friend.id if friend else None
        if e.type in chatlog.CONVERSATION_TYPES and is_me:
            mine = Message(friend_id=None, ts=e.ts, channel=e.channel, sender=e.sender, text=e.text,
                           source="chatlog", source_ref=source_ref)
            lf = last_friend.get(e.type)
            if lf and e.ts - lf[1] <= REPLY_WINDOW:
                mine.friend_id = lf[0]
                msgs.append(mine)
            else:
                pending_mine.setdefault(e.type, []).append(mine)
            continue
        if e.type in chatlog.CONVERSATION_TYPES and fid is not None:
            last_friend[e.type] = (fid, e.ts)
            for mine in pending_mine.pop(e.type, []):
                if e.ts - mine.ts <= REPLY_WINDOW:
                    mine.friend_id = fid
                    msgs.append(mine)
        if e.type in chatlog.CONVERSATION_TYPES:
            if friends_only and fid is None:
                continue
            msgs.append(Message(friend_id=fid, ts=e.ts, channel=e.channel, sender=e.sender, text=e.text,
                                source="chatlog", source_ref=source_ref))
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
        msgs.extend(m for ms in pending_mine.values() for m in ms)
    for fid, (ts, group) in met_updates.items():
        f = next((x for x in friends if x.id == fid), None)
        if f is None or (f.met_at and f.met_at <= ts):
            continue
        db.update_friend(fid, met_at=ts, met_via=group, met_as=me or f.met_as)
    added = db.add_messages(msgs)
    return added, status_updates


def scan_chat_logs(
    db: Database,
    game_dir: str | None,
    friends_only: bool = True,
    auto_add: AutoAdd | None = None,
) -> ScanResult:
    """Read new/changed log files (oldest first, so "met" dates are the earliest)."""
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

    for folder, paths in by_folder.items():
        paths.sort(key=lambda p: (p.stat().st_mtime if p.exists() else 0, p.name))
        info = my_chars.get(folder) or {}
        me = info.get("name", "")
        parsed: dict[Path, list[chatlog.ChatEntry]] = {}
        if not me:
            # Work out whose logs these are from all files in the folder.
            sample: list[chatlog.ChatEntry] = []
            for p in paths:
                try:
                    parsed[p] = chatlog.parse_log_file(p)
                except OSError:
                    continue
                sample.extend(parsed[p])
            me = chatlog.detect_own_name(sample)
            if me:
                my_chars[folder] = {"name": me, "manual": False}
                db.set_setting("my_characters", my_chars)
        res.characters[folder] = me

        for path in paths:
            try:
                st = path.stat()
            except OSError:
                continue
            size, mtime = db.logfile_state(str(path))
            if size == st.st_size and mtime == st.st_mtime:
                continue
            try:
                entries = parsed.get(path) or chatlog.parse_log_file(path)
            except OSError:
                continue  # the game may be writing it right now; retry next scan
            a, s = ingest_chat_entries(db, entries, str(path), friends_only, me, auto_add, res)
            res.messages += a
            res.status_updates += s
            res.files += 1
            db.set_logfile_state(str(path), st.st_size, st.st_mtime)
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
