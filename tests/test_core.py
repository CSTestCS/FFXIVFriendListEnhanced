import os
import struct
from datetime import datetime
from pathlib import Path

import pytest

from ffxivfriends import chatlog, lodestone
from ffxivfriends import ingest as ingest_mod
from ffxivfriends.chatparse import group_rows, match_friend_rows, parse_chat_text
from ffxivfriends.db import Database
from ffxivfriends.ingest import AutoAdd, ingest_chat_entries, save_screenshot_messages, scan_chat_logs
from ffxivfriends.names import extract_name
from ffxivfriends.ocr import OcrLine

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.sqlite3")
    yield d
    d.close()


# ----------------------------------------------------------- lodestone
def test_parse_character_basic():
    info = lodestone.parse_character((FIX / "character_basic.html").read_text(encoding="utf-8"), "62735523")
    assert info.name == "Fixture Alpha"
    assert info.world == "Gilgamesh" and info.data_center == "Aether"
    assert info.race == "Miqo'te" and info.clan == "Keeper of the Moon" and info.gender == "Female"
    assert info.grand_company.startswith("Maelstrom")
    assert info.active_level == 57 and info.jobs["Scholar"] == 57
    assert info.avatar_url.startswith("https://")


def test_parse_character_fc():
    info = lodestone.parse_character((FIX / "character_fc.html").read_text(encoding="utf-8"))
    assert info.fc_name == "ChocoboFeathers"
    assert info.fc_id == "9232238498621347029"
    assert info.active_job == "Scholar"


def test_parse_search():
    res = lodestone.parse_search((FIX / "search.html").read_text(encoding="utf-8"))
    assert len(res) > 5
    assert all(r.lodestone_id.isdigit() and r.world == "Gilgamesh" for r in res)


# ------------------------------------------------------------- chatlog
def test_sestring_strips_payloads_and_icons():
    # player link payload around a name + cross-world icon glyph
    payload = b"\x02\x27\x05\x01\x02\x03\x04\x03"
    raw = payload + "Kae Yoshi\ue05dGilgamesh".encode() + b"\x1fhello\x02\x10\x01\x03there"
    text = chatlog.decode_sestring(raw)
    assert text == "Kae YoshiGilgamesh\x1fhello\nthere"


def test_log_roundtrip():
    data = chatlog.build_log_bytes([
        (1700000000, 0x0D, "Kae Yoshi", "hi there"),
        (1700000005, 0x0C, "Kae Yoshi", "hello!"),
        (1700000010, 0x39, "", "Kae Yoshi has logged out."),
    ])
    entries = chatlog.parse_log_bytes(data)
    assert [(e.ts, e.channel, e.sender, e.text) for e in entries] == [
        (1700000000, "Tell", "Kae Yoshi", "hi there"),
        (1700000005, "Tell (out)", "Kae Yoshi", "hello!"),
        (1700000010, "System", "", "Kae Yoshi has logged out."),
    ]


def test_log_garbage_is_rejected():
    assert chatlog.parse_log_bytes(b"\xff" * 64) == []
    assert chatlog.parse_log_bytes(b"") == []


def test_ingest_chatlog(db):
    f = db.add_friend("Kae Yoshi", "Gilgamesh")
    data = chatlog.build_log_bytes([
        (1700000000, 0x0D, "Kae YoshiGilgamesh", "hi there"),
        (1700000001, 0x0A, "Some Stranger", "not a friend"),
        (1700000010, 0x39, "", "Kae Yoshi has logged out."),
    ])
    added, status = ingest_chat_entries(db, chatlog.parse_log_bytes(data), "x.log")
    assert added == 1 and status == 1
    f2 = db.get_friend(f.id)
    assert f2.status == "offline" and f2.last_seen_at == 1700000000
    # re-import is de-duplicated
    assert ingest_chat_entries(db, chatlog.parse_log_bytes(data), "x.log")[0] == 0


def test_scan_chat_logs(db, tmp_path):
    db.add_friend("Kae Yoshi", "Gilgamesh")
    logdir = tmp_path / "FFXIV_CHR0040000000000000" / "log"
    logdir.mkdir(parents=True)
    (logdir / "00000000.log").write_bytes(chatlog.build_log_bytes([
        (1700000000, 0x18, "Kae Yoshi", "o/", "Gilgamesh"),
        (1700000001, 0x18, "Me Myself", "hi Kae"),
    ]))
    r = scan_chat_logs(db, str(tmp_path))
    assert (r.files, r.messages, r.status_updates) == (1, 2, 0)  # Kae's line + your reply
    assert r.characters == {"FFXIV_CHR0040000000000000": "Me Myself"}
    r = scan_chat_logs(db, str(tmp_path))
    assert (r.files, r.messages) == (0, 0)  # unchanged file is skipped


