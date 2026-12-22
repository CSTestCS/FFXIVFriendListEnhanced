from __future__ import annotations

import csv
import os
import time
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QShortcut, QColor, QDesktopServices, QIcon, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QGroupBox, QHeaderView,
    QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox, QPushButton, QSplitter,
    QSystemTrayIcon, QTableWidget, QTableWidgetItem, QTableWidgetSelectionRange, QToolBar, QVBoxLayout, QWidget,
)

from .. import __version__
from ..chatlog import find_log_files
from ..db import Database, Friend
from ..ingest import AutoAdd, list_images, scan_chat_logs
from ..services import lodestone_fields
from ..worlds import DATA_CENTERS, WORLD_TO_DC, data_center_for
from .add_friend import AddFriendDialog
from .friend_detail import FriendDetail
from .log_report import LogReportDialog
from .screenshot_dialog import ScreenshotDialog
from .settings_dialog import SettingsDialog, default_screenshot_dir, setting
from .util import STATUS_COLOR, STATUS_ORDER, ago, effective_status, status_text
from .workers import run_job

class _ScanSignals(QObject):
    progress = Signal(int, int)  # emitted from the scan thread, delivered on the UI thread


SORTS = [
    ("Name", lambda f, c: f.name.lower()),
    ("Status (online first)", lambda f, c: (STATUS_ORDER[effective_status(f, c.timeout)], -f.last_seen_at)),
    ("Last seen", lambda f, c: -f.last_seen_at),
    ("Recently added", lambda f, c: -f.added_at),
    ("World", lambda f, c: (f.world.lower(), f.name.lower())),
    ("Data center", lambda f, c: (data_center_for(f.world), f.world, f.name.lower())),
    ("Free Company", lambda f, c: (f.fc_name.lower() or "~", f.name.lower())),
    ("Level (highest)", lambda f, c: -f.active_level),
    ("Most messages", lambda f, c: -c.msg_counts.get(f.id, 0)),
    ("First met (newest)", lambda f, c: -(f.met_at or 0)),
    ("First met (oldest)", lambda f, c: f.met_at or float("inf")),
    ("Met as", lambda f, c: (f.met_as.lower() or "~", f.name.lower())),
]
COLUMNS = ["★", "", "Name", "World", "Met", "Free Company", "Job", "Status", "Location", "Last seen", "Tags"]
COLUMN_SORT = {2: "Name", 3: "World", 4: "Met as", 5: "Free Company", 6: "Level (highest)",
               7: "Status (online first)", 9: "Last seen"}
STATUS_COL = 7


