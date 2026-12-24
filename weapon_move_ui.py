# -*- coding: utf-8 -*-
"""The "Move weapon" window: one row per weapon model the mod has files for, a weapon of the same type to pick for
each, then everything applied at once (weapon_move.py does the work). Its own window, like "Move hairstyle"; the list
is long (about forty weapons a type), so it has the search box of "Move armor"."""
import os

from PyQt6 import QtCore, QtGui, QtWidgets

from . import armor_move, armor_move_ui, core, ui, weapon_move
from .common import log, log_exc
from .i18n import tr

Qt = QtCore.Qt
BACK = armor_move_ui.BACK


def work_dir(organizer):
    return os.path.join(os.path.dirname(os.path.normpath(organizer.modsPath())), weapon_move.WORK_DIR)


def weapon_label(model, names):
    """"Zoh Rafel (Long Sword)" of a weapon model, as the weapon line names it."""
    return core.spot_label((model, core.WEAPON), names)


def row_parts(line, names, before=()):
    """[(text, colour)] of a row's label: the weapon's name (ui.PART_NAME), then in grey (ui.PART_INFO) that a Gogma
    Artian row's colour folders do not move, the weapons a moved row came from, and that all its files are in
    options that are off."""
    parts = [(weapon_label(line.model, names), ui.PART_NAME)]
    if line.colors:
        parts.append((tr("9 colors not moved"), ui.PART_INFO))
    if before:
        parts.append((ui.original_text([weapon_label(m, names) for m in before]), ui.PART_INFO))
    if line.off:
        parts.append((tr("(disabled option)"), ui.PART_INFO))
    return parts


def row_label(line, names, before=()):
    """"Zoh Rafel (Long Sword, Zoh Shia Tree)  [original: ...]": row_parts as the Weapon column's text."""
    return ui.parts_text(row_parts(line, names, before), ui.ROW_GAP)


def short_label(model, names):
    """"Zoh Rafel (Zoh Shia Tree)": the weapon's name without its type, for the list (every weapon of it is of the
    row's type); "Cosmoloid Edge" of a weapon in no tree."""
    name = weapon_label(model, names)
    kind = names.get(model[:4])
    if kind and name.endswith(" (%s)" % kind):
        name = name[:-len(" (%s)" % kind)]
    elif kind and name.endswith(")") and " (%s, " % kind in name:
        head, tree = name.rsplit(" (%s, " % kind, 1)
        name = "%s (%s" % (head, tree)
    return name


def part_text(kind):
    """What the second part of a weapon type ("03") is called: "sheath", "shield", "second blade", "quiver"."""
    return {weapon_move.SHEATH: tr("sheath"), weapon_move.SHIELD: tr("shield"), weapon_move.BLADE: tr("second blade"),
            weapon_move.QUIVER: tr("quiver")}.get(weapon_move.second_part(kind), "")


def target_parts(model, names, info):
    """[(text, colour)] of a line of the "New weapon" list: the name (ui.PART_NAME), what may break (PART_WARN),
    what is only to know (PART_INFO: the mods in use). The game's own sheath showing is amber too: seen in the game,
    a blade alone does not fit the sheath of the weapon picked (Zoh Shia Longsword, Virtuous Treaty). The second part comes first: it
    is told of most lines, so it stays in one place."""
    parts = [(short_label(model, names), ui.PART_NAME)]
    if info.get("no_second"):
        parts.append((tr("no %s") % part_text(model[2:4]), ui.PART_WARN))
    if info.get("second_stays"):
        parts.append((tr("game's %s stays") % part_text(model[2:4]), ui.PART_WARN))
    if info.get("colors"):
        parts.append((tr("colors may break"), ui.PART_WARN))
    if info.get("no_physics"):
        parts.append((tr("no physics"), ui.PART_WARN))
    if info.get("game_physics"):
        parts.append((tr("game physics differs"), ui.PART_WARN))
    if info.get("game_material"):
        parts.append((tr("game material differs"), ui.PART_WARN))
    if info.get("attach"):
        parts.append((tr("sits elsewhere"), ui.PART_WARN))
    if info.get("transforming"):
        parts.append((tr("transforming weapon"), ui.PART_WARN))
    if info.get("motion"):
        parts.append((tr("different motion"), ui.PART_WARN))
    if info.get("used"):
        parts.append((tr("in use: %s") % ", ".join(info["used"]), ui.PART_INFO))
    return parts


