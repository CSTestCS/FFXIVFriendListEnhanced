import struct
from datetime import datetime
from pathlib import Path

import pytest

from ffxivfriends import chatlog, lodestone
from ffxivfriends.chatparse import group_rows, match_friend_rows, parse_chat_text
from ffxivfriends.db import Database
from ffxivfriends.ingest import ingest_chat_entries, save_screenshot_messages, scan_chat_logs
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
    (logdir / "00000000.log").write_bytes(chatlog.build_log_bytes([(1700000000, 0x18, "Kae Yoshi", "o/")]))
    assert scan_chat_logs(db, str(tmp_path)) == (1, 1, 0)
    assert scan_chat_logs(db, str(tmp_path)) == (0, 0, 0)  # unchanged file is skipped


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