# ------------------------------------------------------- screenshot OCR
def test_parse_chat_text():
    ref = datetime(2026, 12, 22, 21, 0)
    lines = [
        "[20:41] Kae Yoshi >> are you coming to the party?",
        "it starts at nine",
        "[20:42] >>Kae Yoshi: yes! omw",
        "[20:43] [FC]<Bob Builder> hello all",
        "[20:44] (1Jane Doe) pull?",
        "[20:45] [2]<Jane Doe> ls chat",
        "[20:46] Some Body shouts: WTS stuff",
        "[20:47] Kae Yoshi has logged out.",
    ]
    out = parse_chat_text(lines, ref)
    assert [(p.channel, p.sender) for p in out] == [
        ("Tell", "Kae Yoshi"), ("Tell (out)", "Kae Yoshi"), ("Free Company", "Bob Builder"),
        ("Party", "Jane Doe"), ("LS2", "Jane Doe"), ("Shout", "Some Body"), ("System", "Kae Yoshi"),
    ]
    assert out[0].text == "are you coming to the party? it starts at nine"
    assert datetime.fromtimestamp(out[0].ts).strftime("%H:%M") == "20:41"


def test_parse_chat_text_yesterday():
    ref = datetime(2026, 12, 22, 0, 10)
    out = parse_chat_text(["[23:55] Kae Yoshi: late"], ref)
    assert datetime.fromtimestamp(out[0].ts).day == 21


def test_save_screenshot_messages(db):
    f = db.add_friend("Kae Yoshi", "Gilgamesh")
    lines = parse_chat_text(["[20:41] Kae Yoshi >> hi", "[20:42] >>Kae Yoshi: hey"], datetime(2026, 12, 22, 21, 0))
    assert save_screenshot_messages(db, lines, "shot.png") == 2
    assert [m.channel for m in db.messages_for(f.id)] == ["Tell", "Tell (out)"]
    assert db.get_friend(f.id).status == "online"


def test_friend_list_rows():
    ocr = [
        OcrLine("Kae Yoshi", 10, 100, 80, 12), OcrLine("Limsa Lominsa Lower Decks", 200, 101, 150, 12),
        OcrLine("Jane Doe", 10, 130, 70, 12),
        OcrLine("Kae Yosh1", 10, 160, 70, 12),
    ]
    rows = group_rows(ocr)
    assert rows[0] == "Kae Yoshi   Limsa Lominsa Lower Decks"
    m = match_friend_rows(rows, ["Kae Yoshi", "Jane Doe"])
    assert (m[0].friend_name, m[0].location) == ("Kae Yoshi", "Limsa Lominsa Lower Decks")
    assert (m[1].friend_name, m[1].location) == ("Jane Doe", "")
    assert m[2].friend_name == "Kae Yoshi"  # fuzzy match of OCR noise


def test_extract_name():
    assert extract_name("Kae YoshiGilgamesh") == "Kae Yoshi"
    assert extract_name("(\ue0911Kae Yoshi)") == "Kae Yoshi"
    assert extract_name("Kae Yoshi@Siren") == "Kae Yoshi"


def test_relink_on_add(db):
    data = chatlog.build_log_bytes([(1700000000, 0x0D, "Kae Yoshi", "hi")])
    ingest_chat_entries(db, chatlog.parse_log_bytes(data), "x.log", friends_only=False)
    f = db.add_friend("Kae Yoshi", "Gilgamesh")
    assert db.message_count(f.id) == 1


# ------------------------------------------------------------- auto-add
def _write_logs(root, folder, files):
    d = root / folder / "log"
    d.mkdir(parents=True, exist_ok=True)
    for i, entries in enumerate(files):
        p = d / f"{i:08d}.log"
        p.write_bytes(chatlog.build_log_bytes(entries))
        os.utime(p, (1700000000 + i * 100, 1700000000 + i * 100))


def test_player_link_world():
    data = chatlog.build_log_bytes([(1700000000, 0x0E, "Kae Yoshi", "hi", "Siren")])
    e = chatlog.parse_log_bytes(data)[0]
    assert (e.sender, e.sender_world, e.linked) == ("Kae Yoshi", "Siren", True)


