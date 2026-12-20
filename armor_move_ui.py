# -*- coding: utf-8 -*-
"""The "Move armor" window: one row per armor (number and body) the mod has files for, a new armor to pick for each,
then everything applied at once (armor_move.py does the work)."""
import os
import threading
import time

from PyQt6 import QtCore, QtWidgets

from . import armor_move, core, ui
from .common import log, log_exc
from .i18n import tr

Qt = QtCore.Qt


def work_dir(organizer):
    """Where the options are copied while a move is applied: next to the mods folder (the same drive, so the changed
    copies are swapped in by renaming)."""
    return os.path.join(os.path.dirname(os.path.normpath(organizer.modsPath())), armor_move.WORK_DIR)


def kind_text(kind):
    return {armor_move.KIND_MODEL: tr("Model"), armor_move.KIND_HAIR: tr("Hair adjust only"),
            armor_move.KIND_AVP: tr("avp only")}.get(kind, "")


def warning_text(warning):
    return {
        armor_move.WARN_OTHER: tr("Uses files of another armor too. The shape may be off after a move."),
        armor_move.WARN_NO_PREFAB: tr("Uses the settings of the armor it moves to. Physics may be off."),
        armor_move.WARN_OUTFITS: tr("Several outfits are in the same place. They move together."),
        armor_move.WARN_OLD_CHAIN: tr("Old physics file (.chain2.13). Physics may not work in the current game."),
    }.get(warning, "")


def target_text(armor, names, info):
    """A line of the "Move to" list: "013_001  Conga (F) · same physics · in use: Turbo"."""
    parts = ["%s  %s" % (armor, names.get(armor, "")) if names.get(armor) else armor]
    if info["physics"] is True:
        parts.append(tr("same physics"))
    elif info["physics"] is False:
        parts.append(tr("different physics"))
    if info["no_slinger"]:
        parts.append(tr("no slinger"))
    if info["used"]:
        parts.append(tr("in use: %s") % ", ".join(info["used"]))
    return " \u00b7 ".join(parts)


def line_label(line, names):
    """"Rey Dau γ (F-F)  021_301": the armor's name with the body that wears it, then its number."""
    return "%s  %s" % (core.with_body(names.get(line.armor, line.armor), line.body), line.armor)


def result_text(moved, stashed):
    text = tr("Files moved: %d.") % moved
    if stashed:
        text += "\n" + tr("Files left out because of a name clash: %d. Undoing brings them back.") % stashed
    return text


