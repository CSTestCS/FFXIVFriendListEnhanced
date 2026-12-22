from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPushButton, QVBoxLayout,
)

from .. import lodestone
from ..worlds import ALL_WORLDS, normalize_world
from .workers import run_job


class AddFriendDialog(QDialog):
    """Ask for name + world, search the Lodestone and let the user confirm the match."""

    def __init__(self, parent=None, name: str = "", world: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Add friend")
        self.resize(460, 420)
        self.selected_id = ""

        self.name = QLineEdit(name)
        self.name.setPlaceholderText("First Last")
        self.world = QComboBox()
        self.world.setEditable(True)
        self.world.addItems([""] + ALL_WORLDS)
        self.world.setCurrentText(world)
        self.search_btn = QPushButton("Search Lodestone")
        self.search_btn.clicked.connect(self.search)
        self.name.returnPressed.connect(self.search)

        form = QFormLayout()
        form.addRow("Character name", self.name)
        row = QHBoxLayout()
        row.addWidget(self.world, 1)
        row.addWidget(self.search_btn)
        form.addRow("World", row)

        self.status = QLabel("Enter a name and world, then search. You can also add without a Lodestone match.")
        self.status.setWordWrap(True)
        self.results = QListWidget()
        self.results.itemDoubleClicked.connect(lambda *_: self.accept_selected())

        self.buttons = QDialogButtonBox()
        self.add_btn = self.buttons.addButton("Add selected", QDialogButtonBox.AcceptRole)
        self.add_plain = self.buttons.addButton("Add without Lodestone", QDialogButtonBox.ActionRole)
        self.buttons.addButton(QDialogButtonBox.Cancel)
        self.add_btn.setEnabled(False)
        self.add_btn.clicked.connect(self.accept_selected)
        self.add_plain.clicked.connect(self.accept_plain)
        self.buttons.rejected.connect(self.reject)
        self.results.currentItemChanged.connect(lambda cur, _: self.add_btn.setEnabled(cur is not None))

        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(self.status)
        lay.addWidget(self.results, 1)
        lay.addWidget(self.buttons)

    # ------------------------------------------------------------------
    def values(self) -> tuple[str, str]:
        name = " ".join(self.name.text().split())
        if name.islower():
            name = name.title()
        return name, normalize_world(self.world.currentText())

    def search(self):
        name, world = self.values()
        if len(name.split()) < 2:
            self.status.setText("FFXIV names have a first and last name, e.g. 'Kae Yoshi'.")
            return
        self.search_btn.setEnabled(False)
        self.results.clear()
        self.status.setText("Searching the Lodestone…")
        run_job(lodestone.search, name, world, on_done=self._on_results, on_fail=self._on_fail)

    def _on_results(self, results):
        self.search_btn.setEnabled(True)
        name, world = self.values()
        exact_row = -1
        for r in results:
            it = QListWidgetItem(f"{r.name}  —  {r.world} [{r.data_center}]")
            it.setData(Qt.UserRole, r)
            self.results.addItem(it)
            if r.name.lower() == name.lower() and (not world or r.world.lower() == world.lower()) and exact_row < 0:
                exact_row = self.results.count() - 1
        if not results:
            self.status.setText("No matches on the Lodestone. Check spelling/world, or add without Lodestone.")
        elif exact_row >= 0:
            self.results.setCurrentRow(exact_row)
            self.status.setText("Exact match found and selected. Click 'Add selected'.")
        else:
            self.status.setText(f"{len(results)} similar characters found; pick the right one.")

    def _on_fail(self, msg):
        self.search_btn.setEnabled(True)
        self.status.setText(f"Lodestone lookup failed: {msg}")

    def accept_selected(self):
        it = self.results.currentItem()
        if not it:
            return
        r = it.data(Qt.UserRole)
        self.name.setText(r.name)
        self.world.setCurrentText(r.world)
        self.selected_id = r.lodestone_id
        self.accept()

    def accept_plain(self):
        name, _ = self.values()
        if not name:
            self.status.setText("Please enter a name.")
            return
        self.selected_id = ""
        self.accept()