def test_auto_add_from_logs(db, tmp_path):
    _write_logs(tmp_path, "FFXIV_CHR01", [[
        (1700000000, 0x0B, "Loud Seller", "WTS stuff", "Gilgamesh"),      # shout: not a meeting
        (1700000010, 0x0E, "Party Pal", "hello team", "Siren"),           # party: added
        (1700000011, 0x0E, "Main Char", "hi!"),                           # you (not a link)
        (1700000020, 0x0D, "Tell Buddy", "psst", "Faerie"),               # tell: added
        (1700000030, 0x0E, "Main Char", "gg"),
    ]])
    _write_logs(tmp_path, "FFXIV_CHR02", [[
        (1700000100, 0x18, "Alt Char", "hey FC"),
        (1700000101, 0x18, "Fc Mate", "welcome back", "Gilgamesh"),
        (1700000102, 0x18, "Alt Char", "ty"),
    ]])
    r = scan_chat_logs(db, str(tmp_path), friends_only=True, auto_add=AutoAdd(enabled=True))
    got = {(f.name, f.world, f.met_as, f.met_via, f.auto_added) for f in db.list_friends()}
    assert got == {
        ("Party Pal", "Siren", "Main Char", "Party", 1),
        ("Tell Buddy", "Faerie", "Main Char", "Tell", 1),
        ("Fc Mate", "Gilgamesh", "Alt Char", "Free Company", 1),
    }
    assert len(r.new_friend_ids) == 3
    assert sorted(db.all_met_as()) == ["Alt Char", "Main Char"]
    pal = db.find_friend("Party Pal")
    assert db.message_count(pal.id) == 3  # their line + your two party replies


def test_auto_add_disabled_and_ignore(db, tmp_path):
    _write_logs(tmp_path, "FFXIV_CHR01", [[
        (1700000010, 0x0E, "Party Pal", "hello", "Siren"),
        (1700000011, 0x0E, "Main Char", "hi"),
    ]])
    scan_chat_logs(db, str(tmp_path), auto_add=AutoAdd(enabled=False))
    assert db.list_friends() == []
    db.reset_logfiles()
    scan_chat_logs(db, str(tmp_path), auto_add=AutoAdd(enabled=True))
    pal = db.find_friend("Party Pal")
    db.delete_friend(pal.id)
    db.ignore("Party Pal", "Siren")
    db.reset_logfiles()
    scan_chat_logs(db, str(tmp_path), auto_add=AutoAdd(enabled=True))
    assert db.list_friends() == []


def test_met_info_keeps_earliest_and_fills_manual_friend(db, tmp_path):
    f = db.add_friend("Old Friend", "Siren")
    _write_logs(tmp_path, "FFXIV_CHR01", [
        [(1700000000, 0x18, "Old Friend", "first time", "Siren"), (1700000001, 0x18, "Main Char", "hi")],
        [(1700005000, 0x0D, "Old Friend", "later tell", "Siren")],
    ])
    scan_chat_logs(db, str(tmp_path), auto_add=AutoAdd(enabled=True))
    f = db.get_friend(f.id)
    assert (f.met_as, f.met_via, f.met_at, f.auto_added) == ("Main Char", "Free Company", 1700000000, 0)


def test_same_name_other_world_is_a_different_person(db, tmp_path):
    db.add_friend("Same Name", "Siren")
    _write_logs(tmp_path, "FFXIV_CHR01", [[
        (1700000010, 0x0E, "Same Name", "hello", "Odin"),
        (1700000011, 0x0E, "Main Char", "hi"),
    ]])
    scan_chat_logs(db, str(tmp_path), auto_add=AutoAdd(enabled=True))
    assert sorted((f.name, f.world) for f in db.list_friends()) == [("Same Name", "Odin"), ("Same Name", "Siren")]


def test_migrates_old_database(tmp_path):
    import sqlite3

    p = tmp_path / "old.sqlite3"
    from ffxivfriends import db as dbmod

    old_schema = dbmod.SCHEMA.replace(
        """    location TEXT NOT NULL DEFAULT '',
    met_as TEXT NOT NULL DEFAULT '',
    met_via TEXT NOT NULL DEFAULT '',
    met_at REAL NOT NULL DEFAULT 0,
    auto_added INTEGER NOT NULL DEFAULT 0
);""", "    location TEXT NOT NULL DEFAULT ''\n);")
    assert old_schema != dbmod.SCHEMA
    con = sqlite3.connect(p)
    con.executescript(old_schema)
    con.execute("INSERT INTO friends(name, world) VALUES ('Kae Yoshi', 'Siren')")
    con.commit()
    con.close()
    d = Database(p)
    f = d.find_friend("Kae Yoshi")
    assert f.met_as == "" and f.auto_added == 0
    d.update_friend(f.id, met_as="Main Char")
    assert d.all_met_as() == ["Main Char"]
    d.close()


