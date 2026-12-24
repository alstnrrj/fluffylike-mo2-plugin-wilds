# -*- coding: utf-8 -*-
"""The equipment list part of the update window (refw.RefDialog): gets newer equipment tables (tables.py) from GitHub,
so that equipment a game update added needs no new version of the plugin. GitHub is read only while the window is
open. The user sees "equipment list"; the code and the branch on GitHub say tables."""
from PyQt6 import QtWidgets

from . import tables
from .common import log, log_exc
from .i18n import tr
from .refw import Cancelled, fetch
from .ui import bold_title

# the branch "tables" of the plugin's public repository holds the info file and the zip (dev\build_tables.py)
URL = "https://raw.githubusercontent.com/alstnrrj/fluffylike-mo2-plugin-wilds/tables/"
ZIP = "tables.zip"


class TablesPanel(QtWidgets.QGroupBox):
    """check() is called by the window, after its own check."""

    def __init__(self, parent=None):
        super().__init__(tr("Equipment list"), parent)
        bold_title(self)
        self._info = None           # the info file on GitHub
        lay = QtWidgets.QVBoxLayout(self)
        self.status = QtWidgets.QLabel(tr("Checking GitHub..."))
        font = self.status.font()
        font.setBold(True)
        self.status.setFont(font)
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        grid = QtWidgets.QGridLayout()
        grid.setContentsMargins(12, 4, 0, 4)
        grid.setColumnStretch(1, 1)
        self.current = QtWidgets.QLabel(tables.used_label())
        self.latest = QtWidgets.QLabel("")
        for i, (name, value) in enumerate(((tr("Current"), self.current), (tr("Latest"), self.latest))):
            grid.addWidget(QtWidgets.QLabel(name), i, 0)
            grid.addWidget(value, i, 1)
        lay.addLayout(grid)
        row = QtWidgets.QHBoxLayout()
        self.get_btn = QtWidgets.QPushButton(tr("Update"))
        self.get_btn.clicked.connect(self.download)
        self.get_btn.setEnabled(False)
        row.addWidget(self.get_btn)
        row.addStretch(1)
        lay.addLayout(row)

    def _open(self, *_a):
        """Closing the window stops the download (fetch's progress). So does installing REFramework, which hides it."""
        return self.isVisible()

    def check(self):
        if not self._open():
            return
        try:
            self._info = tables.parse_info(fetch(URL + tables.INFO, self._open))
        except Cancelled:
            return
        except Exception:
            log_exc("tables: check")
        self.show_state()

    def show_state(self):
        ready = tables.dates()[1]
        self.latest.setText(tables.label(self._info) if self._info else "")
        can = new = False
        if self._info is None:
            text = tr("Could not check GitHub. Check fluffylike.log in the plugin folder.")
        elif self._info["date"] > ready:
            can = new = self._info["format"] == tables.FORMAT
            text = tr("⬆ A new equipment list is available") if new else tr(
                "The new equipment list needs a newer version of Fluffylike.")
        elif tables.restart_needed():
            text = tr("Updated. Restart MO2 to use the new equipment list.")
        else:
            text = tr("✔ Up to date")
            can = self._info["date"] == ready and self._info["format"] == tables.FORMAT
        self.status.setText(text)
        # up to date: the same set can be downloaded again, in case files of it are missing or damaged
        self.get_btn.setText(tr("Reinstall (%s)") % ready if self._info and not new else tr("Update"))
        self.get_btn.setEnabled(can)

    def download(self):
        self.get_btn.setEnabled(False)
        self.status.setText(tr("Downloading..."))
        try:
            tables.install(fetch(URL + ZIP, self._open), self._info)
            log("tables: downloaded", self._info["date"])
        except Cancelled:
            log("tables: download cancelled")
            return
        except Exception:
            log_exc("tables: download")
            self.status.setText(tr("Installing failed. Check fluffylike.log in the plugin folder."))
            self.get_btn.setEnabled(True)
            return
        self.show_state()
