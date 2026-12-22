"""SQLite storage for friends, notes, chat messages, screenshots and settings."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
import time
from dataclasses import dataclass, field, fields
from pathlib import Path


def app_data_dir() -> Path:
    base = os.environ.get("FFXIVFRIENDS_DATA_DIR")
    if base:
        p = Path(base)
    elif os.name == "nt":
        p = Path(os.environ.get("APPDATA", Path.home())) / "FFXIVFriendListEnhanced"
    else:
        p = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "FFXIVFriendListEnhanced"
    p.mkdir(parents=True, exist_ok=True)
    (p / "images").mkdir(exist_ok=True)
    return p


SCHEMA = """
CREATE TABLE IF NOT EXISTS friends (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    world TEXT NOT NULL DEFAULT '',
    lodestone_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    race TEXT NOT NULL DEFAULT '',
    clan TEXT NOT NULL DEFAULT '',
    gender TEXT NOT NULL DEFAULT '',
    nameday TEXT NOT NULL DEFAULT '',
    guardian TEXT NOT NULL DEFAULT '',
    city_state TEXT NOT NULL DEFAULT '',
    grand_company TEXT NOT NULL DEFAULT '',
    fc_name TEXT NOT NULL DEFAULT '',
    fc_id TEXT NOT NULL DEFAULT '',
    active_job TEXT NOT NULL DEFAULT '',
    active_level INTEGER NOT NULL DEFAULT 0,
    jobs_json TEXT NOT NULL DEFAULT '{}',
    bio TEXT NOT NULL DEFAULT '',
    avatar_url TEXT NOT NULL DEFAULT '',
    portrait_url TEXT NOT NULL DEFAULT '',
    avatar_path TEXT NOT NULL DEFAULT '',
    custom_image_path TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '',
    favorite INTEGER NOT NULL DEFAULT 0,
    added_at REAL NOT NULL DEFAULT 0,
    lodestone_updated_at REAL NOT NULL DEFAULT 0,
    lodestone_error TEXT NOT NULL DEFAULT '',
    last_seen_at REAL NOT NULL DEFAULT 0,
    last_seen_source TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unknown',
    status_at REAL NOT NULL DEFAULT 0,
    location TEXT NOT NULL DEFAULT '',
    met_as TEXT NOT NULL DEFAULT '',
    met_via TEXT NOT NULL DEFAULT '',
    met_at REAL NOT NULL DEFAULT 0,
    auto_added INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS friends_name_world ON friends(name COLLATE NOCASE, world COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    friend_id INTEGER REFERENCES friends(id) ON DELETE SET NULL,
    ts REAL NOT NULL,
    channel TEXT NOT NULL DEFAULT '',
    sender TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    source_ref TEXT NOT NULL DEFAULT '',
    hash TEXT NOT NULL UNIQUE,
    sender_name TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
    partner TEXT NOT NULL DEFAULT '' COLLATE NOCASE
);
CREATE INDEX IF NOT EXISTS messages_friend ON messages(friend_id, ts);
CREATE INDEX IF NOT EXISTS messages_sender_name ON messages(sender_name);
CREATE INDEX IF NOT EXISTS messages_partner ON messages(partner);
CREATE INDEX IF NOT EXISTS messages_channel_ts ON messages(channel, ts);

CREATE TABLE IF NOT EXISTS screenshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    added_at REAL NOT NULL,
    processed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS logfiles (
    path TEXT PRIMARY KEY,
    size INTEGER NOT NULL DEFAULT 0,
    mtime REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS ignored (
    name TEXT NOT NULL COLLATE NOCASE,
    world TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
    PRIMARY KEY (name, world)
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


@dataclass
class Friend:
    id: int = 0
    name: str = ""
    world: str = ""
    lodestone_id: str = ""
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
    jobs_json: str = "{}"
    bio: str = ""
    avatar_url: str = ""
    portrait_url: str = ""
    avatar_path: str = ""
    custom_image_path: str = ""
    notes: str = ""
    tags: str = ""
    favorite: int = 0
    added_at: float = 0.0
    lodestone_updated_at: float = 0.0
    lodestone_error: str = ""
    last_seen_at: float = 0.0
    last_seen_source: str = ""
    status: str = "unknown"
    status_at: float = 0.0
    location: str = ""
    met_as: str = ""      # which of *your* characters you were playing
    met_via: str = ""     # channel group: Party, Tell, Free Company, ...
    met_at: float = 0.0   # first time they appeared in your logs
    auto_added: int = 0   # 1 = added automatically from chat logs

    @property
    def met_text(self) -> str:
        if not (self.met_as or self.met_via):
            return ""
        parts = []
        if self.met_as:
            parts.append(f"as {self.met_as}")
        if self.met_via:
            parts.append(f"via {self.met_via}")
        return " ".join(parts)

    @property
    def jobs(self) -> dict[str, int]:
        try:
            return json.loads(self.jobs_json or "{}")
        except ValueError:
            return {}

    @property
    def tag_list(self) -> list[str]:
        return [t.strip() for t in self.tags.split(",") if t.strip()]

    @property
    def lodestone_url(self) -> str:
        if not self.lodestone_id:
            return ""
        return f"https://na.finalfantasyxiv.com/lodestone/character/{self.lodestone_id}/"

    @property
    def image_path(self) -> str:
        """Best local picture: user crop first, then the Lodestone face."""
        for p in (self.custom_image_path, self.avatar_path):
            if p and os.path.exists(p):
                return p
        return ""


FRIEND_FIELDS = [f.name for f in fields(Friend)]


@dataclass
class Message:
    id: int = 0
    friend_id: int | None = None
    ts: float = 0.0
    channel: str = ""
    sender: str = ""
    text: str = ""
    source: str = ""
    source_ref: str = ""
    sender_name: str = ""  # "First Last" of the sender (filled in automatically)
    partner: str = ""      # for your own lines: who you were talking to


PRIVATE_CHANNELS = {"Tell", "Tell (out)"}
CONTEXT_WINDOW = 600.0  # seconds of surrounding channel chat shown around a friend's lines


def message_hash(ts: float, channel: str, sender: str, text: str, source: str) -> str:
    # Screenshots are OCR'd, so timestamps are approximate: don't include the
    # exact second for them, only the minute, to de-duplicate re-imports.
    tkey = int(ts // 60) if source == "screenshot" else int(ts)
    raw = f"{tkey}|{channel}|{sender}|{text}|{source}"
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()


class Database:
    def __init__(self, path: str | Path | None = None):
        self.path = str(path or (app_data_dir() / "friends.sqlite3"))
        self._lock = threading.RLock()
        self._batch_depth = 0
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._migrate()
        self.conn.executescript(SCHEMA)
        self._commit()

    def _commit(self) -> None:
        if self._batch_depth == 0:
            self.conn.commit()

    @contextmanager
    def batch(self):
        """Group many writes into one transaction (much faster on Windows)."""
        with self._lock:
            self._batch_depth += 1
            try:
                yield
            except BaseException:
                self._batch_depth -= 1
                if self._batch_depth == 0:
                    self.conn.rollback()
                raise
            else:
                self._batch_depth -= 1
                if self._batch_depth == 0:
                    self.conn.commit()

    def _migrate(self) -> None:
        """Add columns introduced after the first release to existing databases."""
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(friends)").fetchall()}
        for col, ddl in [] if not cols else [  # fresh database: SCHEMA creates everything
            ("met_as", "TEXT NOT NULL DEFAULT ''"),
            ("met_via", "TEXT NOT NULL DEFAULT ''"),
            ("met_at", "REAL NOT NULL DEFAULT 0"),
            ("auto_added", "INTEGER NOT NULL DEFAULT 0"),
        ]:
            if col not in cols:
                self.conn.execute(f"ALTER TABLE friends ADD COLUMN {col} {ddl}")
        mcols = {r[1] for r in self.conn.execute("PRAGMA table_info(messages)").fetchall()}
        if mcols and "sender_name" not in mcols:
            from .names import extract_name

            self.conn.execute("ALTER TABLE messages ADD COLUMN sender_name TEXT NOT NULL DEFAULT '' COLLATE NOCASE")
            self.conn.execute("ALTER TABLE messages ADD COLUMN partner TEXT NOT NULL DEFAULT '' COLLATE NOCASE")
            rows = self.conn.execute("SELECT id, sender FROM messages").fetchall()
            self.conn.executemany("UPDATE messages SET sender_name=? WHERE id=?",
                                  [(extract_name(r[1]), r[0]) for r in rows])
        self._commit()

    # ------------------------------------------------------------ settings
    def get_setting(self, key: str, default=None):
        with self._lock:
            row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value"])
        except ValueError:
            return default

    def set_setting(self, key: str, value) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)),
            )
            self._commit()

    # ------------------------------------------------------------- friends
    def _row_to_friend(self, row: sqlite3.Row) -> Friend:
        return Friend(**{k: row[k] for k in row.keys() if k in FRIEND_FIELDS})

    def list_friends(self) -> list[Friend]:
        with self._lock:
            rows = self.conn.execute("SELECT * FROM friends ORDER BY name COLLATE NOCASE").fetchall()
        return [self._row_to_friend(r) for r in rows]

    def get_friend(self, friend_id: int) -> Friend | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM friends WHERE id=?", (friend_id,)).fetchone()
        return self._row_to_friend(row) if row else None

    def find_friend(self, name: str, world: str = "") -> Friend | None:
        with self._lock:
            if world:
                row = self.conn.execute(
                    "SELECT * FROM friends WHERE name=? COLLATE NOCASE AND world=? COLLATE NOCASE", (name, world)
                ).fetchone()
            else:
                row = self.conn.execute("SELECT * FROM friends WHERE name=? COLLATE NOCASE", (name,)).fetchone()
        return self._row_to_friend(row) if row else None

    def match_friend(self, name: str, world: str = "", friends: list[Friend] | None = None) -> Friend | None:
        """Find the friend a chat sender refers to.

        Same name + same world wins; a friend with an unknown world matches any
        world; if the sender's world is unknown, a unique name match is used.
        """
        cands = [f for f in (friends if friends is not None else self.list_friends())
                 if f.name.lower() == name.lower()]
        if not cands:
            return None
        if world:
            for f in cands:
                if f.world.lower() == world.lower():
                    return f
            for f in cands:
                if not f.world:
                    return f
            return None
        return cands[0] if len(cands) == 1 else None

    # ------------------------------------------------------------ ignored
    def ignore(self, name: str, world: str = "") -> None:
        with self._lock:
            self.conn.execute("INSERT OR IGNORE INTO ignored(name, world) VALUES(?, ?)", (name, world or ""))
            self._commit()

    def is_ignored(self, name: str, world: str = "") -> bool:
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM ignored WHERE name=? AND (world=? OR world='' OR ?='')", (name, world or "", world or "")
            ).fetchone()
        return row is not None

    def ignored_count(self) -> int:
        with self._lock:
            return self.conn.execute("SELECT COUNT(*) FROM ignored").fetchone()[0]

    def clear_ignored(self) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM ignored")
            self._commit()

    def rename_met_as(self, old: str, new: str) -> None:
        with self._lock:
            self.conn.execute("UPDATE friends SET met_as=? WHERE met_as=?", (new, old))
            self._commit()

    def all_met_via(self) -> list[str]:
        with self._lock:
            rows = self.conn.execute("SELECT DISTINCT met_via FROM friends WHERE met_via != ''").fetchall()
        return sorted((r[0] for r in rows), key=str.lower)

    def all_met_as(self) -> list[str]:
        with self._lock:
            rows = self.conn.execute("SELECT DISTINCT met_as FROM friends WHERE met_as != ''").fetchall()
        return sorted((r[0] for r in rows), key=str.lower)

    def add_friend(self, name: str, world: str, relink: bool = True, **extra) -> Friend:
        data = {"name": name.strip(), "world": world.strip(), "added_at": time.time(), **extra}
        cols = ", ".join(data)
        qs = ", ".join("?" for _ in data)
        with self._lock:
            cur = self.conn.execute(f"INSERT INTO friends({cols}) VALUES({qs})", tuple(data.values()))
            self._commit()
            fid = cur.lastrowid
        # Re-attach any previously logged messages from this person.
        if relink:
            self.relink_messages()
        return self.get_friend(fid)

    def update_friend(self, friend_id: int, **values) -> None:
        values = {k: v for k, v in values.items() if k in FRIEND_FIELDS and k != "id"}
        if not values:
            return
        sets = ", ".join(f"{k}=?" for k in values)
        with self._lock:
            self.conn.execute(f"UPDATE friends SET {sets} WHERE id=?", (*values.values(), friend_id))
            self._commit()

    def delete_friend(self, friend_id: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM friends WHERE id=?", (friend_id,))
            self._commit()

    def mark_seen(self, friend_id: int, ts: float, source: str) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE friends SET last_seen_at=?, last_seen_source=? WHERE id=? AND last_seen_at < ?",
                (ts, source, friend_id, ts),
            )
            self._commit()

    def set_status(self, friend_id: int, status: str, ts: float, location: str | None = None) -> None:
        with self._lock:
            row = self.conn.execute("SELECT status_at FROM friends WHERE id=?", (friend_id,)).fetchone()
            if row is None or row["status_at"] > ts:
                return  # don't overwrite newer information with older
            if location is None:
                self.conn.execute(
                    "UPDATE friends SET status=?, status_at=? WHERE id=?", (status, ts, friend_id)
                )
            else:
                self.conn.execute(
                    "UPDATE friends SET status=?, status_at=?, location=? WHERE id=?",
                    (status, ts, location, friend_id),
                )
            self._commit()

    def all_tags(self) -> list[str]:
        tags: set[str] = set()
        for f in self.list_friends():
            tags.update(f.tag_list)
        return sorted(tags, key=str.lower)

    # ------------------------------------------------------------ messages
    def add_messages(self, msgs: list[Message]) -> int:
        """Insert messages, ignoring duplicates. Returns number inserted."""
        from .names import extract_name

        added = 0
        with self._lock:
            for m in msgs:
                h = message_hash(m.ts, m.channel, m.sender, m.text, m.source)
                cur = self.conn.execute(
                    "INSERT OR IGNORE INTO messages(friend_id, ts, channel, sender, text, source, source_ref, hash,"
                    " sender_name, partner) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (m.friend_id, m.ts, m.channel, m.sender, m.text, m.source, m.source_ref, h,
                     m.sender_name or extract_name(m.sender), m.partner),
                )
                if cur.rowcount == 0 and m.friend_id is not None:
                    # already stored without a friend (e.g. read before you added them): link it now
                    self.conn.execute("UPDATE messages SET friend_id=? WHERE hash=? AND friend_id IS NULL",
                                      (m.friend_id, h))
                added += cur.rowcount
            self._commit()
        return added

    def messages_for(self, friend_id: int, limit: int = 5000) -> list[Message]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM messages WHERE friend_id=? ORDER BY ts DESC, id DESC LIMIT ?", (friend_id, limit)
            ).fetchall()
        out = [Message(**{k: r[k] for k in r.keys() if k != "hash"}) for r in rows]
        out.reverse()
        return out

    def _context_intervals(self, friend_id: int, window: float) -> list[tuple[str, float, float]]:
        """Time ranges (per channel) around everything said by/to this friend."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT channel, ts FROM messages WHERE friend_id=? ORDER BY channel, ts", (friend_id,)
            ).fetchall()
        out: list[tuple[str, float, float]] = []
        for ch, ts in rows:
            if ch in PRIVATE_CHANNELS:
                continue
            lo, hi = ts - window, ts + window
            if out and out[-1][0] == ch and lo <= out[-1][2]:
                out[-1] = (ch, out[-1][1], max(out[-1][2], hi))
            else:
                out.append((ch, lo, hi))
        return out

    def conversation_for(self, friend_id: int, limit: int | None = 5000,
                         window: float = CONTEXT_WINDOW) -> tuple[list[Message], int]:
        """The friend's messages plus everyone else's lines in the same channels
        around them (FC, party, linkshell... as it looked in game).

        Returns (newest ``limit`` messages in time order, total available).
        Tells are private: only tells with this friend are included.
        """
        intervals = self._context_intervals(friend_id, window)
        rows: dict[int, sqlite3.Row] = {}
        with self._lock:
            for r in self.conn.execute("SELECT * FROM messages WHERE friend_id=?", (friend_id,)):
                rows[r["id"]] = r
            # SQLite limits the number of terms per query, so ask in chunks.
            for i in range(0, len(intervals), 300):
                chunk = intervals[i:i + 300]
                cond = " OR ".join("(channel=? AND ts BETWEEN ? AND ?)" for _ in chunk)
                params = [v for iv in chunk for v in iv]
                for r in self.conn.execute(f"SELECT * FROM messages WHERE {cond}", params):
                    rows[r["id"]] = r
        ordered = sorted(rows.values(), key=lambda r: (r["ts"], r["id"]))
        total = len(ordered)
        if limit is not None:
            ordered = ordered[-limit:]
        return [Message(**{k: r[k] for k in r.keys() if k != "hash"}) for r in ordered], total

    def message_count(self, friend_id: int) -> int:
        with self._lock:
            return self.conn.execute("SELECT COUNT(*) FROM messages WHERE friend_id=?", (friend_id,)).fetchone()[0]

    def delete_message(self, message_id: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM messages WHERE id=?", (message_id,))
            self._commit()

    def relink_messages(self) -> int:
        """Attach unassigned messages to friends: their own lines (by sender name)
        and your replies to them (by conversation partner)."""
        changed = 0
        seen: set[str] = set()
        with self._lock:
            for f in self.list_friends():
                key = f.name.lower()
                if key in seen:
                    continue  # same name on several worlds: first one wins
                seen.add(key)
                cur = self.conn.execute(
                    "UPDATE messages SET friend_id=? WHERE friend_id IS NULL AND (sender_name=? OR partner=?)",
                    (f.id, f.name, f.name),
                )
                changed += cur.rowcount
            self._commit()
        return changed

    # --------------------------------------------------------- screenshots
    def add_screenshot(self, path: str) -> bool:
        with self._lock:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO screenshots(path, added_at) VALUES(?, ?)", (path, time.time())
            )
            self._commit()
            return cur.rowcount > 0

    def pending_screenshots(self) -> list[str]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT path FROM screenshots WHERE processed=0 ORDER BY added_at"
            ).fetchall()
        return [r["path"] for r in rows if os.path.exists(r["path"])]

    def mark_screenshot(self, path: str, processed: int = 1) -> None:
        with self._lock:
            self.conn.execute("UPDATE screenshots SET processed=? WHERE path=?", (processed, path))
            self._commit()

    def known_screenshot(self, path: str) -> bool:
        with self._lock:
            return self.conn.execute("SELECT 1 FROM screenshots WHERE path=?", (path,)).fetchone() is not None

    # ------------------------------------------------------------ logfiles
    def reset_logfiles(self) -> None:
        """Forget which chat log files were read, so the next scan reads them all again."""
        with self._lock:
            self.conn.execute("DELETE FROM logfiles")
            self._commit()

    def logfile_state(self, path: str) -> tuple[int, float]:
        with self._lock:
            row = self.conn.execute("SELECT size, mtime FROM logfiles WHERE path=?", (path,)).fetchone()
        return (row["size"], row["mtime"]) if row else (-1, 0.0)

    def set_logfile_state(self, path: str, size: int, mtime: float) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO logfiles(path, size, mtime) VALUES(?,?,?) "
                "ON CONFLICT(path) DO UPDATE SET size=excluded.size, mtime=excluded.mtime",
                (path, size, mtime),
            )
            self._commit()

    def close(self) -> None:
        with self._lock:
            self.conn.close()