# ------------------------------------------- real-format regression test
# Byte patterns copied from a real FFXIV log file (names replaced).
def _real_entry(ts: int, code: int, payload: bytes) -> bytes:
    return struct.pack("<IHH", ts, code, 0) + payload


def _real_file(blobs: list[bytes]) -> bytes:
    ends, pos = [], 0
    for b in blobs:
        pos += len(b)
        ends.append(pos)
    # The game always writes 1000 offset slots; unused ones repeat the end.
    ends += [pos] * (1000 - len(ends))
    return struct.pack("<II", 0, 1000) + struct.pack("<1000I", *ends) + b"".join(blobs)


def _link(name: bytes, world_byte: int, unk: int = 0x10) -> bytes:
    body = bytes([0x01, unk, world_byte, 0x01, 0xFF, len(name) + 1]) + name
    return b"\x02\x27" + bytes([len(body) + 1]) + body + b"\x03"


END_LINK = b"\x02\x27\x07\xcf\x01\x01\x01\xff\x01\x03"

REAL_BLOBS = [
    # system line: empty sender
    _real_entry(1797653150, 0x0003, b"\x1f\x1fWelcome to Siren!"),
    # FC login notice: link whose world is "1" (unknown)
    _real_entry(1797654268, 0x2246, b"\x1f\x1f" + _link(b"Fira Friend", 0x01, 0x01) + b"Fira Friend" + END_LINK
                + b" has logged in."),
    # your own FC line: plain name, no link
    _real_entry(1797654274, 0x0018, b"\x1fMain Char\x1fHiya Fira!"),
    # a friend's FC line: link (world 57 = Siren) + diamond marker + name
    _real_entry(1797654288, 0x0018, b"\x1f" + _link(b"Fira Friend", 0x3A) + "\u2666".encode() + b"Fira Friend"
                + END_LINK + b"\x1fhellos :D"),
    # cross-world alliance line: colour payloads, party glyph, world icon + world name
    _real_entry(1797655223, 0x000F, b"\x1f\x02\x13\x03\xe9b\x03" + _link(b"Ally Person", 0x37, 0x1F)
                + "\ue071".encode() + b"\x02\x13\x03\xe9c\x03\x02\x13\x02\xec\x03Ally Person" + END_LINK
                + b"\x02\x12\x02Y\x03Faerie\x02\x13\x02\xec\x03\x1fwow, okay thanks red"),
    # battle message (type 0x29 with relation bits) - must not become a person
    _real_entry(1797655300, 0x3129, b"\x1f\x1f  \xee\x81\xaf " + _link(b"Some Fighter", 0x60) + b"Some Fighter"
                + END_LINK + b" takes 8400 damage."),
]


def test_real_format_parsing():
    entries = chatlog.parse_log_bytes(_real_file(REAL_BLOBS))
    got = [(e.channel, e.sender, e.sender_world, e.linked, e.text) for e in entries]
    assert got == [
        ("Notice", "", "", False, "Welcome to Siren!"),
        ("FC Login", "", "", False, "Fira Friend has logged in."),
        ("Free Company", "Main Char", "", False, "Hiya Fira!"),
        ("Free Company", "Fira Friend", "Siren", True, "hellos :D"),
        ("Alliance", "Ally Person", "Faerie", True, "wow, okay thanks red"),
        ("0x29", "", "", False, "Some Fighter takes 8400 damage."),
    ]
    assert chatlog.detect_own_name(entries) == "Main Char"


def test_real_format_auto_add(db, tmp_path):
    d = tmp_path / "FFXIV_CHR0040000012345678" / "log"
    d.mkdir(parents=True)
    (d / "00000000.log").write_bytes(_real_file(REAL_BLOBS))
    r = scan_chat_logs(db, str(tmp_path), auto_add=AutoAdd(enabled=True))
    assert r.characters == {"FFXIV_CHR0040000012345678": "Main Char"}
    got = sorted((f.name, f.world, f.met_as, f.met_via) for f in db.list_friends())
    assert got == [("Ally Person", "Faerie", "Main Char", "Alliance"),
                   ("Fira Friend", "Siren", "Main Char", "Free Company")]
    fira = db.find_friend("Fira Friend")
    assert fira.status == "online"


