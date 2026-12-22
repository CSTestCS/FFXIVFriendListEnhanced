from __future__ import annotations

import time

from ..db import Friend


def ago(ts: float) -> str:
    if not ts:
        return "never"
    d = time.time() - ts
    if d < 0:
        d = 0
    if d < 60:
        return "just now"
    if d < 3600:
        return f"{int(d // 60)} min ago"
    if d < 86400:
        return f"{int(d // 3600)} h ago"
    if d < 86400 * 60:
        return f"{int(d // 86400)} days ago"
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def effective_status(f: Friend, timeout_min: int) -> str:
    """'online', 'recent' (was online, but information is stale), 'offline' or 'unknown'."""
    if f.status == "online":
        return "online" if time.time() - f.status_at <= timeout_min * 60 else "recent"
    return f.status or "unknown"


STATUS_ORDER = {"online": 0, "recent": 1, "offline": 2, "unknown": 3}
STATUS_COLOR = {"online": "#4cd964", "recent": "#e0b040", "offline": "#888888", "unknown": "#666666"}


def status_text(f: Friend, timeout_min: int, rich: bool = False) -> str:
    st = effective_status(f, timeout_min)
    if st == "online":
        txt = "● Online" + (f" — {f.location}" if f.location else "")
    elif st == "recent":
        txt = f"◐ Was online {ago(f.status_at)}" + (f" — {f.location}" if f.location else "")
    elif st == "offline":
        txt = f"○ Offline (as of {ago(f.status_at)})" if f.status_at else "○ Offline"
    else:
        txt = "Status unknown"
    if f.last_seen_at:
        txt += f"  ·  last seen {ago(f.last_seen_at)}" + (f" via {f.last_seen_source}" if f.last_seen_source else "")
    if rich:
        return f"<span style='color:{STATUS_COLOR[st]}'>{txt}</span>"
    return txt
