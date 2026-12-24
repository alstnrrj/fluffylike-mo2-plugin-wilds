# -*- coding: utf-8 -*-
"""The "Move hairstyle" window: one row per hairstyle number the mod has files for, a new number to pick for each,
then everything applied at once (hair_move.py does the work). Its own window, not a part of "Move armor": a helm row
there has hair adjust files too, and the two read as one thing (user, 2026-12-21)."""
import os

from PyQt6 import QtCore, QtGui, QtWidgets

from . import armor_move, armor_move_ui, core, hair_move, ui
from .common import log, log_exc
from .i18n import tr

Qt = QtCore.Qt
BACK = armor_move_ui.BACK


def work_dir(organizer):
    return os.path.join(os.path.dirname(os.path.normpath(organizer.modsPath())), hair_move.WORK_DIR)


def number_label(num, names):
    """"No. 30", 'No. 46 "Hero's Topknot"' of a hairstyle model ("0501"), as the hairstyle line names it."""
    return core.hair_label("001/" + num, names)[0]


def row_parts(line, names, before=()):
    """[(text, colour)] of a row's label: "No. 30 (F)", the number and the bodies the row has (ui.PART_NAME), then
    in grey (ui.PART_INFO) the numbers it came from and whether all its files are in options that are off."""
    label = number_label(line.num, names)
    bodies = "\u00b7".join(b for b in ("M", "F") if b in line.bodies)
    if bodies:
        label += " (%s)" % bodies
    parts = [(label, ui.PART_NAME)]
    if before:
        parts.append((ui.original_text([number_label(n, names) for n in before]), ui.PART_INFO))
    if line.off:
        parts.append((tr("(disabled option)"), ui.PART_INFO))
    return parts


def row_label(line, names, before=()):
    """row_parts as the Hairstyle column's text."""
    return ui.parts_text(row_parts(line, names, before), ui.ROW_GAP)


def target_parts(num, names, info):
    """[(text, colour)] of a line of the "New hairstyle" list: the number (ui.PART_NAME), the mods in use
    (ui.PART_INFO)."""
    parts = [(number_label(num, names), ui.PART_NAME)]
    if info["used"]:
        parts.append((tr("in use: %s") % ", ".join(info["used"]), ui.PART_INFO))
    return parts


def target_text(num, names, info):
    """A line of the "New hairstyle" list: "No. 31 · in use: Just Hair"."""
    return ui.parts_text(target_parts(num, names, info))


