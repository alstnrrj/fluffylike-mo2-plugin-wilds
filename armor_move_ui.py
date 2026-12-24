# -*- coding: utf-8 -*-
"""The "Move armor" window: one row per armor (number and body) the mod has files for, a new armor to pick for each,
then everything applied at once (armor_move.py does the work)."""
import os
import threading
import time

from PyQt6 import QtCore, QtGui, QtWidgets

from . import armor_move, core, ui
from .common import log, log_exc
from .i18n import tr

Qt = QtCore.Qt


def work_dir(organizer):
    """Where the options are copied while a move is applied: next to the mods folder (the same drive, so the changed
    copies are swapped in by renaming)."""
    return os.path.join(os.path.dirname(os.path.normpath(organizer.modsPath())), armor_move.WORK_DIR)


def kind_text(kind):
    return {armor_move.KIND_MODEL: tr("Model"), armor_move.KIND_MATERIAL: tr("Material"),
            armor_move.KIND_PHYSICS: tr("Physics"), armor_move.KIND_PREFAB: tr("Prefab"),
            armor_move.KIND_HAIR: tr("Hair adjust"), armor_move.KIND_AVP: tr("avp"),
            armor_move.KIND_DATA: tr("Data")}.get(kind, "")


def kinds_text(line):
    """The Kind column: how many kinds of files the row has ("Kinds: 5"); nothing for a row with no files."""
    return tr("Kinds: %d") % len(line.parts) if line.parts else ""


def kinds_tip(line):
    """What shows over a row: a line for each kind, "Model 5: ch03_008_0011.mesh, …" (how many files and the
    name of one; the dots when there are more)."""
    return "\n".join(tr("%s %d: %s") % (kind_text(kind), n, name + (", \u2026" if n > 1 else ""))
                     for kind, n, name in line.parts)


OPTION_TIP_MOST = 20     # names over the Target options column; the rest are counted


def option_cells(row, every):
    """(text, tooltip) of the Target options column: "12/15" (the options holding the row / the mod's options),
    and their names in the options window's order (no mark for the enabled ones: a tick read as "the ones that
    change", and all of them do). ("", "") for a mod without options."""
    if not every:
        return "", ""
    order = dict((n, i) for i, n in enumerate(every))
    names = sorted(row, key=lambda n: (order.get(n, len(order)), n))
    lines = names[:OPTION_TIP_MOST]
    if len(names) > OPTION_TIP_MOST:
        lines.append(tr("and %d more") % (len(names) - OPTION_TIP_MOST))
    return "%d/%d" % (len(row), len(every)), "\n".join(lines)


IN_PAK = "in_pak"       # a warning of the window's own: some files of the row are inside a pak


def warning_text(warning):
    return {
        armor_move.WARN_OUTFITS: tr("Several options have outfits for this armor. They move together."),
        armor_move.WARN_OLD_CHAIN: tr("Old physics file (.chain2.13). Physics may not work in the current game."),
        IN_PAK: tr("Files inside a pak cannot be moved"),
    }.get(warning, "")


def warning_tip(warning):
    """What a warning line says when the mouse is on it: why, and what to do."""
    return {
        armor_move.WARN_OUTFITS: tr("Each option has a different outfit in the same armor place. Options that are "
                                    "off move to the same armor too, so turning on another option later still puts "
                                    "it in the same place."),
        armor_move.WARN_OLD_CHAIN: tr("A game update changed the physics file format to 2.14. Check whether there is "
                                      "a new version of the mod."),
        IN_PAK: tr("Files packed in a pak cannot have their paths changed, so they stay at the original armor."),
    }.get(warning, "")


