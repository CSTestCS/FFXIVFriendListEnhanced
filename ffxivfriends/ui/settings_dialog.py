from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGridLayout,
    QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea, QSpinBox,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import autostart, chatlog, ocr
from ..db import Database

DEFAULTS = {
    "screenshot_logging": False,
    "screenshot_dir": "",
    "screenshot_open_immediately": False,
    "chatlog_enabled": False,
    "chatlog_keep_all": True,
    "close_to_tray": True,
    "auto_add_enabled": True,
    "auto_add_groups": list(chatlog.DEFAULT_MEET_GROUPS),
    "auto_add_lodestone": True,
    "chatlog_interval": 60,
    "game_dir": "",
    "ocr_engine": "auto",
    "tesseract_path": "",
    "lodestone_refresh_days": 7,
    "online_timeout_minutes": 30,
}


def setting(db: Database, key: str):
    return db.get_setting(key, DEFAULTS.get(key))


def default_screenshot_dir() -> str:
    return str(chatlog.default_game_dir() / "screenshots")


def _path_row(edit: QLineEdit, directory=True) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    btn = QPushButton("Browse…")

    def pick():
        if directory:
            p = QFileDialog.getExistingDirectory(w, "Choose folder", edit.text() or edit.placeholderText())
        else:
            p, _ = QFileDialog.getOpenFileName(w, "Choose file", edit.text())
        if p:
            edit.setText(p)

    btn.clicked.connect(pick)
    lay.addWidget(edit, 1)
    lay.addWidget(btn)
    return w