def target_text(model, names, info):
    """A line of the "New weapon" list: "Zoh Rafel (Zoh Shia Tree) · no physics · in use: Yamato"."""
    return ui.parts_text(target_parts(model, names, info))


def picked_warnings(name, model, names, info):
    """[(line, tooltip)] for a row (name, as shown) moving to the weapon model, of which info is known
    (weapon_move.target_info): what the list line says in a word, as a sentence with the reason under the mouse."""
    target = short_label(model, names)
    part = part_text(model[2:4])
    out = []

    def add(text, tip):
        out.append(("\u26a0 " + text, tip))
    if info.get("no_second"):
        add(tr("%s \u2192 %s: the weapon picked has no %s, so it does not show.") % (name, target, part),
            tr("The mod's files for it are kept aside and come back when the weapon is put back."))
    if info.get("second_stays"):
        add(tr("%s \u2192 %s: the %s of the weapon picked shows as it is.") % (name, target, part),
            tr("This mod has no model for it, so the game's own shows."))
    if info.get("colors"):
        add(tr("%s \u2192 %s: colors may break.") % (name, target),
            tr("The weapon picked is a Gogma Artian weapon. The game puts its own color materials on it."))
    if info.get("no_physics"):
        add(tr("%s \u2192 %s: physics may not work.") % (name, target),
            tr("The weapon picked does not read some of this mod's physics files."))
    if info.get("game_physics"):
        # seen in the game: Yamato's Sword and Shield moved from Rey Goecuiltus to Fornax Pyroblade, the cords went wrong
        add(tr("%s \u2192 %s: cord and chain physics may change.") % (name, target),
            tr("This mod has no physics file and moves with the game's physics of the original weapon. The game's "
               "physics of the weapon picked does not move some of this model's bones."))
    if info.get("game_material"):
        # seen in the game: Zoh Shia Longsword's mesh alone moved from Zoh Rafel to Hope Blade showed black
        add(tr("%s \u2192 %s: colors and textures may break.") % (name, target),
            tr("This mod has no material file and uses the game's material of the original weapon. The game's "
               "material of the weapon picked does not fit this model."))
    if info.get("attach"):
        # seen in the game: Zoh Shia Longsword's blade moved from Zoh Rafel to Hope Blade sank into the back
        add(tr("%s \u2192 %s: the weapon may sit out of place when put away.") % (name, target),
            tr("The original weapon and the weapon picked are set to sit at different places when put away."))
    if info.get("transforming"):
        add(tr("%s \u2192 %s: the shape may look off (transforming weapon).") % (name, target),
            tr("The weapon picked folds or opens with a motion of its own. A model not made for it may look off."))
    if info.get("motion"):
        # seen in the game by MHWmodfixer's author: an Artian Great Sword look moved from 00/0002 to 0007 kept its
        # glow on when sheathed
        add(tr("%s \u2192 %s: moving parts may not work.") % (name, target),
            tr("The original weapon has a motion of its own and the weapon picked does not use it. Shapes or lights "
               "that change when drawn may be lost or stay on."))
    return out


def listed(targets, search="", english=None, keep=None):
    """The lines of a "New weapon" list ([(model, text, ...)]) the search text finds: in the line as shown, in the weapon's
    English name (english: {model: name}) or in its model number, in any case. keep: a weapon that always stays (the
    one picked)."""
    needle = search.strip().lower()
    out = []
    for t in targets:
        if t[0] != keep and needle and needle not in t[1].lower() \
                and needle not in (english or {}).get(t[0], "").lower() and needle not in t[0].lower():
            continue
        out.append(t)
    return out