class HairMoveDialog(QtWidgets.QDialog):
    """names: core.equip_display_names (the hairstyle labels). others: {(model, HAIR): [other enabled mods that change
    it]}. on_changed(): called after the mod's files changed."""

    def __init__(self, organizer, name, path, parent=None, names=None, others=None, on_changed=None):
        super().__init__(parent)
        self._organizer = organizer
        self._name = name
        self._path = path
        self._names = names or {}
        self._others = others or {}
        self._on_changed = on_changed
        self._scan = None
        self._combos = {}               # (num, "") -> its "New hairstyle" list
        self._html = {}                 # a list line's text -> its coloured parts as rich text (ui.PartsCombo)
        self._undo_rows = {}
        self._before = {}
        self._warn_labels = []
        self.shown_warnings = []
        self.changed = False
        self.setWindowTitle(tr("Move hairstyle - %s") % name)

        self.table = QtWidgets.QTableWidget(0, 3)
        self._row_html = {}             # a row label's text -> its coloured parts as rich text
        ui.parts_column(self.table, 1, self._row_html)
        self.table.setHorizontalHeaderLabels([tr("Target options"), tr("Hairstyle"), tr("New hairstyle")])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        header = self.table.horizontalHeader()
        for col in range(2):
            header.setSectionResizeMode(col, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.warn = QtWidgets.QWidget()
        self._warn_lay = QtWidgets.QVBoxLayout(self.warn)
        self._warn_lay.setContentsMargins(0, 0, 0, 0)
        self._warn_lay.setSpacing(0)
        self.apply_button = QtWidgets.QPushButton(tr("Apply"))
        self.apply_button.clicked.connect(self._apply)
        self.back_button = QtWidgets.QPushButton(tr("All back to the original hairstyle"))
        self.back_button.clicked.connect(self._back)
        self.close_button = QtWidgets.QPushButton(tr("Close"))
        self.close_button.clicked.connect(self.accept)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(self.apply_button)
        buttons.addWidget(self.back_button)
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.warn)
        lay.addLayout(buttons)
        self.resize(760, 400)
        self.fill()

    def _targets(self, line):
        out = []
        for num in hair_move.targets():
            if num == line.num:
                continue
            info = hair_move.target_info(self._scan, line, num, self._others)
            parts = target_parts(num, self._names, info)
            self._html[ui.parts_text(parts)] = ui.parts_html(parts)
            out.append((num, ui.parts_text(parts)))
        return out

    def _fill_combo(self, combo, line):
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(tr("None"), None)
        if line.key in self._undo_rows:
            combo.addItem(tr("Back to the original hairstyle: %s") % ", ".join(
                number_label(n, self._names) for n in self._before.get(line.key, ())), BACK)
        for num, text in self._targets(line):
            combo.addItem(text, num)
        combo.setCurrentIndex(0)
        combo.blockSignals(False)

    def fill(self):
        """Read the mod again and show its rows."""
        self._combos = {}
        self._scan = hair_move.scan(self._path)
        sc = self._scan
        rows = sc.rows()
        self.table.setRowCount(len(rows))
        try:
            self._before = armor_move.origins(hair_move.history(self._path))
            self._undo_rows = hair_move.row_undo(self._path)
        except Exception:
            log_exc("hair move: history")
            self._before, self._undo_rows = {}, {}
        every = []
        if sc.managed:
            try:
                every = [o.folder for o in core.scan_installed(self._path) if o.kind == "option"]
            except Exception:
                log_exc("hair move: options")
        warnings = []
        for row, line in enumerate(rows):
            held = set(sc.names.get(r, r) for k in line.files for r in sc.files[k].where)
            opt_text, opt_tip = armor_move_ui.option_cells(sorted(n for n in held if n in every), every)
            parts = row_parts(line, self._names, self._before.get(line.key, ()))
            label = ui.parts_text(parts, ui.ROW_GAP)
            if not line.off:
                self._row_html[label] = ui.parts_html(parts, ui.ROW_GAP)
            for col, (text, tip) in enumerate(((opt_text, opt_tip), (label, label))):
                item = QtWidgets.QTableWidgetItem(text)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                if tip:
                    item.setToolTip(tip)
                if line.off:
                    item.setForeground(QtGui.QBrush(self.palette().color(QtGui.QPalette.ColorGroup.Disabled,
                                                                         QtGui.QPalette.ColorRole.Text)))
                elif col == 1:
                    item.setForeground(ui.name_brush())
                self.table.setItem(row, col, item)
            if not line.movable:
                item = QtWidgets.QTableWidgetItem(tr("Files inside a pak cannot be moved"))
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self.table.setItem(row, 2, item)
                continue
            combo = ui.PartsCombo(self._html)
            combo.setMaxVisibleItems(25)
            self._fill_combo(combo, line)
            combo.currentIndexChanged.connect(self._update_buttons)
            self.table.setCellWidget(row, 2, combo)
            self._combos[line.key] = combo
            if line.in_pak:
                warnings.append(("\u26a0 %s: %s" % (number_label(line.num, self._names),
                                                    armor_move_ui.warning_text(armor_move_ui.IN_PAK)),
                                 armor_move_ui.warning_tip(armor_move_ui.IN_PAK)))
        self._show_warnings(warnings)
        self._update_buttons()

    def _show_warnings(self, warnings):
        self.shown_warnings = warnings
        for label in self._warn_labels:
            label.setParent(None)
            label.deleteLater()
        self._warn_labels = []
        for text, tip in warnings:
            label = QtWidgets.QLabel(text)
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setStyleSheet("QLabel { color: %s; }" % ui.NOTE_WARN)
            label.setToolTip(tip)
            self._warn_lay.addWidget(label)
            self._warn_labels.append(label)
        self.warn.setVisible(bool(warnings))

    def choices(self):
        out = {}
        for key, combo in self._combos.items():
            num = combo.currentData()
            if num:
                out[key] = num
        return out

    def _update_buttons(self, *_):
        self.apply_button.setEnabled(bool(self.choices()))
        try:
            undo = bool(hair_move.history(self._path))
        except Exception:
            log_exc("hair move: history")
            undo = False
        self.back_button.setEnabled(undo)

    # ---- the work ----
    def _wait(self, fn):
        return armor_move_ui.ArmorMoveDialog._wait(self, fn)

    def _confirm(self, text):
        return QtWidgets.QMessageBox.question(self, "Fluffylike", text) == QtWidgets.QMessageBox.StandardButton.Yes

    def _after_stop(self):
        """A change stopped before it began: the picks stay, unless rows were already put back in the same press."""
        if self._undone:
            self._told()
            self.fill()

    def _told(self):
        self.changed = True
        if self._on_changed is not None:
            try:
                self._on_changed()
            except Exception:
                log_exc("hair move: tell")

    def _do(self, what, fn):
        self._undone = False        # _apply's job put rows back before it stopped
        try:
            rep = self._wait(fn)
        except armor_move.InUse:
            log("hair move:", what, self._name, "in use")
            QtWidgets.QMessageBox.warning(self, "Fluffylike",
                                          tr("The game is using the files. Close the game and try again."))
            self._after_stop()
            return
        except armor_move.OtherMoves:
            log("hair move:", what, self._name, "armor moves first")
            QtWidgets.QMessageBox.warning(self, "Fluffylike", tr("Put the moved armor of this mod back first."))
            self._after_stop()
            return
        except Exception:
            log_exc("hair move: " + what)
            self._told()
            QtWidgets.QMessageBox.warning(self, "Fluffylike", tr("Something went wrong while changing options. "
                                                                 "Check fluffylike.log in the plugin folder."))
            self.fill()
            return
        log("hair move:", what, self._name, rep)
        if rep is not None:
            self._told()
            QtWidgets.QMessageBox.information(self, "Fluffylike", armor_move_ui.result_text(
                rep.get("moved", 0), rep.get("stashed", 0)))
            ui.tell_skipped(self, (rep.get("deploy") or {}).get("skipped") or [])
        self.fill()

    def _apply(self):
        choices = self.choices()
        backs = sorted(k for k, v in choices.items() if v == BACK)
        moves = dict((k, v) for k, v in choices.items() if v != BACK)
        work = work_dir(self._organizer)
        path = self._path
        if not backs:
            sc = self._scan
            plans = hair_move.plan(sc, moves)
            if not plans:
                return
            log("hair move: apply", self._name, sorted(moves.items()), hair_move.count(plans))
            self._do("apply", lambda: hair_move.apply(path, sc, plans, work))
            return
        partners = sorted(set(p for k in backs for p in self._undo_rows.get(k, ())) - set(backs))
        if partners and not self._confirm(tr("%s will be put back too. Continue?") % ", ".join(
                number_label(k[0], self._names) for k in partners)):
            return
        for k in partners:
            moves.pop(k, None)
        log("hair move: back", self._name, backs, "then", sorted(moves.items()))

        def job():
            rep = hair_move.undo_lines(path, backs, work) or {"moved": 0, "deploy": None}
            self._undone = True
            if moves:
                sc = hair_move.scan(path)
                plans = hair_move.plan(sc, moves)
                if plans:
                    more = hair_move.apply(path, sc, plans, work)
                    skipped = list(((rep.get("deploy") or {}).get("skipped") or [])) + \
                        list(((more.get("deploy") or {}).get("skipped") or []))
                    rep = {"moved": rep["moved"] + more["moved"], "stashed": more["stashed"],
                           "deploy": dict(more.get("deploy") or {}, skipped=skipped)}
            return rep

        self._do("apply", job)

    def _back(self):
        if not self._confirm(tr("All moved hairstyles go back to the original. Continue?")):
            return
        work = work_dir(self._organizer)
        self._do("undo", lambda: hair_move.undo(self._path, work))
