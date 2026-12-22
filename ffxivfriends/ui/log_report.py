"""Shows which chat log files exist, which were read, and the dates they cover."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QHeaderView, QLabel, QPlainTextEdit, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

from .. import chatlog
from ..db import Database
from .settings_dialog import setting
from .workers import run_job


def _date(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d") if ts else "—"


class LogReportDialog(QDialog):
    def __init__(self, db: Database, last_scan=None, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Chat log report")
        self.resize(900, 520)
        self.game_dir = setting(db, "game_dir") or str(chatlog.default_game_dir())
        self.info = QLabel(f"Looking in: {self.game_dir}\nCounting files…")
        self.info.setWordWrap(True)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["Log folder", "Your character", "Files", "Readable", "Chat lines", "Oldest", "Newest"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(170)
        if last_scan is not None:
            lines = [f"Last scan: read {last_scan.files:,} new/changed file(s) of {last_scan.total_files:,}."]
            lines += [f"Unreadable (layout not recognised): {p}" for p in last_scan.unreadable]
            lines += [f"Failed: {e}" for e in last_scan.errors]
            self.details.setPlainText("\n".join(lines))
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.itemSelectionChanged.connect(self._show_files)
        self._reports = []
        self._scan_text = self.details.toPlainText()
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(self.info)
        lay.addWidget(self.table, 1)
        lay.addWidget(QLabel("Details (select a character to list its log files)"))
        lay.addWidget(self.details)
        lay.addWidget(bb)
        run_job(chatlog.folder_reports, self.game_dir, on_done=self._show, on_fail=self._fail)

    def _show(self, reports):
        self._reports = reports
        names = setting(self.db, "my_characters") or {}
        self.table.setRowCount(len(reports))
        files = sum(r.files for r in reports)
        bad = []
        for i, r in enumerate(reports):
            vals = [r.folder, (names.get(r.folder) or {}).get("name", "?"), f"{r.files:,}", f"{r.readable:,}",
                    f"{r.lines:,}", _date(r.first_ts), _date(r.last_ts)]
            for j, v in enumerate(vals):
                self.table.setItem(i, j, QTableWidgetItem(v))
            bad += [f"{r.folder}\\{n}" for n in r.unreadable or []]
        self.info.setText(f"Looking in: {self.game_dir}\n{len(reports)} character folder(s), {files:,} log file(s).")
        if bad:
            extra = "\n".join(["", f"{len(bad)} file(s) whose layout wasn't recognised:"] + bad[:200])
            self.details.setPlainText(self.details.toPlainText() + extra)

    def _show_files(self):
        rows = {i.row() for i in self.table.selectedIndexes()}
        if not rows:
            return
        r = self._reports[min(rows)]
        lines = [f"{r.folder}: {r.files} file(s), sorted by name. If low-numbered files hold newer "
                 "dates than high-numbered ones, the game has been writing over older files.", ""]
        lines.append(f"{'File':<16}{'Saved':<18}{'First line':<18}{'Last line':<18}Lines")
        fmt = "%Y-%m-%d %H:%M"
        for name, first, last, n, mt in sorted(r.file_list or []):
            lines.append(f"{name:<16}{datetime.fromtimestamp(mt).strftime(fmt):<18}"
                         f"{datetime.fromtimestamp(first).strftime(fmt):<18}"
                         f"{datetime.fromtimestamp(last).strftime(fmt):<18}{n:,}")
        lines += [f"{n:<16}(layout not recognised)" for n in r.unreadable or []]
        self.details.setPlainText("\n".join(lines))
        font = self.details.font()
        font.setFamily("Consolas")
        font.setStyleHint(font.StyleHint.Monospace)
        self.details.setFont(font)

    def _fail(self, msg):
        self.info.setText(f"Couldn't read the log folder: {msg}")
