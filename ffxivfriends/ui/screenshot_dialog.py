"""Import a game screenshot: read the chat via OCR, crop a portrait, read the friend list."""
from __future__ import annotations

import os
import time
from datetime import datetime

from PIL import Image
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDialog, QGroupBox, QHBoxLayout, QHeaderView,
    QLabel, QMessageBox, QPlainTextEdit, QPushButton, QRadioButton, QSplitter, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import ocr
from ..chatparse import group_rows, match_friend_rows, parse_chat_text
from ..db import Database, app_data_dir
from ..ingest import save_screenshot_messages
from .canvas import ImageCanvas
from .workers import run_job


class ScreenshotDialog(QDialog):
    dataChanged = Signal()

    def __init__(self, db: Database, paths: list[str], index: int = 0, parent=None, preselect_friend: int | None = None):
        super().__init__(parent)
        self.db = db
        self.paths = list(paths)
        self.index = index
        self.preselect_friend = preselect_friend
        self.setWindowTitle("Import screenshot")
        self.resize(1400, 860)
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)

        self.canvas = ImageCanvas()
        self.canvas.regionChanged.connect(self._region_changed)

        # ---------------- mode selection
        mode_box = QGroupBox("Draw a box on the screenshot for…")
        self.mode_group = QButtonGroup(self)
        ml = QVBoxLayout(mode_box)
        for i, (kind, label) in enumerate(
            [("chat", "Chat window (blue)"), ("portrait", "Character portrait (gold)"),
             ("friends", "In-game friend list (green)")]
        ):
            rb = QRadioButton(label)
            rb.setProperty("kind", kind)
            self.mode_group.addButton(rb, i)
            ml.addWidget(rb)
            if i == 0:
                rb.setChecked(True)
        self.mode_group.buttonToggled.connect(self._mode_changed)
        self.square = QCheckBox("Keep portrait square")
        self.square.setChecked(True)
        self.square.toggled.connect(lambda v: setattr(self.canvas, "portrait_square", v))
        ml.addWidget(self.square)
        self.remember = QCheckBox("Remember chat / friend-list boxes for next screenshots")
        self.remember.setChecked(True)
        ml.addWidget(self.remember)

        # ---------------- chat
        chat_box = QGroupBox("Conversation")
        cl = QVBoxLayout(chat_box)
        self.ocr_btn = QPushButton("Read chat text (OCR)")
        self.ocr_btn.clicked.connect(self.run_chat_ocr)
        self.raw = QPlainTextEdit()
        self.raw.setPlaceholderText("Recognised chat text appears here. You can correct it before saving.")
        self.raw.textChanged.connect(self.update_preview)
        self.preview = QTableWidget(0, 4)
        self.preview.setHorizontalHeaderLabels(["Time", "Channel", "Sender", "Message"])
        for c in (0, 1, 2):
            self.preview.horizontalHeader().setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.preview.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.preview.verticalHeader().hide()
        self.preview.verticalHeader().setDefaultSectionSize(22)
        self.preview.setWordWrap(False)
        self.preview.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.attach = QComboBox()
        self.save_chat_btn = QPushButton("Save conversation")
        self.save_chat_btn.clicked.connect(self.save_chat)
        row = QHBoxLayout()
        row.addWidget(QLabel("Attach to:"))
        row.addWidget(self.attach, 1)
        row.addWidget(self.save_chat_btn)
        cl.addWidget(self.ocr_btn)
        cl.addWidget(self.raw, 2)
        cl.addWidget(self.preview, 3)
        cl.addLayout(row)

        # ---------------- portrait
        por_box = QGroupBox("Portrait")
        pl = QHBoxLayout(por_box)
        self.por_preview = QLabel()
        self.por_preview.setFixedSize(72, 72)
        self.por_preview.setStyleSheet("border:1px solid #555")
        self.por_preview.setAlignment(Qt.AlignCenter)
        self.por_friend = QComboBox()
        self.save_por_btn = QPushButton("Use as picture")
        self.save_por_btn.clicked.connect(self.save_portrait)
        pl.addWidget(self.por_preview)
        pl.addWidget(self.por_friend, 1)
        pl.addWidget(self.save_por_btn)

        # ---------------- friend list
        fl_box = QGroupBox("Online status / location from friend list")
        fl = QVBoxLayout(fl_box)
        self.fl_btn = QPushButton("Read friend list (OCR)")
        self.fl_btn.clicked.connect(self.run_friend_ocr)
        self.fl_table = QTableWidget(0, 3)
        self.fl_table.setHorizontalHeaderLabels(["Friend", "Status", "Location"])
        self.fl_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.fl_table.verticalHeader().hide()
        self.fl_table.verticalHeader().setDefaultSectionSize(22)
        self.fl_apply = QPushButton("Apply status")
        self.fl_apply.clicked.connect(self.apply_friend_list)
        fl.addWidget(self.fl_btn)
        fl.addWidget(self.fl_table)
        fl.addWidget(self.fl_apply)
        self._fl_matches = []

        # ---------------- navigation
        self.info = QLabel()
        self.prev_btn = QPushButton("◀ Previous")
        self.next_btn = QPushButton("Next ▶")
        self.done_btn = QPushButton("Done with this screenshot")
        self.done_btn.setToolTip("Remove it from the inbox (the image file itself is not touched)")
        self.prev_btn.clicked.connect(lambda: self.go(self.index - 1))
        self.next_btn.clicked.connect(lambda: self.go(self.index + 1))
        self.done_btn.clicked.connect(self.mark_done)
        nav = QHBoxLayout()
        nav.addWidget(self.prev_btn)
        nav.addWidget(self.next_btn)
        nav.addStretch(1)
        nav.addWidget(self.done_btn)

        side = QWidget()
        sl = QVBoxLayout(side)
        sl.addWidget(mode_box)
        sl.addWidget(chat_box, 3)
        sl.addWidget(por_box)
        sl.addWidget(fl_box, 1)
        split = QSplitter()
        split.addWidget(self.canvas)
        split.addWidget(side)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)

        lay = QVBoxLayout(self)
        lay.addWidget(self.info)
        lay.addWidget(split, 1)
        lay.addLayout(nav)

        self.reload_friends()
        self.go(index)

    # ------------------------------------------------------------ helpers
    @property
    def path(self) -> str:
        return self.paths[self.index] if self.paths else ""

    def reload_friends(self):
        friends = self.db.list_friends()
        self.attach.clear()
        self.attach.addItem("Automatic (by sender name)", None)
        self.por_friend.clear()
        for f in friends:
            self.attach.addItem(f"{f.name} ({f.world})", f.id)
            self.por_friend.addItem(f"{f.name} ({f.world})", f.id)
        if self.preselect_friend:
            i = self.attach.findData(self.preselect_friend)
            if i >= 0:
                self.attach.setCurrentIndex(i)
                self.por_friend.setCurrentIndex(i - 1)

    def go(self, index: int):
        if not self.paths:
            return
        self.index = max(0, min(index, len(self.paths) - 1))
        pm = QPixmap(self.path)
        self.canvas.set_image(pm)
        for kind in ("chat", "friends"):
            self.canvas.set_region_fraction(kind, self.db.get_setting(f"region_{kind}"))
        self.raw.clear()
        self.fl_table.setRowCount(0)
        self.por_preview.clear()
        ts = datetime.fromtimestamp(os.path.getmtime(self.path)).strftime("%Y-%m-%d %H:%M")
        self.info.setText(
            f"<b>{os.path.basename(self.path)}</b> &nbsp; taken {ts} &nbsp; ({self.index + 1} of {len(self.paths)})"
            " &nbsp; — drag to draw a box, mouse-wheel to zoom"
        )
        self.prev_btn.setEnabled(self.index > 0)
        self.next_btn.setEnabled(self.index < len(self.paths) - 1)

    def _mode_changed(self, btn, checked):
        if checked:
            self.canvas.mode = btn.property("kind")

    def _region_changed(self, kind):
        if kind in ("chat", "friends") and self.remember.isChecked():
            frac = self.canvas.region_fraction(kind)
            if frac:
                self.db.set_setting(f"region_{kind}", frac)
        if kind == "portrait":
            pm = self.canvas.crop("portrait")
            if pm:
                self.por_preview.setPixmap(pm.scaled(72, 72, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _crop_pil(self, kind: str) -> Image.Image | None:
        r = self.canvas.region(kind)
        img = Image.open(self.path)
        if r is None:
            return img
        rr = r.toAlignedRect()
        return img.crop((rr.x(), rr.y(), rr.x() + rr.width(), rr.y() + rr.height()))

    def _ocr_opts(self):
        return dict(engine=self.db.get_setting("ocr_engine", "auto"),
                    tesseract_path=self.db.get_setting("tesseract_path", ""))

    # --------------------------------------------------------------- chat
    def run_chat_ocr(self):
        if self.canvas.region("chat") is None:
            QMessageBox.information(self, "Chat area", "Draw a box around the chat window first "
                                    "(select 'Chat window' and drag on the screenshot).")
            return
        img = self._crop_pil("chat")
        self.ocr_btn.setEnabled(False)
        self.ocr_btn.setText("Reading…")
        run_job(ocr.recognize, img, **self._ocr_opts(), on_done=self._chat_done, on_fail=self._ocr_fail)

    def _chat_done(self, lines):
        self.ocr_btn.setEnabled(True)
        self.ocr_btn.setText("Read chat text (OCR)")
        self.raw.setPlainText("\n".join(l.text for l in lines))

    def _ocr_fail(self, msg):
        for b, t in ((self.ocr_btn, "Read chat text (OCR)"), (self.fl_btn, "Read friend list (OCR)")):
            b.setEnabled(True)
            b.setText(t)
        QMessageBox.warning(self, "OCR failed", msg)

    def parsed(self):
        ref = datetime.fromtimestamp(os.path.getmtime(self.path)) if self.path else datetime.now()
        return parse_chat_text(self.raw.toPlainText().splitlines(), ref)

    def update_preview(self):
        rows = self.parsed()
        self.preview.setRowCount(len(rows))
        for i, p in enumerate(rows):
            vals = [datetime.fromtimestamp(p.ts).strftime("%H:%M"), p.channel, p.sender, p.text]
            for j, v in enumerate(vals):
                self.preview.setItem(i, j, QTableWidgetItem(v))

    def save_chat(self):
        rows = self.parsed()
        if not rows:
            QMessageBox.information(self, "Nothing to save", "No chat lines recognised yet.")
            return
        fid = self.attach.currentData()
        n = save_screenshot_messages(self.db, rows, self.path, assign_to=fid)
        unmatched = sum(1 for r in rows if not fid and not self.db.find_friend(r.sender))
        msg = f"Saved {n} new line(s)."
        if unmatched:
            msg += (f"\n{unmatched} line(s) aren't from a friend on your list; they are stored but not "
                    "attached. Pick a friend in 'Attach to' to attach the whole conversation.")
        QMessageBox.information(self, "Saved", msg)
        self.dataChanged.emit()

    # ----------------------------------------------------------- portrait
    def save_portrait(self):
        pm = self.canvas.crop("portrait")
        fid = self.por_friend.currentData()
        if pm is None or fid is None:
            QMessageBox.information(self, "Portrait", "Select 'Character portrait', drag a box around the "
                                    "character, and choose which friend it belongs to.")
            return
        if pm.width() > 512:
            pm = pm.scaled(512, 512, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        dest = app_data_dir() / "images" / f"friend_{fid}_{int(time.time())}.png"
        pm.save(str(dest), "PNG")
        self.db.update_friend(fid, custom_image_path=str(dest))
        self.dataChanged.emit()
        QMessageBox.information(self, "Portrait", "Picture saved.")

    # -------------------------------------------------------- friend list
    def run_friend_ocr(self):
        if self.canvas.region("friends") is None:
            QMessageBox.information(self, "Friend list", "Open your in-game Friend List, take a screenshot, then "
                                    "select 'In-game friend list' and drag a box around the list.")
            return
        img = self._crop_pil("friends")
        self.fl_btn.setEnabled(False)
        self.fl_btn.setText("Reading…")
        run_job(ocr.recognize, img, **self._ocr_opts(), on_done=self._friends_done, on_fail=self._ocr_fail)

    def _friends_done(self, lines):
        self.fl_btn.setEnabled(True)
        self.fl_btn.setText("Read friend list (OCR)")
        names = [f.name for f in self.db.list_friends()]
        self._fl_matches = match_friend_rows(group_rows(lines), names)
        self.fl_table.setRowCount(len(self._fl_matches))
        for i, m in enumerate(self._fl_matches):
            status = "online" if m.location else "offline?"
            for j, v in enumerate([m.friend_name, status, m.location]):
                it = QTableWidgetItem(v)
                if j == 2:
                    it.setFlags(it.flags() | Qt.ItemIsEditable)
                self.fl_table.setItem(i, j, it)
        if not self._fl_matches:
            QMessageBox.information(self, "Friend list", "None of your saved friends were recognised in that area.")

    def apply_friend_list(self):
        ts = os.path.getmtime(self.path)
        n = 0
        for i, m in enumerate(self._fl_matches):
            f = self.db.find_friend(m.friend_name)
            if not f:
                continue
            loc = self.fl_table.item(i, 2).text().strip()
            if loc:
                self.db.set_status(f.id, "online", ts, loc)
                self.db.mark_seen(f.id, ts, "friend list screenshot")
            else:
                self.db.set_status(f.id, "offline", ts, "")
            n += 1
        self.dataChanged.emit()
        QMessageBox.information(self, "Friend list", f"Updated {n} friend(s).")

    # ---------------------------------------------------------------- nav
    def mark_done(self):
        if not self.path:
            return
        self.db.mark_screenshot(self.path, 1)
        self.paths.pop(self.index)
        self.dataChanged.emit()
        if not self.paths:
            self.accept()
            return
        self.go(min(self.index, len(self.paths) - 1))