def test_own_replies_are_attached(db, tmp_path):
    _write_logs(tmp_path, "FFXIV_CHR01", [[
        (1700000000, 0x0A, "Main Char", "Whatcha queued for?"),          # before the friend speaks
        (1700000010, 0x0A, "Pal Person", "dungeons", "Siren"),
        (1700000020, 0x0A, "Main Char", "Let's do that"),                # reply
        (1700000030, 0x18, "Main Char", "unrelated FC line, nobody answers"),
        (1700009000, 0x0A, "Main Char", "much later, nobody around"),
    ]])
    db.add_friend("Pal Person", "Siren")
    scan_chat_logs(db, str(tmp_path), auto_add=AutoAdd(enabled=False))
    f = db.find_friend("Pal Person")
    assert [(m.sender, m.text) for m in db.messages_for(f.id)] == [
        ("Main Char", "Whatcha queued for?"), ("Pal Person", "dungeons"), ("Main Char", "Let's do that")]


def test_existing_install_rereads_logs_after_parser_fix(db, tmp_path):
    d = tmp_path / "FFXIV_CHR01" / "log"
    d.mkdir(parents=True)
    p = d / "00000000.log"
    p.write_bytes(_real_file(REAL_BLOBS))
    # an older version had already marked the file as read (and found nothing)
    db.set_logfile_state(str(p), p.stat().st_size, p.stat().st_mtime)
    db.set_setting("my_characters", {"FFXIV_CHR01": {"name": "Wrong Guess", "manual": False}})
    r = scan_chat_logs(db, str(tmp_path), auto_add=AutoAdd(enabled=True))
    assert r.files == 1 and r.characters == {"FFXIV_CHR01": "Main Char"}
    assert len(db.list_friends()) == 2


def test_one_bad_file_does_not_stop_the_scan(db, tmp_path, monkeypatch):
    _write_logs(tmp_path, "FFXIV_CHR01", [
        [(1700000000, 0x18, "Pal One", "first", "Siren"), (1700000001, 0x18, "Main Char", "hi")],
        [(1700000100, 0x18, "Pal Two", "boom", "Siren")],
        [(1700000200, 0x18, "Pal Three", "third", "Siren")],
    ])
    d = tmp_path / "FFXIV_CHR01" / "log"
    (d / "00000009.log").write_bytes(b"\xff" * 5000)  # garbage file
    real_ingest = ingest_mod.ingest_chat_entries

    def flaky(db_, entries, *a, **k):
        if any(e.text == "boom" for e in entries):
            raise ValueError("simulated failure")
        return real_ingest(db_, entries, *a, **k)

    monkeypatch.setattr(ingest_mod, "ingest_chat_entries", flaky)
    seen = []
    r = scan_chat_logs(db, str(tmp_path), auto_add=AutoAdd(enabled=True), progress=lambda a, b: seen.append((a, b)))
    names = sorted(f.name for f in db.list_friends())
    assert names == ["Pal One", "Pal Three"]
    assert len(r.errors) == 1 and "simulated failure" in r.errors[0]
    assert [os.path.basename(u) for u in r.unreadable] == ["00000009.log"]
    assert seen[-1] == (4, 4) and r.total_files == 4


def test_folder_reports(tmp_path):
    _write_logs(tmp_path, "FFXIV_CHR01", [
        [(1600000000, 0x18, "Pal One", "old")],
        [(1700000000, 0x18, "Pal One", "new"), (1700000050, 0x29, "", "battle")],
    ])
    (tmp_path / "FFXIV_CHR01" / "log" / "00000009.log").write_bytes(b"\xff" * 100)
    [r] = chatlog.folder_reports(tmp_path)
    assert (r.files, r.readable, r.lines, r.first_ts, r.last_ts) == (3, 2, 3, 1600000000, 1700000050)
    assert r.unreadable == ["00000009.log"]