def picked_warnings(name, target, armor, physics, missing=(), hair=None, no_slinger=False, no_helm=False):
    """[(line, tooltip)] for a row (name) moving to armor (target: its name as shown), whose physics there are
    physics (armor_move.physics_same). missing: the row's pieces armor has none of (armor_move.missing_pieces).
    hair: how the hair under the helm changes (armor_move.hair_change). no_slinger: the old armor has a slinger and
    armor has none (target_info "no_slinger"): the game shows the default slinger there. no_helm: the row brings no
    helm, so hair is about the game's helm with the mod's own avp."""
    out = []
    with_own_avp = tr("This mod has no helm, so the helm of the armor picked shows. The hair follows this mod's armor "
                      "settings file (avp).")
    if missing:
        out.append(("\u26a0 " + tr("%s \u2192 %s: no %s here, so they do not show.") % (name, target, ", ".join(missing)),
                    tr("The armor picked has no model for these pieces. They do not show in the game. The other "
                       "pieces move as usual.")))
    if physics == armor_move.PHYSICS_READ:
        out.append(("\u26a0 " + tr("%s \u2192 %s: physics may differ a little.") % (name, target),
                    tr("The mod's physics files are read, but the armor picked has other physics files too, or lacks "
                       "some. The sway may differ a little.")))
    elif physics == armor_move.PHYSICS_CLOTH:
        out.append(("\u26a0 " + tr("%s \u2192 %s: the shape may break when the game starts (cloth physics).")
                    % (name, target),
                    tr("The armor picked uses cloth physics (gpuc) on this piece. Its shape may break when the game "
                       "loads it; taking the piece off and on again fixes it.")))
    elif physics == armor_move.PHYSICS_OFF:
        out.append(("\u26a0 " + tr("%s \u2192 %s: physics may differ.") % (name, target),
                    tr("The armor picked does not read some of this mod's physics files. The sway may be missing or "
                       "look off. With \"Show only armor with compatible physics\" on, such armor is left out of the "
                       "list.")))
    if hair == armor_move.HAIR_HIDDEN:
        out.append(("\u26a0 " + tr("%s \u2192 %s: the hair is hidden when the helm is worn.") % (name, target),
                    with_own_avp if no_helm else
                    tr("This mod has no armor settings file (avp), so the settings of the armor picked are used. "
                       "They hide the hair when the helm is worn.")))
    elif hair == armor_move.HAIR_SHOWN:
        out.append(("\u26a0 " + tr("%s \u2192 %s: the hair shows even with the helm on.") % (name, target),
                    with_own_avp if no_helm else
                    tr("This mod has no armor settings file (avp), so the settings of the armor picked are used. "
                       "The original armor hid the hair, but the armor picked does not, so the hair may stick out "
                       "of the helm.")))
    if no_slinger:
        # seen in the game: Gala Suit moved to Commission (F) showed the default slinger (user, 2026-12-21)
        out.append(("\u26a0 " + tr("%s \u2192 %s: the slinger becomes the default one.") % (name, target),
                    tr("The armor picked has no slinger model, so the default slinger shows. A slinger in the mod "
                       "does not show either.")))
    if armor in armor_move.INNERWEAR:
        out.append(("\u26a0 " + tr("%s \u2192 %s: shown where no armor is worn.") % (name, target),
                    tr("The innerwear place is the body shown when no armor is worn. It shows there instead of on an "
                       "armor.")))
    return out


BACK = "\x00back"           # a row's list item "Back to the original: ..." (armor_move.undo_lines)
COMPATIBLE_KEY = "armor_move_compatible_only"      # the check box's last state, in MO2's hidden per-plugin storage
SAME_HAIR_KEY = "armor_move_same_hair_only"         # the hair check box's, the same way


def target_parts(armor, names, info, body=None):
    """[(text, colour)] of a line of the "Move to" list: the armor (ui.PART_NAME), what differs from the row's own
    armor (ui.PART_WARN), the same physics (ui.PART_GOOD), what is only to know (ui.PART_INFO). body: see target_text."""
    name = names.get(armor)
    parts = [("%s  %s" % (armor, core.with_body(name, body)) if name else armor, ui.PART_NAME)]
    if armor in armor_move.INNERWEAR:
        parts.append((tr("Innerwear"), ui.PART_INFO))
    if info.get("missing"):
        parts.append((tr("no piece: %s") % ", ".join(info["missing"]), ui.PART_WARN))
    if info["physics"] == armor_move.PHYSICS_SAME:
        parts.append((tr("same physics"), ui.PART_GOOD))
    elif info["physics"] == armor_move.PHYSICS_CLOTH:
        parts.append((tr("different cloth physics"), ui.PART_WARN))
    elif info["physics"] == armor_move.PHYSICS_OFF:
        parts.append((tr("different physics"), ui.PART_WARN))
    if info.get("hair") == armor_move.HAIR_HIDDEN:
        parts.append((tr("hair hidden"), ui.PART_WARN))
    elif info.get("hair") == armor_move.HAIR_SHOWN:
        parts.append((tr("hair shown"), ui.PART_WARN))
    if info["no_slinger"]:
        parts.append((tr("no slinger"), ui.PART_WARN))
    if info["used"]:
        parts.append((tr("in use: %s") % ", ".join(info["used"]), ui.PART_INFO))
    return parts