class WeaponMoveDialog(QtWidgets.QDialog):
    """names: core.weapon_display_names (or equip_display_names). others: {(model, WEAPON): [other enabled mods that
    change it]}. on_changed(): called after the mod's files changed. english: the names in English, which the search
    box finds too."""

    def __init__(self, organizer, name, path, parent=None, names=None, others=None, on_changed=None, english=None):
        super().__init__(parent)
        self._organizer = organizer
        self._name = name
        self._path = path
        self._names = names or {}
        self._english = english or {}
        self._others = others or {}
        self._on_changed = on_changed
        self._scan = None
        self._combos = {}               # (model, "") -> its "New weapon" list
        self._target_cache = {}
        self._html = {}                 # a list line's text -> its coloured parts as rich text (ui.PartsCombo)
        self._search_text = ""
        self._undo_rows = {}
        self._before = {}
        self._warnings = []             # [(line, tooltip)] fill() found; those of the weapons picked follow them
        self._warn_labels = []
        self.shown_warnings = []
        self.changed = False
        self.setWindowTitle(tr("Move weapon - %s") % name)

        self.search = QtWidgets.QLineEdit()         # narrows every row's "New weapon" list
        self.search.setPlaceholderText(tr("Search weapon"))
        self.search.setToolTip(tr("Search by name, English name or number."))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._on_search)
        self.table = QtWidgets.QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels([tr("Target options"), tr("Weapon"), tr("New weapon")])
        self._row_html = {}             # a row label's text -> its coloured parts as rich text
        ui.parts_column(self.table, 1, self._row_html)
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
        self.back_button = QtWidgets.QPushButton(tr("All back to the original weapon"))
        self.back_button.clicked.connect(self._back)
        self.close_button = QtWidgets.QPushButton(tr("Close"))
        self.close_button.clicked.connect(self.accept)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(self.apply_button)
        buttons.addWidget(self.back_button)
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(self.search)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.warn)
        lay.addLayout(buttons)
        self.resize(900, 400)
        self.fill()

    # ---- a "New weapon" list ----
    def _on_search(self, text):
        self._search_text = text if isinstance(text, str) else ""
        picked = self.choices()
        for line in self._scan.rows():
            if line.key in self._combos:
                self._fill_combo(self._combos[line.key], line, picked.get(line.key))
        self._update_buttons()

    def _targets(self, line):
        """[(model, text, info)] for a row: the weapons of its type it can move to (weapon_move.row_targets),
        with what is known about each (weapon_move.target_info)."""
        if line.key not in self._target_cache:
            out = []
            for model in weapon_move.row_targets(self._scan, line):
                info = weapon_move.target_info(self._scan, line, model, self._others)
                parts = target_parts(model, self._names, info)
                self._html[ui.parts_text(parts)] = ui.parts_html(parts)
                out.append((model, ui.parts_text(parts), info))
            self._target_cache[line.key] = out
        return self._target_cache[line.key]

    def _fill_combo(self, combo, line, picked=None):
        """Fill a row's list with the weapons the search text finds. picked: what to keep selected (it stays listed)."""
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(tr("None"), None)
        if line.key in self._undo_rows:
            combo.addItem(tr("Back to the original weapon: %s") % ", ".join(
                weapon_label(m, self._names) for m in self._before.get(line.key, ())), BACK)
        for t in listed(self._targets(line), self._search_text, self._english, None if picked == BACK else picked):
            combo.addItem(t[1], t[0])
        index = combo.findData(picked) if picked else 0
        combo.setCurrentIndex(index if index > 0 else 0)
        combo.blockSignals(False)

    # ---- the rows ----
    def fill(self):
        """Read the mod again and show its rows."""
        self._combos = {}
        self._target_cache = {}
        self._scan = weapon_move.scan(self._path)
        sc = self._scan
        rows = sc.rows()
        self.table.setRowCount(len(rows))
        try:
            self._before = armor_move.origins(weapon_move.history(self._path))
            self._undo_rows = weapon_move.row_undo(self._path)
        except Exception:
            log_exc("weapon move: history")
            self._before, self._undo_rows = {}, {}
        every = []
        if sc.managed:
            try:
                every = [o.folder for o in core.scan_installed(self._path) if o.kind == "option"]
            except Exception:
                log_exc("weapon move: options")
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
                elif col == 1:      # drawn in parts (ui.parts_column); the brush is for a draw that fails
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
                warnings.append(("\u26a0 %s: %s" % (weapon_label(line.model, self._names),
                                                    armor_move_ui.warning_text(armor_move_ui.IN_PAK)),
                                 armor_move_ui.warning_tip(armor_move_ui.IN_PAK)))
        self._warnings = warnings
        self._update_buttons()

    def _show_picked(self, picked):
        """The warnings of the mod, then those of the weapon picked for each row ({(model, ""): new model})."""
        warnings = list(self._warnings)
        for key in sorted(picked, key=str):
            line = self._scan.lines.get(key)
            info = dict((t[0], t[2]) for t in self._targets(line)).get(picked[key]) if line is not None else None
            if info:
                warnings += picked_warnings(weapon_label(key[0], self._names), picked[key], self._names, info)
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
            model = combo.currentData()
            if model:
                out[key] = model
        return out

    def _update_buttons(self, *_):
        picked = self.choices()
        self._show_picked(dict((k, v) for k, v in picked.items() if isinstance(v, str) and v != BACK))
        self.apply_button.setEnabled(bool(picked))
        try:
            undo = bool(weapon_move.history(self._path))
        except Exception:
            log_exc("weapon move: history")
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
                log_exc("weapon move: tell")

    def _do(self, what, fn):
        self._undone = False        # _apply's job put rows back before it stopped
        try:
            rep = self._wait(fn)
        except armor_move.InUse:
            log("weapon move:", what, self._name, "in use")
            QtWidgets.QMessageBox.warning(self, "Fluffylike",
                                          tr("The game is using the files. Close the game and try again."))
            self._after_stop()
            return
        except Exception:
            log_exc("weapon move: " + what)
            self._told()
            QtWidgets.QMessageBox.warning(self, "Fluffylike", tr("Something went wrong while changing options. "
                                                                 "Check fluffylike.log in the plugin folder."))
            self.fill()
            return
        log("weapon move:", what, self._name, rep)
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
            plans = weapon_move.plan(sc, moves)
            if not plans:
                return
            log("weapon move: apply", self._name, sorted(moves.items()), weapon_move.count(plans))
            self._do("apply", lambda: weapon_move.apply(path, sc, plans, work))
            return
        partners = sorted(set(p for k in backs for p in self._undo_rows.get(k, ())) - set(backs))
        if partners and not self._confirm(tr("%s will be put back too. Continue?") % ", ".join(
                weapon_label(k[0], self._names) for k in partners)):
            return
        for k in partners:
            moves.pop(k, None)
        log("weapon move: back", self._name, backs, "then", sorted(moves.items()))

        def job():
            rep = weapon_move.undo_lines(path, backs, work) or {"moved": 0, "deploy": None}
            self._undone = True
            if moves:
                sc = weapon_move.scan(path)
                plans = weapon_move.plan(sc, moves)
                if plans:
                    more = weapon_move.apply(path, sc, plans, work)
                    skipped = list(((rep.get("deploy") or {}).get("skipped") or [])) + \
                        list(((more.get("deploy") or {}).get("skipped") or []))
                    rep = {"moved": rep["moved"] + more["moved"], "stashed": more["stashed"],
                           "deploy": dict(more.get("deploy") or {}, skipped=skipped)}
            return rep

        self._do("apply", job)

    def _back(self):
        if not self._confirm(tr("All moved weapons go back to the original. Continue?")):
            return
        work = work_dir(self._organizer)
        self._do("undo", lambda: weapon_move.undo(self._path, work))