class ArmorMoveDialog(QtWidgets.QDialog):
    """names: {armor: shown name} (core.armor_display_names). others: {(armor, body): [other enabled mods that change
    it]}. on_changed(): called after the mod's files changed (MO2 and the warnings are told there)."""

    def __init__(self, organizer, name, path, parent=None, names=None, others=None, on_changed=None):
        super().__init__(parent)
        self._organizer = organizer
        self._name = name
        self._path = path
        self._names = names or {}
        self._others = others or {}
        self._on_changed = on_changed
        self._scan = None
        self._combos = {}               # (armor, body) -> its "Move to" list
        self.changed = False
        self.setWindowTitle(tr("Move armor - %s") % name)

        self.note = QtWidgets.QLabel()
        self.note.setWordWrap(True)
        self.note.setStyleSheet("QLabel { color: %s; }" % ui.NOTE_WARN)
        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([tr("Armor"), tr("Kind"), tr("Piece"), tr("Move to")])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        header = self.table.horizontalHeader()
        for col in range(3):
            header.setSectionResizeMode(col, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.warn = QtWidgets.QLabel()
        self.warn.setWordWrap(True)
        self.warn.setTextFormat(Qt.TextFormat.PlainText)
        self.warn.setStyleSheet("QLabel { color: %s; }" % ui.NOTE_WARN)

        self.apply_button = QtWidgets.QPushButton(tr("Apply"))
        self.apply_button.clicked.connect(self._apply)
        self.back_button = QtWidgets.QPushButton(tr("Back to the original place"))
        self.back_button.clicked.connect(self._back)
        self.close_button = QtWidgets.QPushButton(tr("Close"))
        self.close_button.clicked.connect(self.accept)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(self.apply_button)
        buttons.addWidget(self.back_button)
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)

        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(self.note)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.warn)
        lay.addLayout(buttons)
        self.resize(820, 380)
        self.fill()

    # ---- the rows ----
    def fill(self):
        """Read the mod again and show its rows."""
        self._combos = {}
        self._scan = armor_move.scan(self._path)
        sc = self._scan
        rows = sc.rows()
        self.note.setText(tr("For a Mangie mod, moving it with the Mangie mod tools is recommended.")
                          if sc.mangie else "")
        self.note.setVisible(bool(sc.mangie))
        self.table.setRowCount(len(rows))
        warnings = []
        for row, line in enumerate(rows):
            label = line_label(line, self._names)
            cells = (label, kind_text(line.kind) if line.files else "",
                     ", ".join(armor_move.PIECE_NAMES.get(p, p) for p in line.pieces))
            for col, text in enumerate(cells):
                item = QtWidgets.QTableWidgetItem(text)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self.table.setItem(row, col, item)
            if not line.movable:
                item = QtWidgets.QTableWidgetItem(tr("Files inside a pak cannot be moved"))
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self.table.setItem(row, 3, item)
                continue
            combo = QtWidgets.QComboBox()
            combo.setMaxVisibleItems(25)
            combo.addItem(tr("As it is"), None)
            for armor in armor_move.targets(line.body):
                if armor != line.armor:
                    combo.addItem(target_text(armor, self._names,
                                              armor_move.target_info(sc, line, armor, self._others)), armor)
            combo.currentIndexChanged.connect(self._update_buttons)
            self.table.setCellWidget(row, 3, combo)
            self._combos[line.key] = combo
            name = label.rsplit("  ", 1)[0]
            for w in line.warnings:
                warnings.append("\u26a0 %s: %s" % (name, warning_text(w)))
            if line.in_pak:
                warnings.append("\u26a0 %s: %s" % (name, tr("Files inside a pak cannot be moved")))
        self.warn.setText("\n".join(warnings))
        self.warn.setVisible(bool(warnings))
        self._update_buttons()

    def choices(self):
        """{(armor, body): the armor picked for it} for the rows that are to move."""
        out = {}
        for key, combo in self._combos.items():
            armor = combo.currentData()
            if armor:
                out[key] = armor
        return out

    def _update_buttons(self, *_):
        self.apply_button.setEnabled(bool(self.choices()))
        try:
            undo = bool(armor_move.history(self._path))
        except Exception:
            log_exc("armor move: history")
            undo = False
        self.back_button.setEnabled(undo)

    # ---- the work ----
    def _wait(self, fn):
        """Run fn in a thread while the window keeps drawing; its result, or its error raised here."""
        result = {}

        def run():
            try:
                result["r"] = fn()
            except BaseException as e:      # handed over to the window's thread
                result["e"] = e

        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.setEnabled(False)
        QtWidgets.QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            while t.is_alive():
                QtWidgets.QApplication.processEvents()
                time.sleep(0.05)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
            self.setEnabled(True)
        if "e" in result:
            raise result["e"]
        return result["r"]

    def _do(self, what, fn):
        """Run a change, tell MO2, say how it went and show the rows again."""
        try:
            rep = self._wait(fn)
        except armor_move.InUse:
            log("armor move:", what, self._name, "in use")
            QtWidgets.QMessageBox.warning(self, "Fluffylike",
                                          tr("The game is using the files. Close the game and try again."))
            return
        except Exception:
            log_exc("armor move: " + what)
            self._told()
            QtWidgets.QMessageBox.warning(self, "Fluffylike", tr("Something went wrong while changing options. "
                                                                 "Check fluffylike.log in the plugin folder."))
            self.fill()
            return
        log("armor move:", what, self._name, rep)
        if rep is not None:
            self._told()
            QtWidgets.QMessageBox.information(self, "Fluffylike",
                                              result_text(rep.get("moved", 0), rep.get("stashed", 0)))
            deploy = rep.get("deploy") or {}
            ui.tell_skipped(self, deploy.get("skipped") or [])
        self.fill()

    def _told(self):
        """The mod's files changed (or may have, on an error): MO2 and the warnings look again."""
        self.changed = True
        if self._on_changed is not None:
            try:
                self._on_changed()
            except Exception:
                log_exc("armor move: tell")

    def _apply(self):
        choices = self.choices()
        sc = self._scan
        plans = armor_move.plan(sc, choices)
        if not plans:
            return
        log("armor move: apply", self._name, sorted(choices.items()), armor_move.count(plans))
        work = work_dir(self._organizer)
        self._do("apply", lambda: armor_move.apply(self._path, sc, plans, work))

    def _back(self):
        work = work_dir(self._organizer)
        self._do("undo", lambda: armor_move.undo(self._path, work))