def target_text(armor, names, info, body=None):
    """A line of the "Move to" list: "013_001  Conga (F-F) · same physics · in use: Turbo". body: the body of the
    row, for the name ("Conga (F)" worn on the female body is "Conga (F-F)", as in the Armor column)."""
    return ui.parts_text(target_parts(armor, names, info, body))


def listed(targets, only, search="", english=None, keep=None, same_hair=False):
    """The lines of a "Move to" list ([(armor, text, physics, missing, hair, no_slinger)]): with only, without the armors where a
    physics file of the mod is not read or a piece of the row is missing; with search, those that have it in the line as shown (the number, the name) or in
    the armor's English name (english: {armor: name}), in any case. keep: an armor that always stays (the one
    picked). same_hair: without the armors where the hair under the helm changes (armor_move.hair_change)."""
    needle = search.strip().lower()
    out = []
    for t in targets:
        if t[0] != keep:
            if only and (t[2] in armor_move.PHYSICS_DIFFERENT or t[3]):
                continue
            if same_hair and len(t) > 4 and t[4]:
                continue
            if needle and needle not in t[1].lower() and needle not in (english or {}).get(t[0], "").lower():
                continue
        out.append(t)
    return out


def line_label(line, names):
    """"Rey Dau γ (F-F)  021_301": the armor's name with the body that wears it, then its number."""
    return "%s  %s" % (core.with_body(names.get(line.armor, line.armor), line.body), line.armor)


def row_parts(line, names, before=()):
    """[(text, colour)] of a row's label: line_label (ui.PART_NAME), then in grey (ui.PART_INFO) the armors a moved
    row came from (before, armor numbers) and that all its files are in options that are off."""
    parts = [(line_label(line, names), ui.PART_NAME)]
    if before:
        parts.append((ui.original_text(core.original_names(before, names, line.body)), ui.PART_INFO))
    if line.off:
        parts.append((tr("(disabled option)"), ui.PART_INFO))
    return parts


def row_label(line, names, before=()):
    """row_parts as the Armor column's text."""
    return ui.parts_text(row_parts(line, names, before), ui.ROW_GAP)


def result_text(moved, stashed):
    text = tr("Files moved: %d.") % moved
    if stashed:
        text += "\n" + tr("Files left out because of a name clash: %d. Undoing brings them back.") % stashed
    return text


