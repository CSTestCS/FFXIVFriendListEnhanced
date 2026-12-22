from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from .. import chatlog, ocr
from ..db import Database

DEFAULTS = {
    "screenshot_logging": False,
    "screenshot_dir": "",
    "screenshot_open_immediately": False,
    "chatlog_enabled": False,
    "chatlog_friends_only": True,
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
        self.resize(640, 0)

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
        self.cl_friends = QCheckBox("Only keep messages from/to people on this friend list")
        self.cl_friends.setChecked(setting(db, "chatlog_friends_only"))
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
        lay = QVBoxLayout(self)
        for g in (g1, g2, g3, g4):
            lay.addWidget(g)
        lay.addWidget(bb)

    def save(self):
        s = self.db.set_setting
        s("screenshot_logging", self.ss_on.isChecked())
        s("screenshot_dir", self.ss_dir.text().strip())
        s("screenshot_open_immediately", self.ss_open.isChecked())
        s("chatlog_enabled", self.cl_on.isChecked())
        s("chatlog_friends_only", self.cl_friends.isChecked())
        s("chatlog_interval", self.cl_int.value())
        s("game_dir", self.game_dir.text().strip())
        s("ocr_engine", self.engine.currentText())
        s("tesseract_path", self.tess.text().strip())
        s("lodestone_refresh_days", self.refresh.value())
        s("online_timeout_minutes", self.timeout.value())
        self.accept()
