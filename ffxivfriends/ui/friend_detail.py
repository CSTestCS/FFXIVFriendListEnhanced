"""Right-hand panel: profile, notes and conversation history of one friend."""
from __future__ import annotations

import time
from datetime import datetime

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QFormLayout, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ..chatlog import CHANNEL_GROUPS
from ..db import Database, Friend, app_data_dir
from ..worlds import data_center_for
from .util import ago, status_text


MESSAGE_LIMIT = 5000  # newest messages shown before "Show older"

SHORT_CHANNEL = {
    "Free Company": "FC", "Tell (out)": "Tell", "Alliance": "Ally", "Novice Network": "NN",
    "PvP Team": "PvP", "Shout": "Shout", "Party": "Party", "Say": "Say", "Yell": "Yell",
}


class FriendDetail(QWidget):
    changed = Signal(int)            # friend id whose data changed
    refreshRequested = Signal(int)
    screenshotRequested = Signal(int)

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.friend: Friend | None = None
        self._loading = False

        # ---------- header
        self.pic = QLabel()
        self.pic.setFixedSize(128, 128)
        self.pic.setAlignment(Qt.AlignCenter)
        self.pic.setStyleSheet("border:1px solid #444; background:#1d1d22; border-radius:6px")
        self.name = QLabel()
        self.name.setStyleSheet("font-size:18pt; font-weight:600")
        self.name.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.sub = QLabel()
        self.sub.setWordWrap(True)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.fav = QCheckBox("★ Favorite")
        self.fav.toggled.connect(self._save_fav)
        head_text = QVBoxLayout()
        head_text.addWidget(self.name)
        head_text.addWidget(self.sub)
        head_text.addWidget(self.status)
        head_text.addWidget(self.fav)
        head_text.addStretch(1)
        head = QHBoxLayout()
        head.addWidget(self.pic)
        head.addLayout(head_text, 1)

        btns = QHBoxLayout()
        self.lodestone_btn = QPushButton("Open Lodestone")
        self.lodestone_btn.clicked.connect(self._open_lodestone)
        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.setToolTip("Re-download this character's Lodestone page")
        self.refresh_btn.clicked.connect(lambda: self.friend and self.refreshRequested.emit(self.friend.id))
        self.pic_btn = QPushButton("Picture ▾")
        pic_menu = QMenu(self)
        pic_menu.addAction("Crop from a screenshot…", lambda: self.friend and self.screenshotRequested.emit(self.friend.id))
        pic_menu.addAction("Choose image file…", self._choose_picture)
        pic_menu.addAction("Use Lodestone picture", self._clear_picture)
        self.pic_btn.setMenu(pic_menu)
        for b in (self.lodestone_btn, self.refresh_btn, self.pic_btn):
            btns.addWidget(b)
        btns.addStretch(1)

        # ---------- tabs
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_profile(), "Profile")
        self.tabs.addTab(self._build_notes(), "Notes")
        self.tabs.addTab(self._build_chat(), "Conversations")

        lay = QVBoxLayout(self)
        lay.addLayout(head)
        lay.addLayout(btns)
        lay.addWidget(self.tabs, 1)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(600)
        self._save_timer.timeout.connect(self._save_notes)
        self.setEnabled(False)

    # ------------------------------------------------------------- builders
    def _build_profile(self):
        w = QWidget()
        self.profile_form = QFormLayout()
        self.p_labels = {}
        for key, label in [
            ("title", "Title"), ("race", "Race / Clan"), ("gender", "Gender"), ("nameday", "Nameday"),
            ("guardian", "Guardian"), ("city_state", "City-state"), ("grand_company", "Grand Company"),
            ("fc_name", "Free Company"), ("active", "Current job"), ("updated", "Lodestone data"),
        ]:
            lab = QLabel()
            lab.setWordWrap(True)
            lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.p_labels[key] = lab
            self.profile_form.addRow(label + ":", lab)
        self.jobs_grid = QGridLayout()
        self.jobs_grid.setHorizontalSpacing(16)
        self.bio = QLabel()
        self.bio.setWordWrap(True)
        self.bio.setTextInteractionFlags(Qt.TextSelectableByMouse)

        inner = QWidget()
        il = QVBoxLayout(inner)
        il.addLayout(self.profile_form)
        jl = QLabel("<b>Jobs</b>")
        il.addWidget(jl)
        il.addLayout(self.jobs_grid)
        il.addWidget(QLabel("<b>Character profile</b>"))
        il.addWidget(self.bio)
        il.addStretch(1)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(inner)
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        l.addWidget(sc)
        return w

    def _build_notes(self):
        w = QWidget()
        self.tags = QLineEdit()
        self.tags.setPlaceholderText("comma separated, e.g. raid, crafter, RP")
        self.tags.textEdited.connect(lambda *_: self._save_timer.start())
        self.location = QLineEdit()
        self.location.setPlaceholderText("last known location")
        self.location.editingFinished.connect(self._save_location)
        self.met_as = QLineEdit()
        self.met_as.setPlaceholderText("which of your characters you met them on")
        self.met_via = QComboBox()
        self.met_via.setEditable(True)
        self.met_via.addItems(["", *CHANNEL_GROUPS, "In person", "Other"])
        self.met_as.editingFinished.connect(self._save_met)
        self.met_via.currentTextChanged.connect(lambda *_: not self._loading and self._save_met())
        self.status_combo = QComboBox()
        self.status_combo.addItems(["unknown", "online", "offline"])
        self.status_combo.activated.connect(self._save_status)
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("Anything you want to remember about this person…")
        self.notes.textChanged.connect(lambda: not self._loading and self._save_timer.start())
        form = QFormLayout()
        form.addRow("Tags", self.tags)
        met_row = QHBoxLayout()
        met_row.addWidget(self.met_as, 2)
        met_row.addWidget(QLabel("via"))
        met_row.addWidget(self.met_via, 1)
        form.addRow("Met as", met_row)
        row = QHBoxLayout()
        row.addWidget(self.status_combo)
        row.addWidget(self.location, 1)
        form.addRow("Status / location", row)
        l = QVBoxLayout(w)
        l.addLayout(form)
        l.addWidget(self.notes, 1)
        self.saved_lbl = QLabel("")
        self.saved_lbl.setStyleSheet("color:#888")
        l.addWidget(self.saved_lbl)
        return w

    def _build_chat(self):
        w = QWidget()
        self.chat_filter = QLineEdit()
        self.chat_filter.setPlaceholderText("Search conversation…")
        self.chat_filter.textChanged.connect(self._fill_chat)
        self.chat_channel = QComboBox()
        self.chat_channel.addItem("All channels")
        self.chat_channel.currentIndexChanged.connect(self._fill_chat)
        self.everyone = QCheckBox("Everyone")
        self.everyone.setToolTip("Show everyone's messages in the same channel around this friend's\n"
                                 "(FC, party, linkshell… as it looked in game). Untick for just the two of you.")
        self.everyone.setChecked(bool(self.db.get_setting("conversation_everyone", True)))
        self.everyone.toggled.connect(self._everyone_toggled)
        export = QPushButton("Export…")
        export.clicked.connect(self._export_chat)
        top = QHBoxLayout()
        top.addWidget(self.chat_filter, 1)
        top.addWidget(self.chat_channel)
        top.addWidget(self.everyone)
        top.addWidget(export)
        self.chat = QTableWidget(0, 4)
        self.chat.setHorizontalHeaderLabels(["When", "Ch.", "From", "Message"])
        self.chat.verticalHeader().hide()
        self.chat.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.chat.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.chat.setWordWrap(True)
        hh = self.chat.horizontalHeader()
        for c in (0, 1, 2):
            hh.setSectionResizeMode(c, QHeaderView.Interactive)  # sized once per fill (fast)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        self.chat.setTextElideMode(Qt.ElideNone)
        self.chat.setContextMenuPolicy(Qt.CustomContextMenu)
        self.chat.customContextMenuRequested.connect(self._chat_menu)
        self.chat_count = QLabel()
        self.show_all_btn = QPushButton()
        self.show_all_btn.setVisible(False)
        self.show_all_btn.clicked.connect(self._load_all)
        bottom = QHBoxLayout()
        bottom.addWidget(self.chat_count, 1)
        bottom.addWidget(self.show_all_btn)
        l = QVBoxLayout(w)
        l.addLayout(top)
        l.addWidget(self.chat, 1)
        l.addLayout(bottom)
        self._messages = []
        self._total_messages = 0
        self._show_all = False
        return w

    # --------------------------------------------------------------- show
    def show_friend(self, friend: Friend | None, timeout_min: int = 30):
        same = friend is not None and self.friend is not None and friend.id == self.friend.id
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._save_notes()
        if not same:
            self._show_all = False
        self.friend = friend
        self.setEnabled(friend is not None)
        if friend is None:
            self.name.setText("")
            self.sub.setText("Select a friend")
            self.status.clear()
            self.pic.clear()
            for lab in self.p_labels.values():
                lab.clear()
            self._clear_jobs()
            self.bio.clear()
            self._loading = True
            for w in (self.tags, self.location, self.met_as, self.notes):
                w.clear()
            self.met_via.setCurrentText("")
            self._loading = False
            self._messages = []
            self._total_messages = 0
            self.show_all_btn.setVisible(False)
            self.chat.setRowCount(0)
            self.chat_count.clear()
            self.tabs.setTabText(2, "Conversations")
            return
        self._loading = True
        f = friend
        self.name.setText(f.name)
        dc = data_center_for(f.world)
        sub = f"{f.world}" + (f" [{dc}]" if dc else "")
        if f.fc_name:
            sub += f"  ·  «{f.fc_name}»"
        if f.met_text:
            when = datetime.fromtimestamp(f.met_at).strftime("%Y-%m-%d") if f.met_at else ""
            sub += f"<br>Met {f.met_text}" + (f" on {when}" if when else "")
            if f.auto_added:
                sub += " <span style='color:#9fb8d8'>(auto-added from chat logs)</span>"
        if f.lodestone_error:
            sub += f"<br><span style='color:#e88'>Lodestone: {f.lodestone_error}</span>"
        self.sub.setText(sub)
        self.status.setText(status_text(f, timeout_min, rich=True))
        self.fav.blockSignals(True)
        self.fav.setChecked(bool(f.favorite))
        self.fav.blockSignals(False)
        pm = QPixmap(f.image_path) if f.image_path else QPixmap()
        if pm.isNull():
            self.pic.setText("no picture")
        else:
            self.pic.setPixmap(pm.scaled(128, 128, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.lodestone_btn.setEnabled(bool(f.lodestone_id))

        p = self.p_labels
        p["title"].setText(f.title or "—")
        p["race"].setText(" / ".join(x for x in (f.race, f.clan) if x) or "—")
        p["gender"].setText(f.gender or "—")
        p["nameday"].setText(f.nameday or "—")
        p["guardian"].setText(f.guardian or "—")
        p["city_state"].setText(f.city_state or "—")
        p["grand_company"].setText(f.grand_company or "—")
        p["fc_name"].setText(f.fc_name or "—")
        p["active"].setText(f"{f.active_job or 'Level'} {f.active_level}" if f.active_level else "—")
        p["updated"].setText(ago(f.lodestone_updated_at) if f.lodestone_updated_at else "not loaded")
        self._clear_jobs()
        jobs = sorted(f.jobs.items(), key=lambda kv: (-kv[1], kv[0]))
        cols = 3
        for i, (job, lvl) in enumerate(jobs):
            self.jobs_grid.addWidget(QLabel(f"{job}: <b>{lvl}</b>"), i // cols, i % cols)
        self.bio.setText(f.bio or "—")

        # On a refresh of the same friend, leave fields alone while you're editing them.
        def put(widget, setter, value, current):
            if not (same and widget.hasFocus()) and current != value:
                setter(value)

        put(self.tags, self.tags.setText, f.tags, self.tags.text())
        put(self.notes, self.notes.setPlainText, f.notes, self.notes.toPlainText())
        put(self.location, self.location.setText, f.location, self.location.text())
        put(self.met_as, self.met_as.setText, f.met_as, self.met_as.text())
        put(self.met_via, self.met_via.setCurrentText, f.met_via, self.met_via.currentText())
        self.status_combo.setCurrentText(f.status)
        if not same:
            self.saved_lbl.setText("")
        self._loading = False
        self.reload_chat(keep_position=same)

    def _clear_jobs(self):
        while self.jobs_grid.count():
            it = self.jobs_grid.takeAt(0)
            if it.widget():
                it.widget().setParent(None)

    def reload_chat(self, keep_position: bool = True):
        """Reload the conversation. Nothing happens if it didn't change, and the
        scroll position is kept unless you were already at the newest message."""
        if not self.friend:
            return
        limit = None if self._show_all else MESSAGE_LIMIT
        if self.everyone.isChecked():
            msgs, total = self.db.conversation_for(self.friend.id, limit=limit)
        else:
            total = self.db.message_count(self.friend.id)
            msgs = self.db.messages_for(self.friend.id, limit=max(limit or total, 1))
        old_ids = [m.id for m in self._messages]
        new_ids = [m.id for m in msgs]
        if keep_position and new_ids == old_ids:
            return
        # Common case: only newer messages arrived. Append them instead of rebuilding.
        tail = []
        if keep_position and old_ids and old_ids[-1] in new_ids:
            k = new_ids.index(old_ids[-1])
            tail = msgs[k + 1:]
            if new_ids[:k + 1] != old_ids[len(old_ids) - (k + 1):]:
                tail = []  # something older changed (e.g. deleted): rebuild
        unfiltered = not self.chat_filter.text().strip() and self.chat_channel.currentText() == "All channels"
        if tail and unfiltered:
            self._messages = self._messages + tail
            self._total_messages = total
            self._append_rows(tail)
            self._refresh_channels()
            self.tabs.setTabText(2, f"Conversations ({total})")
            return
        self._messages = msgs
        self._total_messages = total
        self._refresh_channels()
        self._fill_chat(keep_position=keep_position)
        self.tabs.setTabText(2, f"Conversations ({total})")

    def _refresh_channels(self):
        chans = sorted({m.channel for m in self._messages})
        cur = self.chat_channel.currentText()
        self.chat_channel.blockSignals(True)
        self.chat_channel.clear()
        self.chat_channel.addItem("All channels")
        self.chat_channel.addItems(chans)
        if cur in chans:
            self.chat_channel.setCurrentText(cur)
        self.chat_channel.blockSignals(False)

    def _everyone_toggled(self, on: bool):
        self.db.set_setting("conversation_everyone", on)
        self.reload_chat(keep_position=False)

    def _load_all(self):
        self._show_all = True
        sb = self.chat.verticalScrollBar()
        from_bottom = sb.maximum() - sb.value()
        self.reload_chat(keep_position=False)
        sb.setValue(sb.maximum() - from_bottom)  # stay on the same message

    def _filtered_messages(self):
        q = self.chat_filter.text().lower().strip()
        ch = self.chat_channel.currentText()
        return [m for m in self._messages
                if (ch == "All channels" or m.channel == ch)
                and (not q or q in m.text.lower() or q in m.sender.lower())]

    def _fill_chat(self, *_, keep_position: bool = False):
        sb = self.chat.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 2
        old_value = sb.value()
        msgs = self._filtered_messages()
        self.chat.setUpdatesEnabled(False)
        try:
            self.chat.setRowCount(0)
            self._write_rows(msgs, 0)
            for c in (0, 1, 2):
                self.chat.resizeColumnToContents(c)
            self.chat.resizeRowsToContents()
        finally:
            self.chat.setUpdatesEnabled(True)
        if keep_position and not at_bottom:
            sb.setValue(old_value)
        else:
            self.chat.scrollToBottom()
        self._update_counts(len(msgs))

    def _append_rows(self, new_msgs):
        """Add new messages at the end without rebuilding the table."""
        sb = self.chat.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 2
        start = self.chat.rowCount()
        self._write_rows(new_msgs, start)
        for r in range(start, self.chat.rowCount()):
            self.chat.resizeRowToContents(r)
        if at_bottom:
            self.chat.scrollToBottom()
        self._update_counts(self.chat.rowCount())

    def _update_counts(self, shown: int):
        hidden = self._total_messages - len(self._messages)
        self.show_all_btn.setVisible(hidden > 0)
        if hidden > 0:
            self.show_all_btn.setText(f"Show {hidden:,} older message(s)")
        self.chat_count.setText(f"{shown:,} message(s)")

    def _write_rows(self, msgs, start: int):
        my_names = {v.get("name") for v in (self.db.get_setting("my_characters", {}) or {}).values()}
        self.chat.setRowCount(start + len(msgs))
        you = QColor("#9fb8d8")
        them = QColor("#f0c060")
        others = QColor("#9a9aa2")
        friend_name = self.friend.name.lower() if self.friend else ""
        for i, m in enumerate(msgs, start):
            sender = m.sender
            if m.channel == "Tell (out)":
                sender = f"You → {m.sender}"
            elif m.sender in my_names:
                sender = "You"
            when = datetime.fromtimestamp(m.ts)
            vals = [when.strftime("%m-%d %H:%M"), SHORT_CHANNEL.get(m.channel, m.channel), sender, m.text]
            tip = f"{when:%Y-%m-%d %H:%M:%S} · {m.channel} · {m.sender} · from {m.source}"
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setToolTip(tip if j < 3 else m.text)
                if j == 0:
                    it.setData(Qt.UserRole, m.id)
                is_friend = (m.sender_name or m.sender).lower() == friend_name and m.channel != "Tell (out)"
                if sender.startswith("You"):
                    if j == 2:
                        it.setForeground(you)
                elif is_friend:
                    if j == 2:
                        it.setForeground(them)
                elif j >= 2:
                    it.setForeground(others)  # someone else in the channel
                self.chat.setItem(i, j, it)

    # -------------------------------------------------------------- saving
    def _save_notes(self):
        if not self.friend or self._loading:
            return
        self.db.update_friend(self.friend.id, notes=self.notes.toPlainText(), tags=self.tags.text().strip())
        self.friend.notes = self.notes.toPlainText()
        self.friend.tags = self.tags.text().strip()
        self.saved_lbl.setText("Saved " + datetime.now().strftime("%H:%M:%S"))
        self.changed.emit(self.friend.id)

    def _save_met(self):
        if not self.friend or self._loading:
            return
        met_as, met_via = self.met_as.text().strip(), self.met_via.currentText().strip()
        if (met_as, met_via) != (self.friend.met_as, self.friend.met_via):
            self.db.update_friend(self.friend.id, met_as=met_as, met_via=met_via)
            self.friend.met_as, self.friend.met_via = met_as, met_via
            self.changed.emit(self.friend.id)

    def _save_fav(self, v):
        if self.friend:
            self.db.update_friend(self.friend.id, favorite=int(v))
            self.changed.emit(self.friend.id)

    def _save_status(self):
        if self.friend:
            self.db.update_friend(self.friend.id, status=self.status_combo.currentText(), status_at=time.time())
            self.changed.emit(self.friend.id)

    def _save_location(self):
        if self.friend and self.location.text() != self.friend.location:
            self.db.update_friend(self.friend.id, location=self.location.text().strip())
            self.friend.location = self.location.text().strip()
            self.changed.emit(self.friend.id)

    def _open_lodestone(self):
        if self.friend and self.friend.lodestone_url:
            QDesktopServices.openUrl(QUrl(self.friend.lodestone_url))

    def _choose_picture(self):
        if not self.friend:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Choose picture", "", "Images (*.png *.jpg *.jpeg *.bmp)")
        if not path:
            return
        pm = QPixmap(path)
        if pm.isNull():
            return
        dest = app_data_dir() / "images" / f"friend_{self.friend.id}_{int(time.time())}.png"
        pm.scaled(512, 512, Qt.KeepAspectRatio, Qt.SmoothTransformation).save(str(dest), "PNG")
        self.db.update_friend(self.friend.id, custom_image_path=str(dest))
        self.changed.emit(self.friend.id)

    def _clear_picture(self):
        if self.friend:
            self.db.update_friend(self.friend.id, custom_image_path="")
            self.changed.emit(self.friend.id)

    def _chat_menu(self, pos):
        rows = sorted({i.row() for i in self.chat.selectedIndexes()})
        if not rows:
            return
        menu = QMenu(self)
        act_copy = menu.addAction("Copy")
        act_del = menu.addAction(f"Delete {len(rows)} message(s)")
        chosen = menu.exec(self.chat.viewport().mapToGlobal(pos))
        if chosen == act_copy:
            from PySide6.QtWidgets import QApplication

            lines = []
            for r in rows:
                lines.append(" | ".join(self.chat.item(r, c).text() for c in range(4)))
            QApplication.clipboard().setText("\n".join(lines))
        elif chosen == act_del:
            if QMessageBox.question(self, "Delete", "Delete the selected messages?") == QMessageBox.Yes:
                for r in rows:
                    self.db.delete_message(self.chat.item(r, 0).data(Qt.UserRole))
                self.reload_chat()

    def _export_chat(self):
        if not self.friend:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export conversation", f"{self.friend.name}.txt", "Text (*.txt)")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as fh:
            for m in self._filtered_messages():
                when = datetime.fromtimestamp(m.ts).strftime("%Y-%m-%d %H:%M")
                fh.write(f"[{when}] [{m.channel}] {m.sender}: {m.text}\n")