class ArmorMoveDialog(QtWidgets.QDialog):
    """names: {armor: shown name} (core.armor_display_names). others: {(armor, body): [other enabled mods that change
    it]}. on_changed(): called after the mod's files changed (MO2 and the warnings are told there). english: the
    names in English, which the search box finds too."""

    def __init__(self, organizer, name, path, parent=None, names=None, others=None, on_changed=None, plugin=None,
                 english=None):
        super().__init__(parent)
        self._organizer = organizer
        self._plugin = plugin           # the plugin's name in MO2, to remember the check box under; None: not kept
        self._name = name
        self._path = path
        self._names = names or {}
        self._english = english or {}
        self._others = others or {}
        self._on_changed = on_changed
        self._scan = None
        self._combos = {}               # (armor, body) -> its "Move to" list
        self._search_text = ""          # what the search box holds
        self._warnings = []             # [(line, tooltip)] fill() found; the physics and innerwear ones follow what is picked
        self.shown_warnings = []        # [(line, tooltip)] on show now
        self._warn_labels = []
        self._row_names = {}            # (armor, body) -> the row's name, as the warnings show it
        self.changed = False
        self.setWindowTitle(tr("Move armor - %s") % name)

        self.note = QtWidgets.QLabel()
        self.note.setWordWrap(True)
        self.note.setStyleSheet("QLabel { color: %s; }" % ui.NOTE_WARN)
        self.search = QtWidgets.QLineEdit()         # narrows every row's "Move to" list
        self.search.setPlaceholderText(tr("Search armor"))
        self.search.setToolTip(tr("Search by name, English name or number."))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._on_search)
        self.table = QtWidgets.QTableWidget(0, 5)
        # the options first: they are what changes (user's choice 2026-12-21)
        self._row_html = {}             # a row label's text -> its coloured parts as rich text
        ui.parts_column(self.table, 1, self._row_html)
        self.table.setHorizontalHeaderLabels([tr("Target options"), tr("Armor"), tr("Kind"), tr("Piece"),
                                              tr("Move to")])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        header = self.table.horizontalHeader()
        for col in range(4):
            header.setSectionResizeMode(col, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.warn = QtWidgets.QWidget()            # one label for each warning, each with its own tooltip
        self._warn_lay = QtWidgets.QVBoxLayout(self.warn)
        self._warn_lay.setContentsMargins(0, 0, 0, 0)
        self._warn_lay.setSpacing(0)

        self.compatible = QtWidgets.QCheckBox(tr("Show only armor with compatible physics"))
        self.compatible.setChecked(self._saved(COMPATIBLE_KEY))
        self.compatible.toggled.connect(self._on_compatible)
        # on at first: the mods nearly all show the hair, and a mod without its avp takes the armor picked's
        # setting, so on an armor that hides it the hair the author meant to show is lost (user, 2026-12-21)
        self.same_hair = QtWidgets.QCheckBox(tr("Show only armor with the same helm hair setting"))
        self.same_hair.setToolTip(tr("Leaves out the armor whose setting for hiding the hair under the helm differs "
                                     "from the original armor's."))
        self.same_hair.setChecked(self._saved(SAME_HAIR_KEY))
        self.same_hair.toggled.connect(self._on_same_hair)
        self.apply_button = QtWidgets.QPushButton(tr("Apply"))
        self.apply_button.clicked.connect(self._apply)
        self.back_button = QtWidgets.QPushButton(tr("All back to the original place"))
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
        lay.addWidget(self.search)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.warn)
        boxes = QtWidgets.QHBoxLayout()
        boxes.addWidget(self.compatible)
        boxes.addWidget(self.same_hair)
        boxes.addStretch(1)
        lay.addLayout(boxes)
        lay.addLayout(buttons)
        self.resize(1000, 480)
        self.fill()

    # ---- the check box ----
    def _saved(self, key):
        """A check box's last state (key), on when none was kept."""
        try:
            if self._plugin:
                return self._organizer.persistent(self._plugin, key, True) not in (False, "false", 0)
        except Exception:
            log_exc("armor move: read the check box")
        return True

    def _keep(self, key, on):
        try:
            if self._plugin:
                self._organizer.setPersistent(self._plugin, key, bool(on), True)
        except Exception:
            log_exc("armor move: keep the check box")
        self._refill()

    def _on_compatible(self, on):
        self._keep(COMPATIBLE_KEY, on)

    def _on_same_hair(self, on):
        self._keep(SAME_HAIR_KEY, on)

    def _on_search(self, text):
        self._search_text = text if isinstance(text, str) else ""
        self._refill()

    def _refill(self):
        """Fill every row's list again (the check box or the search text changed), keeping what is picked."""
        picked = self.choices()
        for line in self._scan.rows():
            if line.key in self._combos:
                self._fill_combo(self._combos[line.key], line, picked.get(line.key))
        self._update_buttons()

    # ---- a "Move to" list ----
    def _targets(self, line):
        """[(armor, text, physics, missing, hair, no_slinger)] for a row: every armor of its body the game has a name for (a number without
        one is not an armor a hunter can wear). With no names at all (the table is missing) nothing is left out."""
        key = line.key
        if key not in self._target_cache:
            out = []
            for armor in armor_move.targets(line.body):
                if armor == line.armor or (self._names and not self._names.get(armor)):
                    continue
                info = armor_move.target_info(self._scan, line, armor, self._others)
                parts = target_parts(armor, self._names, info, line.body)
                self._html[ui.parts_text(parts)] = ui.parts_html(parts)
                out.append((armor, ui.parts_text(parts), info["physics"],
                            info["missing"], info["hair"], info["no_slinger"]))
            self._target_cache[key] = out
        return self._target_cache[key]

    def _fill_combo(self, combo, line, picked=None):
        """Fill a row's list: only the armors the mod's physics files are read at while the box is ticked, and only
        those the search text finds. picked: the armor to keep selected (it stays listed)."""
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(tr("None"), None)
        if line.key in self._undo_rows:
            combo.addItem(tr("Back to the original: %s") % ", ".join(
                core.original_names(self._back_to.get(line.key, ()), self._names, line.body)), BACK)
        for t in listed(self._targets(line), self.compatible.isChecked(), self._search_text, self._english,
                        None if picked == BACK else picked, self.same_hair.isChecked()):
            combo.addItem(t[1], t[0])
        index = combo.findData(picked) if picked else 0
        combo.setCurrentIndex(index if index > 0 else 0)
        combo.blockSignals(False)

    # ---- the rows ----
    def fill(self):
        """Read the mod again and show its rows."""
        self._combos = {}
        self._html = {}                 # a list line's text -> its coloured parts as rich text (ui.PartsCombo)
        self._target_cache = {}
        self._scan = armor_move.scan(self._path)
        sc = self._scan
        rows = sc.rows()
        self.table.setRowCount(len(rows))
        try:
            before = core.armor_originals(self._path, [line.key for line in rows])
        except Exception:
            log_exc("armor move: origins")
            before = None
        try:        # where "Back to the original" goes: not the armor before the Mangie mod tools changed it
            self._back_to = armor_move.origins(armor_move.history(self._path))
        except Exception:
            log_exc("armor move: back to")
            self._back_to = {}
        # at their first armor already: nothing to go back to (their records lead to the Mangie mod tools' armor)
        self._home = armor_move.at_first([line.key for line in rows], before, self._back_to) \
            if before is not None else set()
        before = before or {}
        mangie = armor_move.changed_by_mangie(before, self._back_to)
        self.note.setText(tr("This armor was changed with the Mangie mod tools. To put it back, choose the original "
                             "armor in the list.") if mangie else "")
        self.note.setVisible(mangie)
        try:
            self._undo_rows = armor_move.row_undo(self._path)
        except Exception:
            log_exc("armor move: rows to put back")
            self._undo_rows = {}
        for key in self._home:
            self._undo_rows.pop(key, None)
        self._before = before
        every = []
        if sc.managed:
            try:
                every = [o.folder for o in core.scan_installed(self._path) if o.kind == "option"]
            except Exception:
                log_exc("armor move: options")
        warnings = []
        for row, line in enumerate(rows):
            label = line_label(line, self._names)
            held = set(sc.names.get(r, r) for k in line.files for r in sc.files[k].where)
            opt_text, opt_tip = option_cells(sorted(n for n in held if n in every), every)
            parts = row_parts(line, self._names, before.get(line.key, ()))
            if not line.off:
                self._row_html[ui.parts_text(parts, ui.ROW_GAP)] = ui.parts_html(parts, ui.ROW_GAP)
            cells = (opt_text, ui.parts_text(parts, ui.ROW_GAP), kinds_text(line),
                     ", ".join(armor_move.PIECE_NAMES.get(p, p) for p in line.pieces))
            tips = (opt_tip, cells[1], kinds_tip(line), cells[3])
            for col, text in enumerate(cells):
                item = QtWidgets.QTableWidgetItem(text)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                if tips[col]:
                    item.setToolTip(tips[col])
                if line.off:        # gray: the game does not get these files now (they still move)
                    item.setForeground(QtGui.QBrush(self.palette().color(QtGui.QPalette.ColorGroup.Disabled,
                                                                         QtGui.QPalette.ColorRole.Text)))
                elif col == 1:      # the armor's name: the armor line's blue
                    item.setForeground(ui.name_brush())
                self.table.setItem(row, col, item)
            fixed, why = "", ""
            if not line.movable:
                fixed, why = tr("Files inside a pak cannot be moved"), warning_tip(IN_PAK)
            elif line.key not in self._undo_rows and line.key not in self._back_to \
                    and armor_move.rides_along(sc, line):
                fixed = tr("No model file, so it cannot be moved")
                why = tr("This mod has no model for this armor, only files that go with one, such as physics. Move the "
                         "armor that has the model, and the files it needs move along.")
            if fixed:
                item = QtWidgets.QTableWidgetItem(fixed)
                item.setToolTip(why)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self.table.setItem(row, 4, item)
                continue
            combo = ui.PartsCombo(self._html)
            combo.setMaxVisibleItems(25)
            self._fill_combo(combo, line)
            combo.currentIndexChanged.connect(self._update_buttons)
            self.table.setCellWidget(row, 4, combo)
            self._combos[line.key] = combo
            name = label.rsplit("  ", 1)[0]
            self._row_names[line.key] = name
            for w in line.warnings + ([IN_PAK] if line.in_pak else []):
                warnings.append(("\u26a0 %s: %s" % (name, warning_text(w)), warning_tip(w)))
        self._warnings = warnings
        self._update_buttons()

    def choices(self):
        """{(armor, body): the armor picked for it} for the rows that are to move."""
        out = {}
        for key, combo in self._combos.items():
            armor = combo.currentData()
            if armor:
                out[key] = armor
        return out

    def _show_warnings(self, picked):
        """The warnings of the mod, then those of the armor picked for each row (its physics there, an innerwear)."""
        warnings = list(self._warnings)
        for key, armor in picked.items():
            if armor == BACK:
                continue
            physics, missing, hair, no_slinger = dict((t[0], t[2:]) for t in self._target_cache.get(key, ())).get(
                armor, (None, [], None, False))
            body = key[1]
            target = core.with_body(self._names[armor], body) if self._names.get(armor) else armor
            warnings += picked_warnings(self._row_names.get(key, key[0]), target, armor, physics, missing, hair,
                                        no_slinger, "3" not in armor_move.row_pieces(
                                            self._scan, self._scan.lines[key]))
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

    def _update_buttons(self, *_):
        picked = self.choices()
        self._show_warnings(picked)
        self.apply_button.setEnabled(bool(picked))
        try:
            undo = bool(armor_move.history(self._path))
        except Exception:
            log_exc("armor move: history")
            undo = False
        self.back_button.setEnabled(undo and (not self._home or bool(self._all_back())))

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
        self._undone = False        # _apply's job put rows back before it stopped
        try:
            rep = self._wait(fn)
        except armor_move.InUse:
            log("armor move:", what, self._name, "in use")
            QtWidgets.QMessageBox.warning(self, "Fluffylike",
                                          tr("The game is using the files. Close the game and try again."))
            self._after_stop()
            return
        except armor_move.OtherMoves:
            log("armor move:", what, self._name, "hairstyle moves first")
            QtWidgets.QMessageBox.warning(self, "Fluffylike", tr("Put the moved hairstyles of this mod back first."))
            self._after_stop()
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

    def _after_stop(self):
        """A change stopped before it began: the picks stay, unless rows were already put back in the same press."""
        if self._undone:
            self._told()
            self.fill()

    def _told(self):
        """The mod's files changed (or may have, on an error): MO2 and the warnings look again."""
        self.changed = True
        if self._on_changed is not None:
            try:
                self._on_changed()
            except Exception:
                log_exc("armor move: tell")

    def _confirm(self, text):
        return QtWidgets.QMessageBox.question(self, "Fluffylike", text) == QtWidgets.QMessageBox.StandardButton.Yes

    def _apply(self):
        choices = self.choices()
        backs = sorted(k for k, v in choices.items() if v == BACK)
        moves = dict((k, v) for k, v in choices.items() if v != BACK)
        work = work_dir(self._organizer)
        if not backs:
            sc = self._scan
            plans = armor_move.plan(sc, moves)
            if not plans:
                return
            log("armor move: apply", self._name, sorted(moves.items()), armor_move.count(plans))
            self._do("apply", lambda: armor_move.apply(self._path, sc, plans, work))
            return
        partners = sorted(set(p for k in backs for p in self._undo_rows.get(k, ())) - set(backs))
        if partners and not self._confirm(tr("%s will be put back too. Continue?") % ", ".join(
                self._row_names.get(k) or core.with_body(self._names.get(k[0]) or k[0], k[1]) for k in partners)):
            return
        for k in partners:
            moves.pop(k, None)
        log("armor move: back", self._name, backs, "then", sorted(moves.items()))
        path = self._path

        def job():
            rep = armor_move.undo_lines(path, backs, work) or {"moved": 0, "deploy": None}
            self._undone = True
            if moves:
                sc = armor_move.scan(path)
                plans = armor_move.plan(sc, moves)
                if plans:
                    more = armor_move.apply(path, sc, plans, work)
                    skipped = list(((rep.get("deploy") or {}).get("skipped") or [])) + \
                        list(((more.get("deploy") or {}).get("skipped") or []))
                    rep = {"moved": rep["moved"] + more["moved"], "stashed": more["stashed"],
                           "deploy": dict(more.get("deploy") or {}, skipped=skipped)}
            return rep

        self._do("apply", job)

    def _all_back(self):
        """With rows at their first armor already (_home): the others, but those that would take one of them along."""
        return sorted(k for k, partners in self._undo_rows.items() if not self._home.intersection(partners))

    def _back(self):
        if not self._confirm(tr("All changed armor goes back to the original. Continue?")):
            return
        work = work_dir(self._organizer)
        if self._home:
            path, keys = self._path, self._all_back()
            self._do("undo", lambda: armor_move.undo_lines(path, keys, work) or {"moved": 0, "deploy": None})
            return
        self._do("undo", lambda: armor_move.undo(self._path, work))