def test_friend_added_later_gets_full_history(db, tmp_path):
    _write_logs(tmp_path, "FFXIV_CHR01", [[
        (1700000000, 0x0A, "Main Char", "hey, nice glam"),
        (1700000010, 0x0A, "Later Friend", "thank you!", "Siren"),
        (1700000020, 0x0A, "Main Char", "where's the hat from?"),
        (1700000030, 0x0D, "Later Friend", "add me!", "Siren"),
        (1700000040, 0x0C, "Later Friend", "done :)", "Siren"),
        (1700000050, 0x0B, "Loud Seller", "WTS", "Siren"),
    ]])
    # read with auto-add off and the default "keep everyone's lines"
    scan_chat_logs(db, str(tmp_path), friends_only=False, auto_add=AutoAdd(enabled=False))
    assert db.list_friends() == []
    f = db.add_friend("Later Friend", "Siren")  # e.g. added by hand weeks later
    assert [m.text for m in db.messages_for(f.id)] == [
        "hey, nice glam", "thank you!", "where's the hat from?", "add me!", "done :)"]
    with db._lock:
        assert db.conn.execute("SELECT COUNT(*) FROM messages WHERE sender_name='Loud Seller'").fetchone()[0] == 1


def test_overwritten_log_files_keep_old_history(db, tmp_path):
    """The game reuses 00000000.log every session; earlier contents must survive in the app."""
    f = db.add_friend("Daily Friend", "Siren")
    d = tmp_path / "FFXIV_CHR01" / "log"
    d.mkdir(parents=True)
    p = d / "00000000.log"
    p.write_bytes(chatlog.build_log_bytes([(1700000000, 0x18, "Daily Friend", "monday", "Siren")]))
    os.utime(p, (1700000000, 1700000000))
    scan_chat_logs(db, str(tmp_path), friends_only=False)
    p.write_bytes(chatlog.build_log_bytes([(1700090000, 0x18, "Daily Friend", "tuesday", "Siren")]))
    os.utime(p, (1700090000, 1700090000))
    scan_chat_logs(db, str(tmp_path), friends_only=False)
    assert [m.text for m in db.messages_for(f.id)] == ["monday", "tuesday"]


def test_migrates_old_messages_table(tmp_path):
    import sqlite3

    from ffxivfriends import db as dbmod

    old = dbmod.SCHEMA.replace(""",
    sender_name TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
    partner TEXT NOT NULL DEFAULT '' COLLATE NOCASE
);""", "\n);").replace("CREATE INDEX IF NOT EXISTS messages_sender_name ON messages(sender_name);", "").replace(
        "CREATE INDEX IF NOT EXISTS messages_partner ON messages(partner);", "")
    assert "sender_name" not in old
    p = tmp_path / "old_msgs.sqlite3"
    con = sqlite3.connect(p)
    con.executescript(old)
    con.execute("INSERT INTO messages(friend_id, ts, channel, sender, text, source, hash) "
                "VALUES (NULL, 1700000000, 'Say', 'Old PalSiren', 'from v1', 'chatlog', 'h1')")
    con.commit()
    con.close()
    d = Database(p)
    f = d.add_friend("Old Pal", "Siren")
    assert [m.text for m in d.messages_for(f.id)] == ["from v1"]
    d.close()


def test_conversation_includes_everyone_in_the_channel(db, tmp_path):
    _write_logs(tmp_path, "FFXIV_CHR01", [[
        (1700000000, 0x18, "Other Member", "morning FC"),                # context (before)
        (1700000060, 0x18, "Pal Person", "hi all", "Siren"),             # the friend
        (1700000090, 0x18, "Main Char", "hey Pal"),                      # you
        (1700000120, 0x18, "Other Member", "o/ Pal", "Siren"),           # context (after)
        (1700000130, 0x0D, "Stranger Tell", "private to you", "Siren"),  # tells aren't context
        (1700000140, 0x0B, "Loud Seller", "WTS", "Siren"),               # other channel
        (1700090000, 0x18, "Other Member", "next day, Pal not around"),  # outside the window
    ]])
    f = db.add_friend("Pal Person", "Siren")
    scan_chat_logs(db, str(tmp_path), friends_only=False)
    msgs, total = db.conversation_for(f.id)
    assert [(m.sender_name, m.text) for m in msgs] == [
        ("Other Member", "morning FC"), ("Pal Person", "hi all"), ("Main Char", "hey Pal"),
        ("Other Member", "o/ Pal")]
    assert total == 4
    assert [m.text for m in db.conversation_for(f.id, limit=2)[0]] == ["hey Pal", "o/ Pal"]
    # public shouts are now kept for everyone too
    with db._lock:
        assert db.conn.execute("SELECT COUNT(*) FROM messages WHERE sender_name='Loud Seller'").fetchone()[0] == 1