class MainWindow(QMainWindow):
    def __init__(self, db: Database, icon: QIcon | None = None):
        super().__init__()
        self.db = db
        self.setWindowTitle(f"FFXIV Friend List Enhanced {__version__}")
        if icon:
            self.setWindowIcon(icon)
        self.resize(1400, 850)
        self.friends: list[Friend] = []
        self.msg_counts: dict[int, int] = {}
        self._thumbs: dict[str, QPixmap] = {}
        self._refresh_queue: list[int] = []
        self._refreshing = False
        self._chatlog_busy = False
        self._ss_dialog: ScreenshotDialog | None = None
        self._scan_signals = _ScanSignals()
        self._scan_signals.progress.connect(self._scan_progress)

        self._build_toolbar()
        self._build_filters()
        self._build_table()
        self.detail = FriendDetail(db)
        self.detail.changed.connect(self._friend_changed)
        self.detail.refreshRequested.connect(lambda fid: self.queue_refresh([fid], front=True))
        self.detail.screenshotRequested.connect(self.import_screenshot_for)

        split = QSplitter()
        split.addWidget(self.filter_panel)
        split.addWidget(self.table)
        split.addWidget(self.detail)
        split.setStretchFactor(1, 3)
        split.setStretchFactor(2, 2)
        split.setSizes([230, 760, 520])
        self.setCentralWidget(split)
        self.status_lbl = QLabel()
        self.statusBar().addPermanentWidget(self.status_lbl)

        self.tray = QSystemTrayIcon(icon or QIcon(), self)
        self.tray.setToolTip("FFXIV Friend List Enhanced")
        self.tray.activated.connect(self._tray_activated)
        tray_menu = QMenu(self)
        tray_menu.addAction("Open FFXIV Friend List", self.bring_to_front)
        tray_menu.addAction("Scan chat logs now", self.poll_chatlogs)
        tray_menu.addSeparator()
        tray_menu.addAction("Quit", self.quit_app)
        self.tray.setContextMenu(tray_menu)
        self._quitting = False
        self._told_about_tray = False
        self.tray.messageClicked.connect(self.open_inbox)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

        # timers
        self.ss_timer = QTimer(self)
        self.ss_timer.timeout.connect(self.poll_screenshots)
        self.cl_timer = QTimer(self)
        self.cl_timer.timeout.connect(self.poll_chatlogs)
        self.tick = QTimer(self)
        self.tick.timeout.connect(self.refresh_table)
        self.tick.start(60_000)

        self.apply_settings()
        self.reload()
        QTimer.singleShot(1500, self.auto_refresh_lodestone)

    # ------------------------------------------------------------- build ui
    def _build_toolbar(self):
        tb = QToolBar("Main")
        tb.setMovable(False)
        tb.setIconSize(QSize(18, 18))
        tb.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.addToolBar(tb)

        def act(text, slot, shortcut=None, tip=None, checkable=False):
            a = QAction(text, self)
            a.triggered.connect(slot)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            if tip:
                a.setToolTip(tip)
            a.setCheckable(checkable)
            tb.addAction(a)
            return a

        act("＋ Add friend", self.add_friend, "Ctrl+N")
        act("⟳ Refresh Lodestone", lambda: self.queue_refresh([f.id for f in self.friends]),
            tip="Re-download Lodestone info for every friend (slowly, to be polite)")
        tb.addSeparator()
        self.ss_action = act("📷 Screenshot logging", self.toggle_screenshot_logging, checkable=True,
                             tip="Watch the FFXIV screenshot folder for new screenshots")
        self.inbox_action = act("Inbox (0)", self.open_inbox, tip="Screenshots waiting to be imported")
        act("Import screenshot…", self.import_screenshot_file, "Ctrl+I")
        tb.addSeparator()
        self.cl_action = act("💬 Chat log import", self.toggle_chatlog, checkable=True,
                             tip="Read conversations from the chat log files FFXIV saves on disk")
        act("Scan now", self.poll_chatlogs, tip="Read new chat log files now")
        act("Log report", self.open_log_report, tip="Which chat log files were found and read")
        tb.addSeparator()
        act("Export CSV…", self.export_csv)
        act("Settings", self.open_settings, "Ctrl+,")
        act("Help", self.show_help, "F1")

    def _build_filters(self):
        self.filter_panel = QWidget()
        lay = QVBoxLayout(self.filter_panel)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search name, notes, tags, FC…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refresh_table)
        lay.addWidget(self.search)

        g = QGroupBox("Filters")
        form = QFormLayout(g)
        self.f_status = QComboBox()
        self.f_status.addItems(["Any", "Online now", "Online or recent", "Seen in last 24 h", "Seen in last 7 days",
                                "Offline", "Unknown"])
        self.f_dc = QComboBox()
        self.f_dc.addItem("Any")
        self.f_dc.addItems(list(DATA_CENTERS))
        self.f_world = QComboBox()
        self.f_tag = QComboBox()
        self.f_fc = QComboBox()
        self.f_met_as = QComboBox()
        self.f_met_via = QComboBox()
        self.f_added = QComboBox()
        self.f_added.addItems(["Any", "Added by me", "Auto-added from chat logs"])
        self.f_fav = QCheckBox("Favorites only")
        self.f_notes = QCheckBox("Has notes")
        self.f_msgs = QCheckBox("Has conversations")
        self.f_nolode = QCheckBox("Missing Lodestone data")
        form.addRow("Status", self.f_status)
        form.addRow("Data center", self.f_dc)
        form.addRow("World", self.f_world)
        form.addRow("Tag", self.f_tag)
        form.addRow("Free Co.", self.f_fc)
        form.addRow("Met as", self.f_met_as)
        form.addRow("Met via", self.f_met_via)
        form.addRow("Added", self.f_added)
        for cb in (self.f_fav, self.f_notes, self.f_msgs, self.f_nolode):
            form.addRow(cb)
            cb.toggled.connect(self.refresh_table)
        for c in (self.f_status, self.f_world, self.f_tag, self.f_fc, self.f_met_as, self.f_met_via, self.f_added):
            c.currentIndexChanged.connect(self.refresh_table)
        self.f_dc.currentIndexChanged.connect(self._dc_changed)
        lay.addWidget(g)

        g2 = QGroupBox("Sort")
        f2 = QFormLayout(g2)
        self.sort = QComboBox()
        self.sort.addItems([s[0] for s in SORTS])
        self.sort.setCurrentText(self.db.get_setting("sort", "Status (online first)"))
        self.sort.currentIndexChanged.connect(self.refresh_table)
        self.sort_rev = QCheckBox("Reverse")
        self.sort_rev.toggled.connect(self.refresh_table)
        self.fav_top = QCheckBox("Favorites on top")
        self.fav_top.setChecked(True)
        self.fav_top.toggled.connect(self.refresh_table)
        f2.addRow("Sort by", self.sort)
        f2.addRow(self.sort_rev)
        f2.addRow(self.fav_top)
        lay.addWidget(g2)
        reset = QPushButton("Clear filters")
        reset.clicked.connect(self.clear_filters)
        lay.addWidget(reset)
        lay.addStretch(1)
        self.count_lbl = QLabel()
        lay.addWidget(self.count_lbl)

    def _build_table(self):
        t = QTableWidget(0, len(COLUMNS))
        t.setHorizontalHeaderLabels(COLUMNS)
        t.verticalHeader().hide()
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSelectionMode(QAbstractItemView.ExtendedSelection)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setIconSize(QSize(36, 36))
        t.verticalHeader().setDefaultSectionSize(40)
        t.setAlternatingRowColors(True)
        h = t.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.Interactive)
        h.setStretchLastSection(True)
        h.sectionClicked.connect(self._header_clicked)
        for i, w in enumerate([28, 44, 150, 90, 200, 130, 100, 95, 150, 85, 110]):
            t.setColumnWidth(i, w)
        t.itemSelectionChanged.connect(self._selection_changed)
        t.setContextMenuPolicy(Qt.CustomContextMenu)
        t.customContextMenuRequested.connect(self._table_menu)
        t.cellDoubleClicked.connect(lambda r, c: self._toggle_fav_row(r) if c == 0 else None)
        self.table = t
        delete = QShortcut(QKeySequence(Qt.Key_Delete), t)
        delete.setContext(Qt.WidgetWithChildrenShortcut)  # only while the friend list has focus
        delete.activated.connect(self.remove_selected)

    # ------------------------------------------------------------- data
    @property
    def timeout(self) -> int:
        return setting(self.db, "online_timeout_minutes")

    def reload(self, keep_selection: bool = True):
        sel = self.selected_ids() if keep_selection else []
        self.friends = self.db.list_friends()
        self.msg_counts = {f.id: self.db.message_count(f.id) for f in self.friends}
        self._fill_combo(self.f_tag, self.db.all_tags())
        self._fill_combo(self.f_fc, sorted({f.fc_name for f in self.friends if f.fc_name}, key=str.lower))
        self._fill_combo(self.f_met_as, self.db.all_met_as())
        self._fill_combo(self.f_met_via, self.db.all_met_via())
        self._dc_changed(refresh=False)
        self.refresh_table(select=sel)
        self.update_inbox()

    def _fill_combo(self, combo: QComboBox, values: list[str]):
        cur = combo.currentText()
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("Any")
        combo.addItems(values)
        combo.setCurrentText(cur if cur in values else "Any")
        combo.blockSignals(False)

    def _dc_changed(self, *_, refresh=True):
        dc = self.f_dc.currentText()
        worlds = sorted({f.world for f in self.friends if f.world} | (set(DATA_CENTERS.get(dc, [])) if dc != "Any" else set()))
        if dc != "Any":
            worlds = [w for w in worlds if WORLD_TO_DC.get(w) == dc]
        self._fill_combo(self.f_world, worlds)
        if refresh:
            self.refresh_table()

    def clear_filters(self):
        for w in (self.f_status, self.f_dc, self.f_world, self.f_tag, self.f_fc, self.f_met_as, self.f_met_via,
                  self.f_added):
            w.setCurrentIndex(0)
        for cb in (self.f_fav, self.f_notes, self.f_msgs, self.f_nolode):
            cb.setChecked(False)
        self.search.clear()

    def visible_friends(self) -> list[Friend]:
        q = self.search.text().lower().strip()
        st = self.f_status.currentText()
        dc, world, tag, fc = (self.f_dc.currentText(), self.f_world.currentText(), self.f_tag.currentText(),
                              self.f_fc.currentText())
        now = time.time()
        out = []
        for f in self.friends:
            es = effective_status(f, self.timeout)
            if q and not any(q in s.lower() for s in (f.name, f.notes, f.tags, f.fc_name, f.world, f.location,
                                                       f.met_as)):
                continue
            if st == "Online now" and es != "online":
                continue
            if st == "Online or recent" and es not in ("online", "recent"):
                continue
            if st == "Seen in last 24 h" and now - f.last_seen_at > 86400:
                continue
            if st == "Seen in last 7 days" and now - f.last_seen_at > 7 * 86400:
                continue
            if st == "Offline" and es != "offline":
                continue
            if st == "Unknown" and es != "unknown":
                continue
            if dc != "Any" and data_center_for(f.world) != dc:
                continue
            if world != "Any" and f.world.lower() != world.lower():
                continue
            if tag != "Any" and tag.lower() not in [t.lower() for t in f.tag_list]:
                continue
            if fc != "Any" and f.fc_name != fc:
                continue
            if self.f_met_as.currentText() != "Any" and f.met_as != self.f_met_as.currentText():
                continue
            if self.f_met_via.currentText() != "Any" and f.met_via != self.f_met_via.currentText():
                continue
            added = self.f_added.currentText()
            if added == "Added by me" and f.auto_added:
                continue
            if added == "Auto-added from chat logs" and not f.auto_added:
                continue
            if self.f_fav.isChecked() and not f.favorite:
                continue
            if self.f_notes.isChecked() and not f.notes.strip():
                continue
            if self.f_msgs.isChecked() and not self.msg_counts.get(f.id):
                continue
            if self.f_nolode.isChecked() and f.lodestone_id and not f.lodestone_error:
                continue
            out.append(f)
        key = dict(SORTS)[self.sort.currentText()]
        out.sort(key=lambda f: key(f, self), reverse=self.sort_rev.isChecked())
        if self.fav_top.isChecked():
            out.sort(key=lambda f: not f.favorite)  # stable: keeps the chosen order inside each group
        self.db.set_setting("sort", self.sort.currentText())
        return out

    def _thumb(self, path: str) -> QIcon:
        if not path:
            return QIcon()
        pm = self._thumbs.get(path)
        if pm is None:
            pm = QPixmap(path)
            if not pm.isNull():
                pm = pm.scaled(36, 36, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self._thumbs[path] = pm
        return QIcon(pm)

    def refresh_table(self, *_, select: list[int] | None = None):
        if select is None:
            select = self.selected_ids()
        rows = self.visible_friends()
        t = self.table
        t.blockSignals(True)
        t.setRowCount(len(rows))
        for r, f in enumerate(rows):
            es = effective_status(f, self.timeout)
            job = f"{f.active_job} {f.active_level}".strip() if f.active_level else ""
            status = {"online": "● Online", "recent": f"◐ {ago(f.status_at)}", "offline": "○ Offline",
                      "unknown": "—"}[es]
            met = " · ".join(x for x in (f.met_as, f.met_via) if x)
            vals = ["★" if f.favorite else "☆", "", f.name, f.world, met, f.fc_name, job, status,
                    f.location if es in ("online", "recent") else "", ago(f.last_seen_at) if f.last_seen_at else "",
                    f.tags]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setData(Qt.UserRole, f.id)
                if c == 0:
                    it.setForeground(QColor("#f0c040") if f.favorite else QColor("#777"))
                    it.setTextAlignment(Qt.AlignCenter)
                    it.setToolTip("Double-click to toggle favorite")
                if c == 1:
                    it.setIcon(self._thumb(f.image_path))
                if c == 2:
                    if f.lodestone_error:
                        it.setToolTip(f"Lodestone: {f.lodestone_error}")
                    elif f.title:
                        it.setToolTip(f.title)
                if c == 4 and f.met_at:
                    it.setToolTip(f"First met {time.strftime('%Y-%m-%d %H:%M', time.localtime(f.met_at))}"
                                  + (" (added automatically from chat logs)" if f.auto_added else ""))
                if c == 2 and f.auto_added:
                    it.setForeground(QColor("#9fb8d8"))
                if c == STATUS_COL:
                    it.setForeground(QColor(STATUS_COLOR[es]))
                t.setItem(r, c, it)
        if select:
            # Restore the selection silently: a momentary "nothing selected" would
            # make the detail panel reload (losing your scroll position).
            t.clearSelection()
            for r, f in enumerate(rows):
                if f.id in select:
                    t.setRangeSelected(QTableWidgetSelectionRange(r, 0, r, len(COLUMNS) - 1), True)
        t.blockSignals(False)
        self.count_lbl.setText(f"Showing {len(rows)} of {len(self.friends)} friends")
        self._selection_changed()

    def selected_ids(self) -> list[int]:
        ids = []
        for idx in self.table.selectionModel().selectedRows() if self.table.selectionModel() else []:
            it = self.table.item(idx.row(), 0)
            if it:
                ids.append(it.data(Qt.UserRole))
        return ids

    def _selection_changed(self):
        ids = self.selected_ids()
        f = self.db.get_friend(ids[0]) if len(ids) == 1 else None
        if (self.detail.friend.id if self.detail.friend else None) != (f.id if f else None):
            self.detail.show_friend(f, self.timeout)
        elif f:
            # same friend: refresh status text etc. without clobbering edits in progress
            self.detail.status.setText(status_text(f, self.timeout, True))

    def _friend_changed(self, fid: int):
        self._thumbs.clear()
        self.friends = self.db.list_friends()
        self._fill_combo(self.f_tag, self.db.all_tags())
        self._fill_combo(self.f_met_as, self.db.all_met_as())
        self._fill_combo(self.f_met_via, self.db.all_met_via())
        self.refresh_table()
        f = self.db.get_friend(fid)
        if f and self.detail.friend and self.detail.friend.id == fid:
            # update picture/status without reloading the notes editor
            self.detail.friend = f
            self.detail.fav.blockSignals(True)
            self.detail.fav.setChecked(bool(f.favorite))
            self.detail.fav.blockSignals(False)
            pm = QPixmap(f.image_path) if f.image_path else QPixmap()
            if not pm.isNull():
                self.detail.pic.setPixmap(pm.scaled(128, 128, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _header_clicked(self, col: int):
        name = COLUMN_SORT.get(col)
        if not name:
            return
        if self.sort.currentText() == name:
            self.sort_rev.setChecked(not self.sort_rev.isChecked())
        else:
            self.sort_rev.setChecked(False)
            self.sort.setCurrentText(name)

    def _toggle_fav_row(self, row: int):
        fid = self.table.item(row, 0).data(Qt.UserRole)
        f = self.db.get_friend(fid)
        if f:
            self.db.update_friend(fid, favorite=0 if f.favorite else 1)
            self._friend_changed(fid)

    def _table_menu(self, pos):
        ids = self.selected_ids()
        if not ids:
            return
        menu = QMenu(self)
        one = len(ids) == 1
        a_open = menu.addAction("Open Lodestone page") if one else None
        a_ref = menu.addAction("Refresh from Lodestone")
        a_shot = menu.addAction("Import screenshot for this friend…") if one else None
        a_link = menu.addAction("Link to a different Lodestone character…") if one else None
        a_edit = menu.addAction("Edit name / world…") if one else None
        a_tag = menu.addAction("Add tag to selected…")
        a_keep = None
        if any(self.db.get_friend(i).auto_added for i in ids):
            a_keep = menu.addAction("Mark as added by me (keep)")
        menu.addSeparator()
        a_del = menu.addAction(f"Remove {len(ids)} friend(s)\tDel")
        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        f = self.db.get_friend(ids[0])
        if chosen == a_open and f.lodestone_url:
            QDesktopServices.openUrl(QUrl(f.lodestone_url))
        elif chosen == a_ref:
            self.queue_refresh(ids, front=True)
        elif chosen == a_shot:
            self.import_screenshot_for(f.id)
        elif chosen == a_link:
            dlg = AddFriendDialog(self, f.name, f.world)
            dlg.setWindowTitle("Find Lodestone character")
            if dlg.exec() and dlg.selected_id:
                self.db.update_friend(f.id, lodestone_id=dlg.selected_id)
                self.queue_refresh([f.id], front=True)
        elif chosen == a_edit:
            name, ok = QInputDialog.getText(self, "Edit", "Character name:", text=f.name)
            if not ok or not name.strip():
                return
            world, ok = QInputDialog.getText(self, "Edit", "World:", text=f.world)
            if ok:
                self.db.update_friend(f.id, name=" ".join(name.split()), world=world.strip())
                self.reload()
        elif chosen == a_tag:
            tag, ok = QInputDialog.getText(self, "Add tag", "Tag:")
            if ok and tag.strip():
                for fid in ids:
                    fr = self.db.get_friend(fid)
                    tags = fr.tag_list
                    if tag.strip().lower() not in [t.lower() for t in tags]:
                        tags.append(tag.strip())
                    self.db.update_friend(fid, tags=", ".join(tags))
                self.reload()
                if self.detail.friend:
                    self.detail.show_friend(self.db.get_friend(self.detail.friend.id), self.timeout)
        elif a_keep is not None and chosen == a_keep:
            for fid in ids:
                self.db.update_friend(fid, auto_added=0)
            self.reload()
        elif chosen == a_del:
            self.remove_selected()

    def remove_selected(self):
        """Remove the selected friend(s) (Delete key or context menu), after confirming."""
        ids = self.selected_ids()
        if not ids:
            return
        names = ", ".join(self.db.get_friend(i).name for i in ids[:5]) + ("…" if len(ids) > 5 else "")
        answer = QMessageBox.question(
            self, "Remove", f"Remove {names}?\nTheir notes are deleted; logged conversations are kept but "
            "unlinked.\nThey won't be auto-added from chat logs again (undo in Settings).",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        if answer != QMessageBox.Yes:
            return
        # keep the cursor near where it was
        rows = sorted({i.row() for i in self.table.selectionModel().selectedRows()})
        for fid in ids:
            fr = self.db.get_friend(fid)
            if fr:
                self.db.ignore(fr.name, fr.world)
                self.db.delete_friend(fid)
        self.detail.show_friend(None)
        self.reload(keep_selection=False)
        if self.table.rowCount():
            r = min(rows[0] if rows else 0, self.table.rowCount() - 1)
            self.table.selectRow(r)
        self.table.setFocus()

    # ------------------------------------------------------------ friends
    def add_friend(self):
        dlg = AddFriendDialog(self)
        if not dlg.exec():
            return
        name, world = dlg.values()
        if self.db.find_friend(name, world):
            QMessageBox.information(self, "Already added", f"{name} ({world}) is already on your list.")
            return
        f = self.db.add_friend(name, world, lodestone_id=dlg.selected_id)
        self.reload(keep_selection=False)
        self.refresh_table(select=[f.id])
        if dlg.selected_id:
            self.queue_refresh([f.id], front=True)

    def queue_refresh(self, ids: list[int], front: bool = False):
        ids = [i for i in ids if i not in self._refresh_queue]
        self._refresh_queue = ids + self._refresh_queue if front else self._refresh_queue + ids
        self._next_refresh()

    def _next_refresh(self):
        if self._refreshing or not self._refresh_queue:
            self._update_status()
            return
        fid = self._refresh_queue.pop(0)
        f = self.db.get_friend(fid)
        if not f:
            return self._next_refresh()
        self._refreshing = True
        self._update_status(f"Loading Lodestone data for {f.name}…")

        def done(fields):
            self._refreshing = False
            # keep the user's spelling of name/world only if Lodestone didn't return one
            dup = self.db.find_friend(fields["name"], fields["world"])
            if dup and dup.id != fid:
                fields.pop("name"), fields.pop("world")
            self.db.update_friend(fid, **fields)
            self.db.relink_messages()
            self._friend_changed(fid)
            if self.detail.friend and self.detail.friend.id == fid:
                self.detail.show_friend(self.db.get_friend(fid), self.timeout)
            self._next_refresh()

        def fail(msg):
            self._refreshing = False
            self.db.update_friend(fid, lodestone_error=msg, lodestone_updated_at=time.time())
            self._friend_changed(fid)
            self._next_refresh()

        run_job(lodestone_fields, f.name, f.world, f.lodestone_id, on_done=done, on_fail=fail)

    def auto_refresh_lodestone(self):
        days = setting(self.db, "lodestone_refresh_days")
        if not days:
            return
        cutoff = time.time() - days * 86400
        self.queue_refresh([f.id for f in self.friends if f.lodestone_updated_at < cutoff])

    # --------------------------------------------------------- screenshots
    def apply_settings(self):
        ss = setting(self.db, "screenshot_logging")
        self.ss_action.setChecked(ss)
        if ss:
            self.ss_timer.start(3000)
        else:
            self.ss_timer.stop()
        cl = setting(self.db, "chatlog_enabled")
        self.cl_action.setChecked(cl)
        if cl:
            self.cl_timer.start(setting(self.db, "chatlog_interval") * 1000)
            QTimer.singleShot(2000, self.poll_chatlogs)
        else:
            self.cl_timer.stop()
        self._update_status()

    def screenshot_dir(self) -> str:
        return setting(self.db, "screenshot_dir") or default_screenshot_dir()

    def toggle_screenshot_logging(self, on: bool):
        if on:
            d = self.screenshot_dir()
            if not os.path.isdir(d):
                d = QFileDialog.getExistingDirectory(self, "Where does FFXIV save screenshots?", str(Path.home()))
                if not d:
                    self.ss_action.setChecked(False)
                    return
                self.db.set_setting("screenshot_dir", d)
            # Existing screenshots are the baseline; only new ones go to the inbox.
            for p in list_images(d):
                if not self.db.known_screenshot(str(p)):
                    self.db.add_screenshot(str(p))
                    self.db.mark_screenshot(str(p), 2)
        self.db.set_setting("screenshot_logging", on)
        self.apply_settings()

    def poll_screenshots(self):
        d = self.screenshot_dir()
        new = []
        for p in list_images(d):
            sp = str(p)
            if self.db.known_screenshot(sp):
                continue
            # wait until the game has finished writing the file
            if time.time() - p.stat().st_mtime < 1.5:
                continue
            self.db.add_screenshot(sp)
            new.append(sp)
        if not new:
            return
        self.update_inbox()
        if setting(self.db, "screenshot_open_immediately"):
            self.open_inbox()
        elif self.tray.isVisible():
            self.tray.showMessage("Screenshot captured", f"{len(new)} new screenshot(s) in the inbox. Click to import.",
                                  QSystemTrayIcon.Information, 4000)

    def update_inbox(self):
        n = len(self.db.pending_screenshots())
        self.inbox_action.setText(f"Inbox ({n})")
        self._update_status()

    def open_inbox(self):
        pending = self.db.pending_screenshots()
        if not pending:
            QMessageBox.information(self, "Inbox", "No screenshots waiting.\n\nTurn on 'Screenshot logging', then "
                                    "press your in-game screenshot key (default: Scroll Lock / PrtSc).")
            return
        self._open_screenshots(pending, 0)

    def import_screenshot_file(self, _=None, friend_id: int | None = None):
        start = self.screenshot_dir() if os.path.isdir(self.screenshot_dir()) else str(Path.home())
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose screenshot(s)", start, "Images (*.png *.jpg *.jpeg *.bmp)")
        if paths:
            self._open_screenshots(paths, 0, friend_id)

    def import_screenshot_for(self, friend_id: int):
        pending = self.db.pending_screenshots()
        if pending:
            self._open_screenshots(pending, len(pending) - 1, friend_id)
        else:
            self.import_screenshot_file(friend_id=friend_id)

    def _open_screenshots(self, paths, index, friend_id=None):
        dlg = ScreenshotDialog(self.db, paths, index, self, preselect_friend=friend_id)
        dlg.dataChanged.connect(self._after_import)
        dlg.exec()
        self._after_import()

    def _after_import(self):
        self._thumbs.clear()
        self.reload()
        if self.detail.friend:
            f = self.db.get_friend(self.detail.friend.id)
            self.detail.show_friend(f, self.timeout)

    # ------------------------------------------------------------ chat log
    def toggle_chatlog(self, on: bool):
        if on and not setting(self.db, "chatlog_enabled"):
            QMessageBox.information(
                self, "Chat log import",
                "The app will read the chat log files that FFXIV itself saves under\n"
                "Documents\\My Games\\FINAL FANTASY XIV - A Realm Reborn\\FFXIV_CHR…\\log\n\n"
                "It only reads files on your disk; it never touches the game. The game writes these "
                "files in batches, so new messages can take a while to appear (at the latest when "
                "you log out).\n\n"
                "Players who talk with you in Tell, Party, Alliance, Free Company and Linkshells are added "
                "to your list automatically, with which of your characters you met them as. You can "
                "change the channels or turn this off in Settings.")
        self.db.set_setting("chatlog_enabled", on)
        self.apply_settings()

    def poll_chatlogs(self):
        if self._chatlog_busy:
            return
        self._chatlog_busy = True
        self._update_status("Scanning chat logs…")
        game_dir = setting(self.db, "game_dir") or None
        friends_only = not setting(self.db, "chatlog_keep_all")
        auto = AutoAdd(enabled=setting(self.db, "auto_add_enabled"), groups=setting(self.db, "auto_add_groups"))

        self._scan_started = time.time()
        self._last_partial_reload = time.time()

        def done(res):
            self._chatlog_busy = False
            self._last_scan = res
            new = res.new_friend_ids
            problems = len(res.unreadable) + len(res.errors)
            if res.total_files == 0:
                self.statusBar().showMessage("No FFXIV chat log files found - check the folder in Settings.", 8000)
            elif res.messages or res.status_updates or new or problems:
                msg = (f"Chat logs: read {res.files:,} file(s): {res.messages:,} new message(s), "
                       f"{res.status_updates} status update(s)")
                if new:
                    msg += f", {len(new)} player(s) added"
                if problems:
                    msg += f". {problems} file(s) couldn't be read - see Log report"
                self.statusBar().showMessage(msg + ".", 20000)
                self._after_import()
                if new and self.tray.isVisible():
                    self.tray.showMessage("New players added", f"{len(new)} player(s) you met were added from "
                                          "your chat logs.", QSystemTrayIcon.Information, 4000)
                if new and setting(self.db, "auto_add_lodestone"):
                    self.queue_refresh(new)
            self._update_status()

        def fail(msg):
            self._chatlog_busy = False
            self.statusBar().showMessage(f"Chat log scan failed: {msg}", 8000)
            self._update_status()

        run_job(scan_chat_logs, self.db, game_dir, friends_only, auto, self._scan_signals.progress.emit,
                on_done=done, on_fail=fail)

    def _scan_progress(self, done: int, total: int):
        if total > 3:
            self._update_status(f"Reading chat logs: {done:,} / {total:,} files")
        # On a big first import, show results as they come in (every 5 s).
        if done < total and time.time() - self._last_partial_reload > 5:
            self._last_partial_reload = time.time()
            self._after_import()

    def open_log_report(self):
        LogReportDialog(self.db, getattr(self, "_last_scan", None), self).exec()

    # ------------------------------------------------------------ misc
    def _update_status(self, busy: str = ""):
        parts = []
        if busy:
            parts.append(busy)
        elif self._refresh_queue:
            parts.append(f"Lodestone queue: {len(self._refresh_queue)}")
        parts.append("Screenshots: " + ("watching" if self.ss_action.isChecked() else "off"))
        parts.append("Chat logs: " + ("on" if self.cl_action.isChecked() else "off"))
        self.status_lbl.setText("   |   ".join(parts))

    def open_settings(self):
        dlg = SettingsDialog(self.db, self)
        if dlg.exec():
            was_on = self.ss_timer.isActive()
            if setting(self.db, "screenshot_logging") and not was_on:
                self.toggle_screenshot_logging(True)
            self.apply_settings()
            self.reload()
            if dlg.rescan_requested and setting(self.db, "chatlog_enabled"):
                self.poll_chatlogs()

    def export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export friends", "ffxiv_friends.csv", "CSV (*.csv)")
        if not path:
            return
        cols = ["name", "world", "fc_name", "active_job", "active_level", "status", "location", "tags", "notes",
                "lodestone_url"]
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(cols)
            for f in self.visible_friends():
                w.writerow([getattr(f, c) for c in cols])
        self.statusBar().showMessage(f"Exported to {path}", 5000)

    def show_help(self):
        QMessageBox.information(self, "How it works", HELP_TEXT)

    def bring_to_front(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _tray_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.bring_to_front()

    def quit_app(self):
        self._quitting = True
        self.close()

    def closeEvent(self, e):
        if (not self._quitting and setting(self.db, "close_to_tray") and self.tray.isVisible()
                and setting(self.db, "chatlog_enabled")):
            # Keep reading chat logs in the background: the game overwrites them next session.
            e.ignore()
            self.hide()
            if not self._told_about_tray:
                self._told_about_tray = True
                self.tray.showMessage("Still saving your chat logs",
                                      "FFXIV Friend List keeps running in the tray. Right-click the icon > Quit "
                                      "to exit.", QSystemTrayIcon.Information, 5000)
            return
        self.detail.show_friend(None)  # flush pending note edits
        self.tray.hide()
        super().closeEvent(e)
        QApplication.instance().quit()



HELP_TEXT = """\
<b>Adding friends</b><br>
Click <i>Add friend</i>, type the name and world, then <i>Search Lodestone</i>. Profile, jobs, Free Company and
picture are downloaded from the public Lodestone website and refreshed automatically.<br><br>

<b>Screenshot logging</b><br>
Turn on <i>Screenshot logging</i>. Every screenshot you take in game (Scroll Lock / Print Screen by default)
goes to the Inbox. In the import window draw a box around the chat window and click <i>Read chat text</i>;
correct the text if needed and save it to a friend. Draw a gold box to crop a portrait. The chat box position is
remembered, so later screenshots only need one click.<br><br>

<b>Chat log import</b><br>
FFXIV saves your chat history itself in <i>Documents\\My Games\\FINAL FANTASY XIV - A Realm Reborn\\FFXIV_CHR…\\log</i>.
Turn on <i>Chat log import</i> and conversations from your friends are added automatically
(with a delay, because the game writes these files in batches). A friend's Conversations tab shows everyone
in the same channel around their lines (friend in gold, you in blue, others in grey); untick <i>Everyone</i>
for just the two of you. Tells are only ever shown with the person you were telling.<br><br>

<b>Removing friends</b><br>
Select one or more friends and press <i>Delete</i> (or right-click &gt; Remove).<br><br>

<b>Auto-added players and "Met as"</b><br>
Players who talk with you in the channels chosen in Settings (Tell, Party, FC, Linkshells… by default) are
added automatically. The <i>Met</i> column shows which of your characters you were playing and the channel
where you first met. Use the <i>Met as</i>, <i>Met via</i> and <i>Added</i> filters to review them. Removed players
are not added again.<br><br>

<b>Online status</b><br>
Square Enix doesn't publish online status. The app infers it from: friends talking in chat logs/screenshots,
"has logged in/out" messages, and screenshots of your in-game Friend List (green box + <i>Read friend list</i>),
which also gives their location. You can also set it by hand on the Notes tab.<br><br>

Everything is stored locally in %APPDATA%\\FFXIVFriendListEnhanced.
"""