class SettingsDialog(QDialog):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Settings")


        # Screenshots
        g1 = QGroupBox("Screenshot logging")
        f1 = QFormLayout(g1)
        self.ss_on = QCheckBox("Watch the screenshot folder for new screenshots")
        self.ss_dir = QLineEdit(setting(db, "screenshot_dir"))
        self.ss_dir.setPlaceholderText(default_screenshot_dir())
        self.ss_open = QCheckBox("Open the import window as soon as a screenshot is taken")
        self.ss_on.setChecked(setting(db, "screenshot_logging"))
        self.ss_open.setChecked(setting(db, "screenshot_open_immediately"))
        f1.addRow(self.ss_on)
        f1.addRow("Screenshot folder", _path_row(self.ss_dir))
        f1.addRow(self.ss_open)
        f1.addRow(QLabel("New screenshots otherwise wait in the Inbox until you're ready."))

        # Chat logs
        g2 = QGroupBox("Automatic chat log import (reads the log files FFXIV saves to disk)")
        f2 = QFormLayout(g2)
        self.cl_on = QCheckBox("Import conversations from FFXIV's own chat log files")
        self.cl_on.setChecked(setting(db, "chatlog_enabled"))
        self.cl_friends = QCheckBox("Also keep conversations with people who aren't on your list yet\n"
                                    "(so their history is there if you add them later)")
        self.cl_friends.setChecked(setting(db, "chatlog_keep_all"))
        self.cl_int = QSpinBox()
        self.cl_int.setRange(10, 3600)
        self.cl_int.setSuffix(" s")
        self.cl_int.setValue(setting(db, "chatlog_interval"))
        self.game_dir = QLineEdit(setting(db, "game_dir"))
        self.game_dir.setPlaceholderText(str(chatlog.default_game_dir()))
        f2.addRow(self.cl_on)
        f2.addRow(self.cl_friends)
        f2.addRow("Check every", self.cl_int)
        f2.addRow("FFXIV user folder", _path_row(self.game_dir))
        lbl = QLabel("The game writes these files in batches (not instantly), so messages can show up "
                     "a while after they were sent, at the latest after you log out.")
        lbl.setWordWrap(True)
        f2.addRow(lbl)
        warn = QLabel("<b>Important:</b> FFXIV reuses its log files: each time you log in it starts writing "
                      "over the previous session's files. The app saves everything it reads, so keep it "
                      "running (in the tray) while you play, or at least open it between play sessions.")
        warn.setWordWrap(True)
        f2.addRow(warn)
        self.autostart = QCheckBox("Start with Windows (in the tray), so no session is missed")
        self.autostart.setChecked(autostart.is_enabled())
        if not autostart.supported():
            self.autostart.setEnabled(False)
            self.autostart.setToolTip("Only available in the Windows .exe")
        self.close_tray = QCheckBox("Closing the window keeps the app running in the tray")
        self.close_tray.setChecked(setting(db, "close_to_tray"))
        f2.addRow(self.autostart)
        f2.addRow(self.close_tray)

        rescan = QPushButton("Re-read all chat logs")
        rescan.setToolTip("Read every log file again (e.g. after changing the auto-add channels)")
        rescan.clicked.connect(self._rescan)
        f2.addRow(rescan)
        self.rescan_requested = False

        # Auto-add
        g5 = QGroupBox("Auto-add players you meet (from chat logs)")
        f5 = QVBoxLayout(g5)
        self.aa_on = QCheckBox("Automatically add players who talk with you to the list")
        self.aa_on.setChecked(setting(db, "auto_add_enabled"))
        f5.addWidget(self.aa_on)
        f5.addWidget(QLabel("Count it as meeting someone when they talk in:"))
        grid = QGridLayout()
        chosen = set(setting(db, "auto_add_groups"))
        self.aa_groups: dict[str, QCheckBox] = {}
        for i, g in enumerate(chatlog.CHANNEL_GROUPS):
            cb = QCheckBox(g)
            cb.setChecked(g in chosen)
            if g in ("Say", "Shout / Yell", "Novice Network"):
                cb.setToolTip("Busy public channel: this can add a lot of strangers")
            self.aa_groups[g] = cb
            grid.addWidget(cb, i // 3, i % 3)
        f5.addLayout(grid)
        self.aa_lode = QCheckBox("Look up auto-added players on the Lodestone (slowly, in the background)")
        self.aa_lode.setChecked(setting(db, "auto_add_lodestone"))
        f5.addWidget(self.aa_lode)
        row = QHBoxLayout()
        self.ign_lbl = QLabel()
        clear_ign = QPushButton("Allow removed players again")
        clear_ign.clicked.connect(self._clear_ignored)
        row.addWidget(self.ign_lbl, 1)
        row.addWidget(clear_ign)
        f5.addLayout(row)
        self._update_ignored()

        # Your characters
        g6 = QGroupBox("Your characters (used for \"Met as\")")
        f6 = QVBoxLayout(g6)
        lbl6 = QLabel("FFXIV keeps one log folder per character. The name is detected automatically; "
                      "correct it here if it's wrong.")
        lbl6.setWordWrap(True)
        f6.addWidget(lbl6)
        self.chars = QTableWidget(0, 2)
        self.chars.setHorizontalHeaderLabels(["Log folder", "Character name"])
        self.chars.verticalHeader().hide()
        self.chars.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.chars.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.chars.setEditTriggers(QAbstractItemView.AllEditTriggers)
        self.chars.setMaximumHeight(130)
        my_chars = setting(db, "my_characters") or {}
        folders = sorted(set(my_chars) | {chatlog.character_folder(p)
                                          for p in chatlog.find_log_files(setting(db, "game_dir") or None)})
        self.chars.setRowCount(len(folders))
        for r, folder in enumerate(folders):
            it = QTableWidgetItem(folder)
            it.setFlags(it.flags() & ~Qt.ItemIsEditable)
            self.chars.setItem(r, 0, it)
            self.chars.setItem(r, 1, QTableWidgetItem((my_chars.get(folder) or {}).get("name", "")))
        if not folders:
            f6.addWidget(QLabel("No character log folders found yet."))
        else:
            f6.addWidget(self.chars)

        # OCR
        g3 = QGroupBox("Text recognition (OCR)")
        f3 = QFormLayout(g3)
        self.engine = QComboBox()
        self.engine.addItems(["auto", "windows", "tesseract"])
        self.engine.setCurrentText(setting(db, "ocr_engine"))
        self.tess = QLineEdit(setting(db, "tesseract_path"))
        self.tess.setPlaceholderText("optional, e.g. C:\\Program Files\\Tesseract-OCR\\tesseract.exe")
        avail = ocr.available_engines(setting(db, "tesseract_path")) or ["none found"]
        f3.addRow("Engine", self.engine)
        f3.addRow("Tesseract path", _path_row(self.tess, directory=False))
        f3.addRow("Available now", QLabel(", ".join(avail)))

        # Misc
        g4 = QGroupBox("Lodestone & status")
        f4 = QFormLayout(g4)
        self.refresh = QSpinBox()
        self.refresh.setRange(0, 365)
        self.refresh.setSuffix(" days (0 = never)")
        self.refresh.setValue(setting(db, "lodestone_refresh_days"))
        self.timeout = QSpinBox()
        self.timeout.setRange(5, 24 * 60)
        self.timeout.setSuffix(" minutes")
        self.timeout.setValue(setting(db, "online_timeout_minutes"))
        f4.addRow("Auto-refresh Lodestone data every", self.refresh)
        f4.addRow("Treat 'online' as stale after", self.timeout)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        inner = QWidget()
        il = QVBoxLayout(inner)
        for g in (g1, g2, g5, g6, g3, g4):
            il.addWidget(g)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(inner)
        lay = QVBoxLayout(self)
        lay.addWidget(sc)
        lay.addWidget(bb)
        self.resize(700, 860)

    def save(self):
        s = self.db.set_setting
        s("screenshot_logging", self.ss_on.isChecked())
        s("screenshot_dir", self.ss_dir.text().strip())
        s("screenshot_open_immediately", self.ss_open.isChecked())
        s("chatlog_enabled", self.cl_on.isChecked())
        s("chatlog_keep_all", self.cl_friends.isChecked())
        s("close_to_tray", self.close_tray.isChecked())
        if self.autostart.isEnabled() and self.autostart.isChecked() != autostart.is_enabled():
            try:
                autostart.set_enabled(self.autostart.isChecked())
            except OSError as e:
                QMessageBox.warning(self, "Start with Windows", f"Couldn't change the startup setting: {e}")
        s("chatlog_interval", self.cl_int.value())
        s("game_dir", self.game_dir.text().strip())
        s("ocr_engine", self.engine.currentText())
        s("tesseract_path", self.tess.text().strip())
        s("lodestone_refresh_days", self.refresh.value())
        s("online_timeout_minutes", self.timeout.value())
        new_groups = [g for g, cb in self.aa_groups.items() if cb.isChecked()]
        if (self.aa_on.isChecked() and (not setting(self.db, "auto_add_enabled")
                                        or set(new_groups) != set(setting(self.db, "auto_add_groups")))):
            self.rescan_requested = True  # pick up people from logs that were already read
        s("auto_add_enabled", self.aa_on.isChecked())
        s("auto_add_groups", new_groups)
        s("auto_add_lodestone", self.aa_lode.isChecked())
        my_chars = setting(self.db, "my_characters") or {}
        for r in range(self.chars.rowCount()):
            folder = self.chars.item(r, 0).text()
            name = " ".join((self.chars.item(r, 1).text() if self.chars.item(r, 1) else "").split())
            old = (my_chars.get(folder) or {}).get("name", "")
            if name and name != old:
                my_chars[folder] = {"name": name, "manual": True}
                if old:
                    self.db.rename_met_as(old, name)
        s("my_characters", my_chars)
        if self.rescan_requested:
            self.db.reset_logfiles()
        self.accept()

    def _rescan(self):
        self.rescan_requested = True
        QMessageBox.information(self, "Re-read chat logs", "All chat logs will be read again when you click OK.")

    def _update_ignored(self):
        n = self.db.ignored_count()
        self.ign_lbl.setText(f"{n} removed player(s) won't be added again." if n else "No removed players.")

    def _clear_ignored(self):
        self.db.clear_ignored()
        self._update_ignored()
