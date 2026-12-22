"""Glue between parsers and the database."""
from __future__ import annotations

import os
from pathlib import Path

from . import chatlog
from .chatparse import ParsedLine, login_events
from .db import Database, Message
from .names import extract_name


def _friend_index(db: Database) -> dict[str, int]:
    return {f.name.lower(): f.id for f in db.list_friends()}


def ingest_chat_entries(
    db: Database, entries: list[chatlog.ChatEntry], source_ref: str, friends_only: bool = True
) -> tuple[int, int]:
    """Store chat log entries. Returns (messages_added, status_updates)."""
    idx = _friend_index(db)
    msgs: list[Message] = []
    status_updates = 0
    for e in entries:
        name = extract_name(e.sender)
        fid = idx.get(name.lower()) if name else None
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
                f_id = idx.get(who.lower())
                if f_id:
                    db.set_status(f_id, "online" if online else "offline", e.ts)
                    if online:
                        db.mark_seen(f_id, e.ts, "login message")
                    status_updates += 1
                    break
    added = db.add_messages(msgs)
    return added, status_updates


def scan_chat_logs(db: Database, game_dir: str | None, friends_only: bool = True) -> tuple[int, int, int]:
    """Read new/changed log files. Returns (files_read, messages_added, status_updates)."""
    files_read = added = status = 0
    for path in chatlog.find_log_files(game_dir):
        try:
            st = path.stat()
        except OSError:
            continue
        size, mtime = db.logfile_state(str(path))
        if size == st.st_size and mtime == st.st_mtime:
            continue
        try:
            entries = chatlog.parse_log_file(path)
        except OSError:
            continue  # the game may be writing it right now; retry next scan
        a, s = ingest_chat_entries(db, entries, str(path), friends_only)
        added += a
        status += s
        files_read += 1
        db.set_logfile_state(str(path), st.st_size, st.st_mtime)
    return files_read, added, status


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
