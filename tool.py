# -*- coding: utf-8 -*-
"""After-install features: changing options (right-click menu), the preview tab, and mapping paks into pak_mods."""
import html
import os
import tempfile
import threading
import time

import mobase
from PyQt6 import QtCore, QtGui, QtWidgets

from . import armor_move, armor_move_ui, core, hair_move, hair_move_ui, i18n, ui, weapon_move, weapon_move_ui
from .common import (AUTHOR, GAME_NAME, MASTER_NAME, PLUGIN_DIR, VERSION, data_dir, set_data_dir, game_dir, is_wilds,
                     later, log, log_exc, mo2_ini, tell_changed, wilds_only)
from .i18n import tr
from .ui import ImageView, OptionsDialog, run_dialog, tell_skipped

Qt = QtCore.Qt
GAME_EXE = "MonsterHunterWilds.exe"
KEY_PREVIEW = "F3"              # opens the preview tab, and goes back to the tab before it


class _MenuWatcher(QtCore.QObject):
    """MO2 has no official way to add entries to the mod list menu, so the entry is attached when the menu shows."""

    def __init__(self, owner):
        super().__init__()
        self._owner = owner

    def eventFilter(self, obj, ev):
        try:
            kind = ev.type()
            if kind == QtCore.QEvent.Type.Show and isinstance(obj, QtWidgets.QMenu):
                self._owner.on_menu_show(obj)
            elif kind in WINDOW_EVENTS and obj is self._owner._main_window:
                window_event(obj, kind)
        except Exception:
            log_exc("menu filter")
        return False


# MO2 asks for the alerts in a thread of its own. Closed while that runs, MO2 takes apart what the check still reads and
# crashes (seen 2026-12-24), so the check stops as soon as the window begins to close.
WINDOW_EVENTS = (QtCore.QEvent.Type.Close, QtCore.QEvent.Type.Hide, QtCore.QEvent.Type.Show)
CLOSE_REFUSED_WAIT = 1000       # ms until a window that is still there counts as not closing
_closing = None                 # while MO2's window closes or is hidden: the id of its main thread


class MO2Closing(BaseException):
    """Ends an alert check. Not an Exception, so that the handlers inside the check let it through."""


def window_event(window, kind):
    """MO2's main window is closing, hidden or shown (told in the main thread)."""
    global _closing
    if kind == QtCore.QEvent.Type.Show:
        window_stays()
        return
    if kind == QtCore.QEvent.Type.Hide and window.isVisible():
        return                                  # only minimized
    _closing = threading.get_ident()
    log("window closing or hidden: alert checks stop")
    if kind == QtCore.QEvent.Type.Close:        # the user can still refuse, such as while a download runs
        later(CLOSE_REFUSED_WAIT, lambda: window_stays() if window.isVisible() else None)


def window_stays():
    """The window did not close, or is back: the alerts are checked again."""
    global _closing
    if _closing is not None:
        _closing = None
        pak_changed()


def stop_if_closing():
    """In the alert check's thread: end the check once MO2 closes. The main thread (starting the game) goes on."""
    if _closing is not None and threading.get_ident() != _closing:
        raise MO2Closing()


def until_closing(nothing):
    """For what MO2 asks of the alert plugin: `nothing` is answered when MO2 closes meanwhile."""
    def wrap(fn):
        def run(*args):
            try:
                stop_if_closing()
                return fn(*args)
            except MO2Closing:
                log("alert check stopped: MO2 is closing")
                return nothing()
        return run
    return wrap


LIST_BUSY_WAIT = 0.3        # seconds until MO2's mod list is read again (active_mod_paths)


SELECT_WAIT, SELECT_WAIT_RUN = 10, 60      # ms from selecting a mod to showing it: usually / in a run of selections
SELECT_RUN = 0.2                           # s: selections closer together than this are a run


def active_mod_paths(organizer):
    """Folders of the active mods, lowest priority first. While MO2 reads its mods anew, its list can fail with
    "invalid mod index" (seen 2026-12-24): then it is read once more after a moment."""
    return _read_mod_paths(organizer, False)


def every_mod_path(organizer):
    """active_mod_paths with the mods that are turned off too (not MO2's backups)."""
    return _read_mod_paths(organizer, True)


def _read_mod_paths(organizer, every):
    try:
        return _mod_paths(organizer, every)
    except RuntimeError as e:
        log("mod list busy, read again:", e)
        time.sleep(LIST_BUSY_WAIT)
        return _mod_paths(organizer, every)


def _mod_paths(organizer, every):
    ml = organizer.modList()
    out = []
    for name in ml.allModsByProfilePriority():
        stop_if_closing()
        if not every and not (ml.state(name) & mobase.ModState.ACTIVE):
            continue
        mod = ml.getMod(name)
        if mod is None or mod.isSeparator() or mod.isForeign() or mod.isOverwrite():
            continue
        if every and mod.isBackup():
            continue
        out.append(mod.absolutePath())
    return out


def equip_check_on(organizer):
    """Whether the armors and weapons mods change are checked (setting equip_check): the overlap alerts and the
    armor/weapon lines of the Preview tab and the option window. Off, no folder or pak is read for them."""
    try:
        return bool(organizer.pluginSetting(MASTER_NAME, "equip_check"))
    except Exception:
        return True


EQUIP_LANGUAGES = ("en", "ja", "ko", "zh_CN", "zh_TW", "fr", "it", "de", "es", "ru", "pl", "pt_BR", "ar", "th",
                   "es_419")   # the languages of armor_names.json and weapon_names.json


def equip_names_language(organizer):
    """Language of armor and weapon names (setting equip_names_language): one of EQUIP_LANGUAGES, matched like the
    plugin's language ('pl_PL' -> 'pl'). auto, empty or unknown: the plugin's language."""
    try:
        choice = str(organizer.pluginSetting(MASTER_NAME, "equip_names_language") or "").strip().replace("-", "_")
    except Exception:
        choice = ""
    codes = dict((c.lower(), c) for c in EQUIP_LANGUAGES)
    if choice and choice.lower() != "auto":
        for c in (choice.lower(), choice.split("_")[0].lower()):
            if c in codes:
                return codes[c]
    return i18n.language()


def armor_status(organizer):
    """({(armor, body): [enabled mods that change it]} for armors two or more change on the same body,
    {armor: name}). Loose files only. Weapons too: ((model, core.WEAPON), [mods]).
    Names: the plugin's tables (armor_names.json, weapon_names.json), then Mangie's armor list if a mod keeps it.
    Nothing when equip_check is off."""
    if not equip_check_on(organizer):
        return {}, {}
    paths = active_mod_paths(organizer)
    found = core.armor_overlaps({os.path.basename(p): p for p in paths})
    if not found:
        return found, {}
    return found, core.equip_display_names(equip_names_language(organizer), core.armor_list_names(paths),
                                           ui.hair_texts())


def armor_others(organizer, exclude):
    """{(armor, body): [enabled mods that change it]}, the mod named exclude left out (the one whose options are
    being chosen, or the installed mod an archive replaces). For the armor line of the options window."""
    out = {}
    for path in active_mod_paths(organizer):
        name = os.path.basename(path)
        if exclude and name.lower() == exclude.lower():
            continue
        for spot in core.equip_spots(path):
            out.setdefault(spot, []).append(name)
    return out


def armor_info(organizer, exclude):
    """(names, others) for the options window's armor line (see OptionsDialog); None if it cannot be read, or when
    equip_check is off (then the line is not shown)."""
    if not equip_check_on(organizer):
        return None
    try:
        started = time.monotonic()
        paths = active_mod_paths(organizer)
        info = (core.equip_display_names(equip_names_language(organizer), core.armor_list_names(paths),
                                         ui.hair_texts()),
                armor_others(organizer, exclude))
        log("armor line: other mods' armors", len(info[1]), "%.3fs" % (time.monotonic() - started))
        return info
    except Exception:
        log_exc("armor info")
        return None


def armor_can_move(mod, seen=None):
    """Whether "Move armor" is offered for a mod of the mod list (armor_move.can_move: it has armor files the game
    uses and is not Mangie's Essentials). Reads file paths only, and remembers it (core.remembered)."""
    try:
        if mod is None or mod.isSeparator() or mod.isForeign() or mod.isOverwrite():
            return False
        path = mod.absolutePath()
        return core.remembered(path, "armor", lambda: armor_move.can_move(path, seen=seen))
    except Exception:
        log_exc("armor can move")
        return False


def weapon_can_move(mod, seen=None):
    """Whether "Move weapon" is offered for a mod of the mod list (weapon_move.can_move: it has files in a weapon's
    model or prefab folder). Reads file paths only, and remembers it."""
    try:
        if mod is None or mod.isSeparator() or mod.isForeign() or mod.isOverwrite():
            return False
        path = mod.absolutePath()
        return core.remembered(path, "weapon", lambda: weapon_move.can_move(path, seen=seen))
    except Exception:
        log_exc("weapon can move")
        return False


def hair_can_move(mod, seen=None):
    """Whether "Move hairstyle" is offered for a mod of the mod list (hair_move.can_move: it has a hair model or
    prefab of the character editor's hairstyles). Reads file paths only, and remembers it."""
    try:
        if mod is None or mod.isSeparator() or mod.isForeign() or mod.isOverwrite():
            return False
        path = mod.absolutePath()
        return core.remembered(path, "hair", lambda: hair_move.can_move(path, seen=seen))
    except Exception:
        log_exc("hair can move")
        return False


def remember_mod(path):
    """Have everything the preview tab, the menu and the overlap alert ask about an option mod's files remembered now
    (core.remembered): right after an installation, where it is not noticed, and not when the mod is first
    selected."""
    try:
        started = time.monotonic()
        core.scan_installed(path, top_only=True)
        core.installed_identity(path)
        core.equip_spots(path)
        core.weapon_shared_of_mod(path)
        core.outfits_of_mod(path)
        seen = {}               # the option folders are read once for the three
        for key, module in (("armor", armor_move), ("weapon", weapon_move), ("hair", hair_move)):
            core.remembered(path, key, lambda m=module: m.can_move(path, seen=seen))
        log("remembered", os.path.basename(path), "%.3fs" % (time.monotonic() - started))
    except Exception:
        log_exc("remember mod")


def armor_muted_path():
    return os.path.join(data_dir(), "armor_overlaps_ok.json")


def preview_overlaps(name, spots):
    """{(armor, body): [other enabled mods]} for the armors of this mod that the warning found shared (its result,
    kept until something changes). Empty when the mod is off or the warning plugin is not there."""
    if diagnose_instance is None:
        return {}
    found = diagnose_instance._armors()[0]
    out = {}
    for spot in spots:
        mods = found.get(spot) or []
        if name in mods:
            others = [m for m in mods if m != name]
            if others:
                out[spot] = others
    return out


def overlap_shown(organizer, spot, mods):
    """The one of these mods whose files of the gear the game uses over all the others' (core.overlap_winner), or None
    when that is not sure."""
    try:
        paths = active_mod_paths(organizer)             # from the lowest priority
        rank = {os.path.basename(p): (i, p) for i, p in enumerate(paths)}
        if any(m not in rank for m in mods):
            return None
        for m in mods:
            i, path = rank[m]
            if all(core.overlap_winner(path, rank[o][1], spot, rank[o][0] > i) is False for o in mods if o != m):
                return m
    except Exception:
        log_exc("overlap shown")
    return None


def armor_overlap_html(found, names, shown=None):
    """Each armor, weapon or hairstyle several enabled mods change, in bold with its mods below it, a line each; then
    what to do. shown: {(armor, body): the mod that shows in the game (overlap_shown)}, marked."""
    shown = shown or {}
    parts = []
    for spot in sorted(found):
        parts.append("<br>".join(["<b>%s</b>" % html.escape(core.spot_label(spot, names))]
                                 + ["\u2022 " + html.escape(tr("%s (shows in the game)") % mod if mod == shown.get(spot)
                                                         else mod) for mod in found[spot]]))
    parts.append(html.escape(tr("Only one of the overlapping mods shows in the game. Turn one off, or move it to "
                                "other gear.")) + "<br>"
                 + html.escape(tr("To hide this alert, click 'Turn off alert' in the Preview tab.")))
    return "<br><br>".join(parts)


def pak_plan(organizer, failed=None, numbered=None):
    """[(real pak path, name shown inside pak_mods)]. If a failed list is given, the mods left out as unreadable go
    there; if a numbered list is given, the mods with numbered paks (core.plan_pak_mappings)."""
    return core.plan_pak_mappings(active_mod_paths(organizer), failed, numbered)


def _read_pak_limit(organizer):
    """Before paks are counted: the game may have been updated while MO2 was open."""
    try:
        core.read_pak_limit(game_dir(organizer))
    except Exception:
        log_exc("pak limit")


def other_paks(organizer, name):
    """Paks the enabled mods other than this one send to pak_mods (name: the mod whose options are being chosen, or
    None). Its current paks are left out when it is enabled, since the chosen options replace them."""
    _read_pak_limit(organizer)
    n = len(pak_plan(organizer))
    ml = organizer.modList()
    own = None
    if name and ml.state(name) & mobase.ModState.ACTIVE:
        own = ml.getMod(name).absolutePath()
        n -= len(core.mod_paks(own))
    n += len(core.pak_mods_paks([p for p in active_mod_paths(organizer) if p != own]))
    return max(n, 0)


_pak_listeners = []        # functions to call when the set of paks changes (the warning plugin registers one)


def pak_changed():
    """Announce that the set of paks changed (options were changed). Called after the current work is done."""
    for fn in list(_pak_listeners):
        later(0, fn)


_game_icon = []        # [QPixmap or None] once read (game_icon)


def game_icon(organizer):
    """The game's own icon, read once from the user's game exe (core.exe_icon), shown for a mod without an image.
    None if it cannot be read (then only the text shows; no message)."""
    if not _game_icon:
        pix = None
        try:
            exe = os.path.join(game_dir(organizer), organizer.managedGame().binaryName().replace("/", "\\"))
            data = core.exe_icon(exe)
            if data:
                pix = QtGui.QPixmap()
                if not pix.loadFromData(data, "ICO") or pix.isNull():
                    pix = None
            log("game icon", exe, "|", "%dx%d" % (pix.width(), pix.height()) if pix is not None else "none")
        except Exception:
            log_exc("game icon")
            pix = None
        _game_icon.append(pix)
    return _game_icon[0]


def empty_image(organizer):
    """Fluffylike's own picture for a mod without an image (ui.empty_image_pixmap); the game icon if it cannot be
    read."""
    pix = ui.empty_image_pixmap()
    return pix if pix is not None else game_icon(organizer)


def pak_status(organizer, numbered=None):
    """(pak count, names of the mods left out as unreadable). The count includes the paks mods hold in pak_mods
    (core.pak_mods_paks). If a numbered list is given, what numbered_pak_mods returns is added to it."""
    _read_pak_limit(organizer)
    failed = []
    odd = []
    plan = pak_plan(organizer, failed, odd)
    if numbered is not None:
        numbered += [(os.path.basename(p.rstrip("\\/")), names) for p, names in odd]
    count = len(plan) + len(core.pak_mods_paks(active_mod_paths(organizer)))
    return count, [os.path.basename(p.rstrip("\\/")) for p, _why in failed]


# "Don't ask again" remembers the paks the user was told about (one string, names joined by '|'). The window shows
# again only when a pak appears that is not in that list.
SKIP_NUMBERED_KEY = "skip_numbered_paks"           # numbered paks in mods: "<mod>/<pak>"
SKIP_PAK_MODS_KEY = "skip_pak_mods_paks"           # paks in a mod's own pak_mods: "<mod>/<pak>"
SKIP_GAME_PAKS_KEY = "skip_game_folder_paks"       # mod paks put straight into the game folder: "<pak>"
SKIP_RE_DATA_KEY = "skip_re_data_files"            # separate reframework\data: "<place>:" and "<place>:<file>"
SKIP_TOO_MANY_KEY = "skip_too_many_paks"           # pak count over the limit: the count the user was told about
SKIP_OTHERS_KEY = "skip_other_installers"          # plugins that do not work with Fluffylike: their file paths
PROMPT_HOOK = None      # set by the test harness: receives the window shown when the game starts and presses for it


def remembered(organizer, plugin, key):
    """Items stored by 'Don't ask again' (pak names, folder or file paths), lowercase."""
    try:
        value = organizer.persistent(plugin, key, "")
    except Exception:
        return set()
    return set(p for p in str(value or "").lower().split("|") if p)


def only_known(organizer, plugin, key, items):
    """Whether every one of items was already there when the user chose 'Don't ask again'."""
    known = remembered(organizer, plugin, key)
    return bool(known) and all(i.lower() in known for i in items)


def remember(organizer, plugin, key, items):
    """Store the items a 'Don't ask again' was chosen for, so the window stays away until a new one appears."""
    organizer.setPersistent(plugin, key, "|".join(sorted(set(i.lower() for i in items))), True)


def read_mo2_instance(organizer):
    """core.mo2_instance of the running instance, read from its ModOrganizer.ini. None if the file is not found."""
    base = organizer.basePath()
    ini = mo2_ini(organizer)
    if not ini:
        log("no ModOrganizer.ini for", base)
        return None
    with open(ini, encoding="utf-8", errors="replace") as f:
        return core.mo2_instance(base, f.read())


def ensure_forced_load(organizer, profile, ref_enabled=False):
    """Give the profile folder the force-load entry that starts REFramework, if it has none and an
    enabled mod holds dinput8.dll (ref_enabled: the caller knows one does). Works from the files only: when MO2
    starts it has not even chosen the game yet. Returns the profile folder written to, or None."""
    info = read_mo2_instance(organizer)
    if info is None or info["game"] != GAME_NAME:
        return None
    mods_dir, titles = info["mods"], info["titles"]
    game = None
    try:
        if organizer.managedGame() is not None:
            game = game_dir(organizer)
    except Exception:
        pass
    if not profile or not os.path.isdir(profile):
        log("forced load: profile not found", profile)
        return None
    if game and os.path.isfile(os.path.join(game, core.REF_DLL)):
        return None         # REFramework is in the real game folder: it loads by itself
    if not ref_enabled and not any(os.path.isfile(os.path.join(mods_dir, m, core.REF_DLL))
                                   for m in core.enabled_mods(profile)):
        return None
    entries = titles.get(GAME_EXE.lower())
    if not entries:
        log("forced load: no executable entry for", GAME_EXE)
        return None
    path = os.path.join(profile, "settings.ini")
    try:
        with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
            text = f.read()
    except FileNotFoundError:
        text = ""
    except OSError as e:
        # held by another program or no access: writing now would wipe the profile's other settings
        log("forced load: could not read", path, "-", e)
        return None
    # every entry that runs the game; an entry that already has one (on or off) is the user's choice and left alone
    added = [t for t in entries if not core.has_forced_load(text, t)]
    if not added:
        return None
    for title in added:
        text = core.add_forced_load(text, title, GAME_EXE)
    tmp = path + ".fluffylike.tmp"
    with open(tmp, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(text)
    os.replace(tmp, path)       # whole file or nothing, never cut short
    log("forced load: added", GAME_EXE, "->", core.REF_DLL, "for", added, "in", path)
    return os.path.normcase(os.path.normpath(profile))


def ensure_forced_load_all(organizer):
    """When MO2 starts, before it opens a profile: give every profile the force-load entry (each one only if it has
    none and REFramework is enabled in it). The profile MO2 will open is not known for sure: a shortcut can name one
    (-p) other than the last selected, and the user can switch profiles later."""
    info = read_mo2_instance(organizer)
    if info is None:
        return
    profiles = info["profiles"]
    try:
        names = sorted(os.listdir(profiles))
    except OSError as e:
        log("forced load: no profiles folder", profiles, "-", e)
        return
    for n in names:
        p = os.path.join(profiles, n)
        if os.path.isdir(p):
            try:
                ensure_forced_load(organizer, p)
            except Exception:
                log_exc("forced load " + n)


def ref_dir(base):
    """Folder where REFramework's own settings are kept, shared by every profile."""
    return os.path.join(os.path.normpath(base), core.REF_DIR)


def natives_dir(base):
    """Folder where files made under natives while the game ran are kept, shared by every profile."""
    return os.path.join(os.path.normpath(base), core.NATIVES_DIR)


def log_natives(when, rep):
    if rep["moved"]:
        log(when + ": natives files moved from overwrite to", core.NATIVES_DIR, rep["moved"])
    if rep["left"]:
        log(when + ": natives files", rep["left"], "in overwrite are older than the kept ones; left as is")
    if rep["failed"]:
        log(when + ": natives files", rep["failed"], "could not be moved out of overwrite (in use?); left as is")


def log_ref_logs(when, rep):
    if rep["moved"]:
        log(when + ": ref logs moved from overwrite to", core.REF_DIR + "\\" + core.REF_LOGS_DIR, rep["moved"])
    if rep["left"]:
        log(when + ": ref logs", rep["left"], "in overwrite are older than the kept ones; left as is")
    if rep["failed"]:
        log(when + ": ref logs", rep["failed"], "could not be moved out of overwrite (the kept one is in use?); left as is")
    if rep["dirs"]:
        log(when + ": empty folders removed from overwrite", rep["dirs"])


def log_ref_gather(when, rep):
    if rep["moved"]:
        log(when + ": ref settings moved from overwrite to", core.REF_DIR, rep["moved"])
    if rep["left"]:
        log(when + ": ref settings", rep["left"], "in overwrite are older than the kept ones; left as is")
    if rep.get("previous"):
        log(when + ": ref settings replaced; the old ones saved in", core.REF_DIR + "\\" + core.REF_PREVIOUS_DIR,
            rep["previous"])


def game_folder_paks(organizer):
    """Mod paks put straight into the game folder (numbered names, not the game's own)."""
    return core.game_folder_mod_paks(game_dir(organizer))


def game_paks_text(game, names):
    """Explanation of the mod paks in the game folder (shared by the window and the warning)."""
    return (tr("There are %d mod paks put directly in the game folder (%s): %s\n\n"
               "The latest REFramework does not load paks with such names, so these mods do not work, and MO2 "
               "cannot turn them on or off. Delete them from the game folder and install the mods again with MO2. "
               "If you installed them with Fluffy Mod Manager, uninstall them there first.")
            % (len(names), game, ", ".join(names)))


def game_paks_short(names):
    """Short text of the game-folder pak window: what to do and which paks (the warning keeps the long text)."""
    return (tr("Mod paks put directly in the game folder are not applied to the game. Delete them from the game "
               "folder and install them again with MO2.\n\nPaks: %s") % ", ".join(names))


def numbered_pak_mods(organizer, inside=None, every=False):
    """Active mods that have paks with numbered names (re_chunk_000...patch_NNN.pak): [(mod name, [pak names])].
    If an inside list is given, the mods with paks in a pak_mods folder of their own are added to it the same way
    (from the same look into the mods). every: the mods that are turned off too (when MO2 starts; the time it took is
    logged, as the first look after the PC was turned on can be slower)."""
    out = []
    started = time.monotonic()
    paths = every_mod_path(organizer) if every else active_mod_paths(organizer)
    for path in paths:
        name = os.path.basename(path.rstrip("\\/"))
        if inside is None:
            names = core.numbered_paks(path)
        else:
            own = []
            names = core.look_paks(path, own)[1]
            if own:
                inside.append((name, own))
        if names:
            out.append((name, names))
    if every:
        log("startup: looked at", len(paths), "mods", "%.3fs" % (time.monotonic() - started))
    return out


def lift_pak_mods(organizer):
    """Move the paks of the mods, turned off ones too, out of their pak_mods folders. Returns the names of the mods
    changed."""
    mods = []
    for path in every_mod_path(organizer):
        own = []
        try:
            core.look_paks(path, own)
            if not own:
                continue
            done, failed = core.lift_pak_mods(path)
        except Exception:
            log_exc("lift pak_mods " + path)
            continue
        log("paks taken out of pak_mods in", path, done, "| not moved", failed)
        mods.append(os.path.basename(path.rstrip("\\/")))
    return mods


def strip_numbered_paks(organizer, every=False):
    """Rename the numbered paks of the active mods (every: the turned off ones too) to plain names. Returns the names of
    the mods changed and the count."""
    mods, count = [], 0
    for path in every_mod_path(organizer) if every else active_mod_paths(organizer):
        try:
            done = core.strip_numbered_paks(path)
        except Exception:
            log_exc("strip numbered " + path)
            continue
        if done:
            mods.append(os.path.basename(path.rstrip("\\/")))
            count += len(done)
            log("numbered paks renamed in", path, done)
    return mods, count


def numbered_text(found):
    """Explanation of the numbered paks (shared by the window and the warning)."""
    total = sum(len(names) for _mod, names in found)
    mods = ", ".join(tr("%s (%d)") % (mod, len(names)) for mod, names in found)
    return (tr("There are %d mod paks with a number in their name (e.g. %s).\n\n"
               "The latest REFramework does not load paks with such names. With the number taken out of the name, "
               "Fluffylike adds them to the game like any other pak (e.g. %s).\n\nMods: %s")
            % (total, found[0][1][0], core.plain_pak_name(found[0][1][0], set()), mods))


def numbered_short(found):
    """Short text of the numbered-pak window: what to do and which mods (the warning keeps the long text)."""
    mods = ", ".join(tr("%s (%d)") % (mod, len(names)) for mod, names in found)
    name = found[0][1][0].rsplit("\\", 1)[-1]          # without the option folder
    return (tr("Some mods have paks with numbered names.\nExample: %s\n\n"
               "Now: the latest REFramework does not load such names, so these paks are not applied to the game.\n"
               "After renaming: they get names like %s and follow the MO2 priority like other paks.\n\n"
               "Only the names change. The paks' contents and the enabled options stay as they are.\n\nMods: %s")
            % (name, core.plain_pak_name(name, set()), mods))


def re_data_paths(organizer):
    """(folder where REFramework data is gathered, shared by every profile; reframework\\data in the game folder)"""
    merged = os.path.join(os.path.normpath(organizer.basePath()), core.RE_DATA_DIR)
    game = game_dir(organizer)
    return merged, os.path.join(game, "reframework", "data")


def re_data_sources(organizer):
    """reframework\\data places outside the data folder: [(label, path)]. Files there may not be read by the game."""
    _merged, game_data = re_data_paths(organizer)
    overwrite = os.path.join(os.path.normpath(organizer.overwritePath()), "reframework", "data")
    return [(tr("game folder"), game_data), ("overwrite", overwrite)]


def count_files(path):
    return sum(len(files) for _root, _dirs, files in os.walk(path)) if os.path.isdir(path) else 0


def mapping_on(organizer):
    """Whether Fluffylike maps the mods' reframework\\data into the game (setting map_re_data). When it is off that
    is not mapped, so reframework\\data elsewhere is where the game really keeps it and must not be moved into the
    shared data folder."""
    try:
        return bool(organizer.pluginSetting(MASTER_NAME, "map_re_data"))
    except Exception:
        return True


def re_data_items(organizer):
    """What makes up the separate reframework\\data, for 'Don't ask again': each place that has files ("0:" game folder,
    "1:" overwrite) and each file in it ("0:<path inside>"). Empty when there is nothing separate."""
    items = []
    if not mapping_on(organizer):
        return items
    for i, (_label, src) in enumerate(re_data_sources(organizer)):
        if not count_files(src):
            continue        # an empty folder holds nothing to move: not worth a window
        items.append("%d:" % i)
        for root, _dirs, files in os.walk(src):
            for f in files:
                items.append("%d:%s" % (i, os.path.relpath(os.path.join(root, f), src).replace("\\", "/")))
    return items


def re_data_result_lines(rep):
    """Sentences saying how many data files were moved, left because of a name clash, and not moved."""
    lines = [tr("Moved %d files into the data folder.") % rep["moved"]]
    if rep["left"]:
        lines.append(tr("%d were left where they were because a file of the same name already exists.") % rep["left"])
    if rep["failed"]:
        lines.append(tr("%d could not be moved. Close the game and try again.") % rep["failed"])
    return lines


def show_re_data_result(parent, rep):
    """Window saying how many data files were moved (and how many were left because of a name clash)."""
    text = ("\n".join(re_data_result_lines(rep)) + "\n\n"
            + tr("You can open the data folder from Tools at the top of MO2 > %s.") % tr("Fluffylike: REFramework data folder"))
    QtWidgets.QMessageBox.information(parent, tr("Fluffylike: REFramework data"), text)


def re_data_short(organizer):
    """Short text of the reframework\\data window: what to do and where the files are (the warning keeps the long text)."""
    merged, _game_data = re_data_paths(organizer)
    found = [tr("%s (files: %d)") % (label, count_files(src))
             for label, src in re_data_sources(organizer) if count_files(src)]
    return (tr("Mod settings files (body slider presets and the like) are kept apart and may not be applied to "
               "the game. Move them into one place?\n\nLocation: %s\nMove to: %s") % (", ".join(found), merged))


def re_data_text(organizer):
    """Explanation of the separate reframework\\data (shared by the window and the warning). Rich text."""
    merged, _game_data = re_data_paths(organizer)
    found = [tr("%s (%s, files: %d)") % (label, src, count_files(src))
             for label, src in re_data_sources(organizer) if count_files(src)]
    return (tr("A reframework\\data folder exists separately in these places:<br>%s<br><br>"
               "REFramework only looks for files in the one place where this folder really exists. Split "
               "like this, the presets and settings files of mods (body sliders and the like) are not found "
               "and scripts may fail.<br><br>"
               "Press 'Fix' to move those files into the data folder shared by every profile (%s). "
               "A file whose name already exists there is not moved and stays where it is "
               "(sort those out yourself).")
            % ("<br>".join(found), merged))


def too_many_text(count):
    return (tr("The enabled mods have %d paks in total. In testing, only up to %d mod paks were loaded. "
               "Paks beyond that are not loaded (with older REFramework the game crashed during startup). "
               "The limit may differ between setups. Reduce the mods or options that contain paks.")
            % (count, core.pak_limit()))


def too_many_short(count):
    """Short text of the pak-limit window (the warning keeps the long text)."""
    return (tr("The enabled mods have %d paks, so paks beyond %d may not be applied to the game. "
               "Reduce the mods or options that contain paks.") % (count, core.pak_limit()))


def import_re_data(organizer):
    """Move the reframework\\data files of the game folder and overwrite into the data folder shared by every profile.

    A file whose name already exists in the data folder is not moved and stays. Returns {'moved', 'left', 'failed'}
    """
    merged, _game_data = re_data_paths(organizer)
    total = {"moved": 0, "left": 0, "failed": 0}
    for label, src in re_data_sources(organizer):
        if not os.path.isdir(src):
            continue
        rep = core.move_tree_no_overwrite(src, merged)
        log("import re data:", label, src, rep)
        total["moved"] += rep["moved"]
        total["left"] += rep["left"]
        total["failed"] += rep["failed"]
    return total


def empty_dir():
    """Empty folder mapped onto the pak_mods place first. Uses the first place where it can be made. None if none."""
    for base in (data_dir(), PLUGIN_DIR, os.path.join(tempfile.gettempdir(), "fluffylike_wilds")):
        path = os.path.normpath(os.path.join(base, "_empty_pak_mods"))
        try:
            os.makedirs(path, exist_ok=True)
            if not os.listdir(path):
                return path
        except OSError:
            continue
    return None


def has_choice(mod):
    """Whether the mod has options to change. One option is nothing to choose (same rule as the preview tab's button)."""
    return core.is_managed(mod.absolutePath()) and \
        sum(1 for o in core.scan_installed(mod.absolutePath(), top_only=True) if o.kind == "option") >= 2


SEPARATOR = "_separator"        # at the end of the name of a separator's folder in the mods folder


def shown_name(mod):
    """The name of a mod or separator as the mod list shows it."""
    name = mod.name()
    return name[:-len(SEPARATOR)] if mod.isSeparator() and name.endswith(SEPARATOR) else name


class PreviewTab(QtWidgets.QWidget):
    """Tab that shows the image and description of the mod selected in the mod list (next to Data, Saves, Downloads)."""

    def __init__(self, owner, parent):
        super().__init__(parent)
        self.setObjectName("fluffylikeWildsPreview")
        self._owner = owner
        self._mod_name = None
        self.image = ImageView(zoomable=False)      # next to the mod list, so it does not react to the wheel
        self.image.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.image.customContextMenuRequested.connect(self._image_menu)
        self._can_image = False                 # the image of the mod shown can be changed
        self.title = QtWidgets.QLabel()
        f = self.title.font()
        f.setBold(True)
        self.title.setFont(f)
        self.title.setWordWrap(True)
        self.desc = QtWidgets.QLabel()
        self.desc.setWordWrap(True)
        self.desc.setTextFormat(Qt.TextFormat.PlainText)
        self.desc.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.by = QtWidgets.QLabel()            # version and author, a little apart from the description
        self.by.setWordWrap(True)
        self.by.setTextFormat(Qt.TextFormat.RichText)
        self.by.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.button = QtWidgets.QPushButton(tr("Change options"))    # MO2's own button, as in the options window
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.setToolTip(ui.KEY_OPTIONS)
        self.button.clicked.connect(self._on_button)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(self.image, 1)
        lay.addWidget(self.title)
        self.paks = QtWidgets.QLabel()         # the paks that go to the game: their count, the names on hover
        self.added = QtWidgets.QLabel()        # options added from other files: one line, the names on hover
        self.gone = ui.faint_label(self)         # options deleted from this mod (right of the "+ Added" ones)
        text = QtWidgets.QVBoxLayout()
        text.setSpacing(0)
        text.addWidget(self.desc)
        text.addWidget(self.by)
        self.armor = ui.armor_label()           # the armors this mod's files change (blue)
        self.move_button = QtWidgets.QPushButton(tr("Move armor"))     # to the right of "Change options"
        self.move_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.move_button.clicked.connect(self._on_move_button)
        self.weapon_button = QtWidgets.QPushButton(tr("Move weapon"))     # to the right of "Move armor"
        self.weapon_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.weapon_button.clicked.connect(self._on_weapon_button)
        self.hair_button = QtWidgets.QPushButton(tr("Move hairstyle"))     # to the right of "Move weapon"
        self.hair_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hair_button.clicked.connect(self._on_hair_button)
        self.weapon = ui.armor_label()          # and the weapons
        self.hair = ui.armor_label()            # and the hairstyles
        self.outfit = ui.armor_label()          # and the characters' outfits
        # the other enabled mods that change the same armors: a line each (amber), with a button to turn its alert
        # off or on
        self.armor_warn = QtWidgets.QWidget()
        self._armor_rows = QtWidgets.QVBoxLayout(self.armor_warn)
        self._armor_rows.setContentsMargins(0, 2, 0, 2)
        self._armor_rows.setSpacing(2)
        self._armor_names = None                # (language, names): read again only when the language changes
        text.addWidget(self.armor)
        text.addWidget(self.weapon)
        text.addWidget(self.hair)
        text.addWidget(self.outfit)
        self.new_equipment = ui.new_equipment_label()
        text.addWidget(self.new_equipment)
        text.addWidget(self.armor_warn)
        counts = QtWidgets.QHBoxLayout()        # a hidden label takes no room, as with the buttons below
        counts.setSpacing(12)
        counts.addWidget(self.paks)
        counts.addWidget(self.added)
        counts.addWidget(self.gone)
        counts.addStretch(1)
        text.addLayout(counts)
        lay.addLayout(text)
        buttons = QtWidgets.QHBoxLayout()       # a hidden button takes no room: the other one sits at the left
        buttons.addWidget(self.button)
        buttons.addWidget(self.move_button)
        buttons.addWidget(self.weapon_button)
        buttons.addWidget(self.hair_button)
        buttons.addStretch(1)
        lay.addLayout(buttons)
        self.show_mod(None)

    def _on_button(self):
        if self._mod_name:
            self._owner._change_by_name(self._mod_name)

    def _image_menu(self, pos):
        if not self._mod_name or not self._can_image:
            return
        menu = QtWidgets.QMenu(self)
        change = menu.addAction(tr("Change image"))
        if menu.exec(self.image.viewport().mapToGlobal(pos)) is change:
            self._change_image(self._mod_name)

    def _change_image(self, name):
        """The window to choose the image of the preview tab, then put it into the mod (core.set_preview)."""
        try:
            mod = self._owner.mod_or_separator(name)
            if mod is None:
                return
            path = mod.absolutePath()
            info = core.mod_preview(path)
            # a separator is never updated, and REFramework is updated in place (refw.py): their image stays
            lost = not info["managed"] and not mod.isSeparator() and not os.path.isfile(os.path.join(path, core.REF_DLL))
            dlg = ui.ImageDialog(shown_name(mod), core.mod_images(path), info["image"], info["own_image"],
                                 core.preview_image(path) is not None or core.preview_hidden(path), self.window(),
                                 can_hide=info["managed"], lost=lost)
            ok = run_dialog(dlg)
            picked = dlg.picked() if ok else None
            dlg.stop()
            dlg.deleteLater()
            if picked is None:
                return
            core.set_preview(path, picked or None)
            log("preview image", name, "|", picked or "the mod's own")
            if self._mod_name == name:
                self.show_mod(mod, force=True)
        except Exception:
            log_exc("change image")
            QtWidgets.QMessageBox.warning(self.window(), "Fluffylike", tr(
                "The image could not be changed. Check fluffylike.log in the plugin folder."))

    def _on_move_button(self):
        if self._mod_name:
            self._owner._move_by_name(self._mod_name)

    def _on_weapon_button(self):
        if self._mod_name:
            self._owner._weapon_by_name(self._mod_name)

    def _on_hair_button(self):
        if self._mod_name:
            self._owner._hair_by_name(self._mod_name)

    def show_mod(self, mod, force=False):
        """Unless force is set, the same mod as the one shown is not read again (it walks the whole folder)."""
        if not force and mod is not None and mod.name() == self._mod_name:
            return
        self._mod_name = None
        self._can_image = False
        if mod is None:
            self.image.set_image(None, tr("Select a mod to see its image"), empty_icon=empty_image(self._owner._organizer))
            self.image.setToolTip("")
            self.title.setText("")
            self.desc.setText("")
            self.by.setVisible(False)
            self.paks.setVisible(False)
            self.added.setVisible(False)
            self.gone.setVisible(False)
            self.button.setVisible(False)
            self.armor.setVisible(False)
            self.move_button.setVisible(False)
            self.weapon_button.setVisible(False)
            self.hair_button.setVisible(False)
            self.weapon.setVisible(False)
            self.hair.setVisible(False)
            self.outfit.setVisible(False)
            self.new_equipment.setVisible(False)
            self.armor_warn.setVisible(False)
            return
        self._mod_name = mod.name()
        info = core.mod_preview(mod.absolutePath())
        chosen = not info["image"] and info["own_image"]        # the user chose to show none: no "No image" below
        self.image.set_image(info["image"], "" if chosen else None, empty_icon=empty_image(self._owner._organizer) if not info["image"] else None,
                             room=self.size())
        # the folder of a foreign mod is the game's
        self._can_image = not mod.isForeign() and not mod.isOverwrite() and core.can_set_preview(mod.absolutePath())
        self.image.setToolTip(tr("Right-click: change image") if self._can_image else "")
        self.title.setText(shown_name(mod))
        self.desc.setText(info["description"] or "")
        self.desc.setVisible(bool(info["description"]))
        by = ui.by_html(info["version"], info["author"])
        self.by.setText(by)
        self.by.setContentsMargins(0, 6 if info["description"] else 0, 0, 0)
        self.by.setVisible(bool(by))
        self._show_armors(mod)
        self._show_paks(mod, info)
        groups = core.added_names(mod.absolutePath()) if info["managed"] else []
        n = sum(len(names) for _s, names in groups)
        self.added.setText(tr("+ Added options: %d") % n if n else "")
        self.added.setToolTip(ui.added_tip(groups))
        self.added.setVisible(bool(n))
        ui.show_deleted(self.gone, core.deleted_options(mod.absolutePath()) if info["managed"] else [],
                        tr("− Deleted options: %d"))
        # the button is shown only for mods with options to choose
        self.button.setVisible(bool(info["managed"] and info["options"] > 1))

    def _show_paks(self, mod, info):
        """The paks the mod sends to the game when it is enabled (info: core.mod_preview of the mod)."""
        try:
            # the folder of a foreign mod is the game's
            paks, stored = ([], False) if mod.isForeign() or mod.isOverwrite() else \
                core.shown_paks(mod.absolutePath(), info["options"] > 1)
            ui.show_paks(self.paks, paks, stored)
        except Exception:
            log_exc("preview paks")
            self.paks.setVisible(False)

    def _clear_armor_rows(self):
        while self._armor_rows.count():
            row = self._armor_rows.takeAt(0).layout()
            while row is not None and row.count():
                w = row.takeAt(0).widget()
                if w is not None:
                    w.deleteLater()

    def _armor_alert(self, key, off):
        """Turn the alert of one overlap off or on, then let the warning count again and show the mod again."""
        try:
            path = armor_muted_path()
            muted = core.load_armor_muted(path)
            if off:
                muted.add(key)
            else:
                muted.discard(key)
            core.save_armor_muted(path, muted)
            log("armor alert", "off" if off else "on", key)
            pak_changed()                       # the warning plugin counts again
            name = self._mod_name
            mod = self._owner._organizer.modList().getMod(name) if name else None
            if mod is not None:
                self.show_mod(mod, force=True)
        except Exception:
            log_exc("armor alert link")

    def _show_armors(self, mod):
        """The armors the mod's loose files change (not for Mangie's Essentials: fixes for her outfits), its weapons,
        and the other enabled mods that change the same ones (also for the Essentials)."""
        self.armor.setVisible(False)
        self.move_button.setVisible(False)
        self.weapon_button.setVisible(False)
        self.hair_button.setVisible(False)
        self.weapon.setVisible(False)
        self.hair.setVisible(False)
        self.outfit.setVisible(False)
        self.new_equipment.setVisible(False)
        self.armor_warn.setVisible(False)
        self._clear_armor_rows()
        try:
            # "Move armor", "Move weapon", "Move hairstyle": for the mods the right-click menu offers them for, also with
            # equip_check off
            seen = {}           # when they are not remembered yet: the option folders are read once for the three
            self.move_button.setVisible(armor_can_move(mod, seen))
            self.weapon_button.setVisible(weapon_can_move(mod, seen))
            self.hair_button.setVisible(hair_can_move(mod, seen))
            if not equip_check_on(self._owner._organizer):
                return
            path = mod.absolutePath()
            spots = core.equip_spots(path)
            shared = core.weapon_shared_of_mod(path)
            outfits = set() if core.is_essentials(path) else core.outfits_of_mod(path)
            if not spots and not shared and not outfits:
                return
            organizer = self._owner._organizer
            lang = equip_names_language(organizer)
            if self._armor_names is None or self._armor_names[0] != lang:
                self._armor_names = (lang, core.equip_display_names(
                    lang, core.armor_list_names(active_mod_paths(organizer)), ui.hair_texts()))
            names = self._armor_names[1]
            if not core.is_essentials(path):
                armors = {s for s in spots if core.is_armor(s)}
                try:                    # moved by "Move armor" or the Mangie mod tools: its own colour, what it was in the hover text
                    before = core.armor_originals(path, armors)
                except Exception:
                    log_exc("preview armors: originals")
                    before = {}
                ui.show_armors(self.armor, armors, names, {}, before=before)
            weapons = {s for s in spots if core.is_weapon(s)}
            try:                        # moved by "Move weapon": in its own colour, what it was in the hover text
                weapon_before = core.armor_originals(path, weapons) if weapons else {}
            except Exception:
                log_exc("preview weapons: originals")
                weapon_before = {}
            ui.show_armors(self.weapon, weapons, names, {}, weapons=True, shared=shared, before=weapon_before)
            hairs = {s for s in spots if core.is_hair(s)}
            try:                        # moved by "Move hairstyle": its own colour, the number it was in the hover text
                hair_before = core.armor_originals(path, hairs) if hairs else {}
            except Exception:
                log_exc("preview hairstyles: originals")
                hair_before = {}
            ui.show_armors(self.hair, hairs, names, {}, before=hair_before, hairs=True)
            ui.show_outfits(self.outfit, outfits, names)
            shown = [s for s in spots if not core.is_armor(s)] if core.is_essentials(path) else spots
            self.new_equipment.setVisible(ui.tell_new_equipment(mod.name(), shown, names))
            over = preview_overlaps(mod.name(), spots)
            if over:
                found = diagnose_instance._armors()[0]
                muted = core.load_armor_muted(armor_muted_path())
                for a, b in sorted(over):
                    key = core.armor_muted_key((a, b), found[(a, b)])
                    text = "\u26a0 %s: %s" % (core.spot_label((a, b), names), ", ".join(over[(a, b)]))
                    off = key in muted
                    row = QtWidgets.QHBoxLayout()
                    # one line, the button right after it (a wrapping label is squeezed narrow next to a button)
                    label = QtWidgets.QLabel(text)       # turned off: grey, with "Turn on alert"
                    label.setStyleSheet("QLabel { color: %s; }" % (ui.ARMOR_GREY if off else ui.NOTE_WARN))
                    label.setToolTip(tr("Only one of the overlapping mods shows in the game. Turn one off, or "
                                        "move it to other gear."))
                    button = QtWidgets.QPushButton(tr("Turn on alert") if off else tr("Turn off alert"))
                    button.setToolTip(tr("Puts this overlap back in the MO2 notifications.") if off else tr(
                        "If you overlapped them on purpose, click this. The MO2 notifications leave this overlap "
                        "out."))
                    button.clicked.connect(lambda _c=False, k=key, o=off: self._armor_alert(k, not o))
                    row.addWidget(label, 0)
                    row.addSpacing(12)              # a little room between the line and its button
                    row.addWidget(button, 0)
                    row.addStretch(1)               # the button right after its line, not at the far edge
                    self._armor_rows.addLayout(row)
                self.armor_warn.setVisible(True)
        except Exception:
            log_exc("preview armors")


tool_instance = None      # the tool, so the installer can select a mod in the mod list (select_mod)


class FluffylikeTool(mobase.IPluginFileMapper):
    """The center of the plugin. Not an IPluginTool: it would only put an item in MO2's tools menu."""

    def __init__(self):
        super().__init__()
        self._organizer = None
        self._main_window = None
        self._mod_list = None
        self._storage_moved = ([], [])          # (moved, failed) when MO2 started: told once the window is up
        self._preview = None
        self._tabs = None
        self._tab_before = None         # the last open tab other than the preview tab (KEY_PREVIEW goes back to it)
        self._preview_stale = False     # the selection or the mods changed while another tab was open
        self._watcher = _MenuWatcher(self)
        self._restart_needed = set()      # profiles given the force-load entry after MO2 had opened them
        # only one refresh is ever scheduled: however many signals arrive, it runs once, 0.3 s after the last one
        self._refresh_timer = QtCore.QTimer()
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(300)
        self._refresh_timer.timeout.connect(self._refresh)
        # a selected mod is shown a moment later, so that MO2 paints the selected row first
        self._select_timer = QtCore.QTimer()
        self._select_timer.setSingleShot(True)
        self._select_timer.timeout.connect(self._show_selected)
        self._selected_at = 0.0

    # ---- IPlugin ----
    def init(self, organizer):
        global tool_instance
        tool_instance = self
        self._organizer = organizer
        i18n.init(organizer)
        ui.set_store(organizer, self.name())
        set_data_dir(organizer)
        self._move_old_storage()
        self._forced_load("start")
        self._ref_settings_at_start()
        organizer.onUserInterfaceInitialized(self._ui_ready)
        organizer.modList().onModStateChanged(lambda _changes: self._refresh_later())
        organizer.modList().onModInstalled(lambda _mod: self._refresh_later())
        organizer.modList().onModRemoved(lambda _name: self._refresh_later())
        organizer.modList().onModMoved(lambda _mod, _old, _new: self._refresh_later())
        organizer.onAboutToRun(self._about_to_run)
        organizer.onFinishedRun(self._finished_run)
        return True

    def _move_old_storage(self):
        """Storage folders in an old layout (mo2_options before 0.2.0, fo.mohidden/<tag>-NN before 0.3.0) are moved to
        fo.mohidden/<tag>/NNN, all mods at once. What was moved is told once the window is up (_tell_storage_moved)."""
        try:
            t = time.monotonic()
            moved, failed = core.move_old_storage(self._organizer.modsPath())
            self._storage_moved = (moved, failed)
            if moved or failed:
                log("storage folders renamed", len(moved), "failed", failed, "%.3fs" % (time.monotonic() - t))
        except Exception:
            log_exc("move old storage")

    def _about_to_run(self, app_path):
        """Just before the game starts: if there are numbered mod paks, ask whether to rename them; if there are mod
        paks in the game folder, tell about them. The run is stopped only when the user chose to open the game folder."""
        try:
            if not is_wilds(self._organizer):
                return True
            binary = self._organizer.managedGame().binaryName()
            if os.path.basename(str(app_path)).lower() != os.path.basename(binary).lower():
                return True
            if not self._tell_restart():
                return False        # MO2 has to be restarted first
            self._ask_numbered("about to run", tr("Rename and run (recommended)"), tr("Run as is"))
            if self._tell_game_paks("about to run", tr("Run as is")):
                return False        # the user is sorting out the game folder first
            self._ask_re_data("about to run", tr("Fix and run"), tr("Run as is"))
            if not self._tell_too_many():
                return False        # the user chose not to run
        except Exception:
            log_exc("about to run")
        return True

    def _finished_run(self, app_path, exit_code):
        """After a run: move the crash dump REFramework may have written to overwrite (it is not mapped) and any log
        that got there, to fluffylike_ref\\logs, and the files made under natives to fluffylike_natives."""
        log("finished run:", app_path, "exit", exit_code)     # always: shows whether MO2 sent the signal
        try:
            if not is_wilds(self._organizer):
                return
            overwrite = os.path.normpath(self._organizer.overwritePath())
            if self._organizer.pluginSetting(self.name(), "map_re_data"):
                log_natives("after run", core.gather_natives(overwrite, natives_dir(self._organizer.basePath())))
            if self._organizer.pluginSetting(self.name(), "map_ref_settings"):
                log_ref_logs("after run", core.gather_ref_logs(overwrite, ref_dir(self._organizer.basePath())))
        except Exception:
            log_exc("finished run")

    def _forced_load(self, when):
        """Add the REFramework force-load entry if it is missing. If MO2 already had the profile open, it will not
        see the entry until it is started again: such profiles are remembered."""
        try:
            opened = self._organizer.profile() is not None
            log(when + ": profile open", opened)
            if not opened:
                ensure_forced_load_all(self._organizer)
                return
            written = ensure_forced_load(self._organizer, self._organizer.profilePath())
            if written:
                self._restart_needed.add(written)
        except Exception:
            log_exc("forced load")

    def _ref_settings_at_start(self):
        """When MO2 starts: move REFramework's own settings and the natives files left in overwrite to where they are kept.
        Read from the files: no profile is open."""
        try:
            on = self._organizer.pluginSetting(self.name(), "map_ref_settings")
            log("start: Fluffylike", ".".join(map(str, VERSION)),
                "map_paks", repr(self._organizer.pluginSetting(self.name(), "map_paks")),
                "map_re_data", repr(self._organizer.pluginSetting(self.name(), "map_re_data")),
                "map_ref_settings", repr(on))      # read in init(): shows whether MO2 has the settings loaded yet
            info = read_mo2_instance(self._organizer)
            if info is None or info["game"] != GAME_NAME:
                return
            if self._organizer.pluginSetting(self.name(), "map_re_data"):
                log_natives("start", core.gather_natives(info["overwrite"], natives_dir(self._organizer.basePath())))
            if on:
                # settings REFramework left in overwrite last time (first run, or the game outlived MO2)
                log_ref_gather("start", core.gather_ref_settings(info["overwrite"],
                                                                 ref_dir(self._organizer.basePath())))
                log_ref_logs("start", core.gather_ref_logs(info["overwrite"], ref_dir(self._organizer.basePath())))
        except Exception:
            log_exc("ref settings at start")

    def forced_load_now(self, when):
        """After REFramework was installed while MO2 runs: add the force-load entry if missing. True when it was
        added (MO2 reads it only when it starts again)."""
        try:
            written = ensure_forced_load(self._organizer, self._organizer.profilePath(), ref_enabled=True)
            log(when + ": forced load added", bool(written))
            if written:
                self._restart_needed.add(written)
            return bool(written)
        except Exception:
            log_exc("forced load now")
            return False

    def _tell_restart(self):
        """Just before the game starts: if MO2 has not read the force-load entry yet, say that REFramework will not
        start until MO2 is restarted. Returns False when the user chose not to run."""
        self._forced_load("about to run")
        cur = os.path.normcase(os.path.normpath(self._organizer.profilePath()))
        if cur not in self._restart_needed:
            return True
        box = QtWidgets.QMessageBox(self._main_window)
        box.setIcon(QtWidgets.QMessageBox.Icon.Warning)
        box.setWindowTitle(tr("Fluffylike: REFramework"))
        box.setText(tr("Close and reopen MO2 to use REFramework."))
        run = box.addButton(tr("Run as is"), QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        stop = box.addButton(tr("Don't run"), QtWidgets.QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(stop)
        if PROMPT_HOOK is not None:
            QtCore.QTimer.singleShot(600, lambda: PROMPT_HOOK(box))
        box.exec()
        go = box.clickedButton() is run
        box.deleteLater()
        log("about to run: restart needed for forced load, run", go)
        return go

    def _startup_check(self):
        """Right after MO2 starts: if there are numbered mod paks, ask whether to rename them; if mods keep paks in a
        pak_mods folder of their own, whether to move them out. The mods turned off count too: turned on later, they
        would stay as they are until the next start."""
        try:
            self._tell_storage_moved()
            inside = []
            numbered = numbered_pak_mods(self._organizer, inside, every=True)
            tell_changed(self._organizer, self._ask_numbered("startup", tr("Rename (recommended)"), tr("Leave as is"), numbered))
            tell_changed(self._organizer, self._ask_pak_mods(inside))
            self._tell_game_paks("startup", tr("Leave as is"))
            self._ask_re_data("startup", tr("Fix"), tr("Leave as is"))
            self._tell_other_installers("startup")
        except Exception:
            log_exc("startup check")

    def _tell_storage_moved(self):
        """Once after MO2 started: say how many mods had their storage folders moved to the new layout, and which
        could not be (they keep working in the old layout and are tried again next time)."""
        moved, failed = self._storage_moved
        self._storage_moved = ([], [])
        if not moved and not failed:
            return
        text = tr("Changed the option storage folders to the new layout (%d mods).") % len(moved)
        if failed:
            text += "\n\n" + tr("Not changed: %s\nTried again the next time MO2 starts.") % ", ".join(failed)
            QtWidgets.QMessageBox.warning(self._main_window, "Fluffylike", text)
        else:
            QtWidgets.QMessageBox.information(self._main_window, "Fluffylike", text)

    def _tell_other_installers(self, when):
        """If a plugin that does not work with Fluffylike is on (another installer of Fluffy layout mods, LootPaks),
        say so before anything is installed. Only the triangle warning told this before."""
        found = other_installers(self._organizer)
        paths = [path for _label, path in found]
        if not found or only_known(self._organizer, self.name(), SKIP_OTHERS_KEY, paths):
            return
        box = QtWidgets.QMessageBox(self._main_window)
        box.setIcon(QtWidgets.QMessageBox.Icon.Warning)
        box.setWindowTitle("Fluffylike")
        # the file names are shown on their own lines: the user looks for them in the folder opened from here
        extra = {path: plugin_translations(path) for _label, path in found}
        box.setText(tr("Plugins that do not work with Fluffylike: %s")
                    % "".join("\n\n%s%s\n(%s)\n→ %s" % (os.path.basename(path),
                                                          "".join("\n+ translations\\" + os.path.basename(q)
                                                                  for q in extra[path]), label, plugin_reason(path))
                              for label, path in found))
        delete_btn = box.addButton(tr("Delete (to Recycle Bin)"), QtWidgets.QMessageBox.ButtonRole.DestructiveRole)
        open_btn = box.addButton(tr("Open plugins folder"), QtWidgets.QMessageBox.ButtonRole.ActionRole)
        box.addButton(tr("OK"), QtWidgets.QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(delete_btn)
        again = QtWidgets.QCheckBox(tr("Don't ask again about this"))
        box.setCheckBox(again)
        if PROMPT_HOOK is not None:
            QtCore.QTimer.singleShot(600, lambda: PROMPT_HOOK(box))
        opened = False
        while True:
            box.exec()
            if box.clickedButton() is not open_btn:
                break
            # the window stays (shown again) so the file names can be read while deleting
            opened = True
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(os.path.dirname(PLUGIN_DIR)))
        delete = box.clickedButton() is delete_btn
        skip = again.isChecked()
        box.deleteLater()
        if skip:
            remember(self._organizer, self.name(), SKIP_OTHERS_KEY, paths)
        log(when + ": other installers", paths, "open folder", opened, "delete", delete, "skip next", skip)
        if delete:
            self._trash_plugins(paths + [q for p in paths for q in extra[p]])

    def _trash_plugins(self, paths):
        """Send the given plugin files and their translation files to the Recycle Bin (only when the user pressed
        the button). MO2 keeps a plugin it already loaded until it is restarted."""
        failed = []
        for path in paths:
            try:
                res = QtCore.QFile.moveToTrash(path)
                ok = res[0] if isinstance(res, tuple) else bool(res)
            except Exception:
                ok = False
            log("other installers: to Recycle Bin", path, ok)
            if not ok:
                failed.append(os.path.basename(path))
        if failed:
            text = tr("Could not delete: %s\nDelete it from the plugins folder yourself.") % ", ".join(failed)
            QtWidgets.QMessageBox.warning(self._main_window, "Fluffylike", text)
        else:
            QtWidgets.QMessageBox.information(self._main_window, "Fluffylike",
                                              tr("Moved to the Recycle Bin. Restart MO2."))

    def _warning_box(self, title, text, yes_text, no_text, again_text=None):
        """Warning window with two buttons and a 'Don't ask again' check (again_text, default 'Don't ask again about
        this'). Returns (box, yes button, check)."""
        box = QtWidgets.QMessageBox(self._main_window)
        box.setIcon(QtWidgets.QMessageBox.Icon.Warning)
        box.setWindowTitle(title)
        box.setText(text)
        yes = box.addButton(yes_text, QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        box.addButton(no_text, QtWidgets.QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(yes)
        again = QtWidgets.QCheckBox(again_text or tr("Don't ask again about this"))
        box.setCheckBox(again)
        box.rename_button = yes
        if PROMPT_HOOK is not None:
            QtCore.QTimer.singleShot(600, lambda: PROMPT_HOOK(box))
        box.exec()
        return box, yes, again

    def _ask_re_data(self, when, yes_text, no_text):
        """If reframework\\data exists separately, ask whether to move its files into the data folder."""
        items = re_data_items(self._organizer)
        if not items or only_known(self._organizer, self.name(), SKIP_RE_DATA_KEY, items):
            return
        box, yes, again = self._warning_box(tr("Fluffylike: REFramework data"), re_data_short(self._organizer),
                                          yes_text, no_text)
        do_fix = box.clickedButton() is yes
        skip = again.isChecked()
        box.deleteLater()
        if skip:
            remember(self._organizer, self.name(), SKIP_RE_DATA_KEY, items)
        log(when + ": separate re data", len(items), "fix", do_fix, "skip next", skip)
        if not do_fix:
            return
        rep = import_re_data(self._organizer)
        log(when + ": import re data", rep)
        pak_changed()       # lets the warning plugin look again
        show_re_data_result(self._main_window, rep)

    def _tell_too_many(self):
        """Just before the game starts: if more paks are enabled than are loaded, say so. Returns False when the
        user chose not to run. Asks again only when the count goes above the one the user was last told about."""
        count, _failed = pak_status(self._organizer)
        if count <= core.pak_limit():
            return True
        try:
            told = int(self._organizer.persistent(self.name(), SKIP_TOO_MANY_KEY, 0) or 0)
        except Exception:
            told = 0
        if count <= told:
            return True
        box, yes, again = self._warning_box(tr("Fluffylike: pak limit"), too_many_short(count),
                                          tr("Run as is"), tr("Don't run"))
        run = box.clickedButton() is yes
        skip = again.isChecked()
        box.deleteLater()
        if skip:
            self._organizer.setPersistent(self.name(), SKIP_TOO_MANY_KEY, count, True)
        log("about to run: paks", count, "run", run, "skip next", skip)
        return run

    def _tell_game_paks(self, when, no_text):
        """If mod paks were put straight into the game folder, tell about them in a window.
        Returns True when the user chose to open the game folder."""
        names = game_folder_paks(self._organizer)
        if not names or only_known(self._organizer, self.name(), SKIP_GAME_PAKS_KEY, names):
            return False
        game = game_dir(self._organizer)
        box, open_btn, again = self._warning_box(tr("Fluffylike: mod paks in the game folder"), game_paks_short(names),
                                                 tr("Open game folder"), no_text,
                                                 tr("Don't ask again about these paks"))
        do_open = box.clickedButton() is open_btn
        skip = again.isChecked()
        box.deleteLater()
        if skip:
            remember(self._organizer, self.name(), SKIP_GAME_PAKS_KEY, names)
        log(when + ": game folder paks", len(names), "open folder", do_open, "skip next", skip)
        if do_open:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(game))
        return do_open

    def _ask_pak_mods(self, found):
        """If mods keep paks in a pak_mods folder of their own (found: from numbered_pak_mods), ask in a window and move
        them out if told to. Asked only when MO2 starts: they are in the game either way. Returns the names of the mods
        changed."""
        if not found:
            return []
        items = ["%s/%s" % (mod, pak) for mod, paks in found for pak in paks]
        if only_known(self._organizer, self.name(), SKIP_PAK_MODS_KEY, items):
            return []
        mods = ", ".join(tr("%s (%d)") % (mod, len(paks)) for mod, paks in found)
        box, move, again = self._warning_box(
            tr("Fluffylike: paks in pak_mods folders"),
            tr("Some mods keep their paks in a pak_mods folder inside the mod.\n\n"
                  "Now: they load by file name, whatever the MO2 priority, so they can override mods with a higher "
                  "priority.\nAfter moving: they follow the MO2 priority like other paks.\n\n"
                  "The paks only change place inside the same mod. The enabled options stay as they are.\n\nMods: %s") % mods,
            tr("Move (recommended)"), tr("Leave as is"), tr("Don't ask again about these paks"))
        do_move = box.clickedButton() is move
        skip = again.isChecked()
        box.deleteLater()
        if skip:
            remember(self._organizer, self.name(), SKIP_PAK_MODS_KEY, items)
        log("startup: paks in pak_mods", len(items), "move", do_move, "skip next", skip)
        if not do_move:
            return []
        changed = lift_pak_mods(self._organizer)
        pak_changed()
        return changed

    def _ask_numbered(self, when, yes_text, no_text, found=None):
        """If there are numbered mod paks, ask in a window and rename them if told to. Returns the names of the mods renamed.
        found: numbered_pak_mods of every mod, if already looked up; without it only the active mods are asked about."""
        every = found is not None
        if found is None:
            found = numbered_pak_mods(self._organizer)
        if not found:
            return []
        items = ["%s/%s" % (mod, pak) for mod, paks in found for pak in paks]
        if only_known(self._organizer, self.name(), SKIP_NUMBERED_KEY, items):
            return []
        box, rename, again = self._warning_box(tr("Fluffylike: numbered pak names"), numbered_short(found),
                                               yes_text, no_text, tr("Don't ask again about these paks"))
        do_rename = box.clickedButton() is rename
        skip = again.isChecked()
        box.deleteLater()
        if skip:
            # with the ones known before: the window when the game starts does not know the mods turned off
            remember(self._organizer, self.name(), SKIP_NUMBERED_KEY,
                     items + list(remembered(self._organizer, self.name(), SKIP_NUMBERED_KEY)))
        log(when + ": numbered paks", sum(len(n) for _m, n in found), "rename", do_rename, "skip next", skip)
        if not do_rename:
            return []
        mods, _count = strip_numbered_paks(self._organizer, every)
        pak_changed()
        return mods

    def name(self):
        return MASTER_NAME

    def localizedName(self):
        return "Fluffylike"

    def author(self):
        return AUTHOR

    def description(self):
        return tr("Changes the options of Fluffy layout mods after installation, shows a mod preview tab, and makes "
                  "mod paks appear in the pak_mods folder when the game starts. Keeps REFramework mod data and "
                  "REFramework settings in folders shared by every profile, and adds REFramework to the forced load "
                  "list of the game's executable.")

    def version(self):
        return mobase.VersionInfo(*VERSION)

    def settings(self):
        return [
            # Setting descriptions are always English: MO2 reads them once while loading plugins, before init(),
            # when the language setting cannot be read yet (they showed in the system language whatever was chosen).
            mobase.PluginSetting(i18n.SETTING_KEY, "Language: auto (follows MO2) or one of: %s. Windows opened "
                                 "after the change use it; the tab title and menu names change after MO2 restarts."
                                 % ", ".join(i18n.available()), "auto"),
            mobase.PluginSetting("equip_names_language", "Language of armor and weapon names: auto (same as "
                                 "the plugin's language) or one of: %s. Windows opened after the change use it."
                                 % ", ".join(EQUIP_LANGUAGES), "auto"),
            mobase.PluginSetting("map_paks", "Make mod paks appear in the pak_mods folder", True),
            mobase.PluginSetting("map_re_data", "Gather the mods' reframework\\data files into one folder and make it "
                                 "appear as the game's reframework\\data. New files the game makes under natives are "
                                 "kept in fluffylike_natives instead of overwrite", True),
            mobase.PluginSetting("map_ref_settings", "Keep REFramework's own settings (menu key and so on) in "
                                 "fluffylike_ref, shared by every profile, and make them appear in the game folder. Its logs and crash "
                                 "dumps are kept in fluffylike_ref\\logs instead of overwrite",
                                 True),
            mobase.PluginSetting("equip_check", "Check which armor and weapons mods change: overlap alerts and the "
                                 "armor/weapon lines in the Preview tab and the option window", True),
            mobase.PluginSetting("hide_saves_tab", "Hide MO2's Saves tab (Wilds keeps its saves in Steam's folders). "
                                 "Changes after MO2 restarts", False),
        ]

    def requirements(self):
        return wilds_only()

    def _find_right_tabs(self, main_window):
        """The tab group that holds Data, Saves and Downloads. Found by walking up from the downloads tab (objectName downloadTab)."""
        for name in ("downloadTab", "dataTab", "savesTab"):
            w = main_window.findChild(QtWidgets.QWidget, name)
            while w is not None:
                if isinstance(w, QtWidgets.QTabWidget):
                    return w
                w = w.parentWidget()
        return None

    def _hide_saves_tab(self, main_window):
        """Setting hide_saves_tab: MO2 has none of its own for it. The tab stays in the group, only not shown."""
        try:
            if not self._organizer.pluginSetting(self.name(), "hide_saves_tab"):
                return
            index = self._tabs.indexOf(main_window.findChild(QtWidgets.QWidget, "savesTab"))
            if index < 0:
                log("saves tab not found: not hidden")
                return
            self._tabs.setTabVisible(index, False)
            log("saves tab hidden")
        except Exception:
            log_exc("hide saves tab")

    # ---- IPluginFileMapper ----
    def mappings(self):
        try:
            if not is_wilds(self._organizer):
                return []
            game = game_dir(self._organizer)
            on = lambda key: self._organizer.pluginSetting(self.name(), key)
            return ((self._pak_mappings(game) if on("map_paks") else [])
                    + (self._re_data_mappings(game) + self._natives_mappings(game) if on("map_re_data") else [])
                    + (self._ref_settings_mappings(game) if on("map_ref_settings") else []))
        except Exception:
            log_exc("mappings")
            return []

    def _pak_mappings(self, game):
        try:
            failed = []
            plan = pak_plan(self._organizer, failed)
            for path, why in failed:
                log("mappings: skipped mod", path, why)
            if not plan:
                return []
            dst = os.path.join(game, "pak_mods")
            # Files cannot be mapped into a folder that does not exist, so an empty folder is mapped there first
            empty = empty_dir()
            if empty is None:
                log("mappings: could not make an empty folder, paks not mapped")
                return []
            out = [mobase.Mapping(empty, dst, True, False)]
            for src, name in plan:
                out.append(mobase.Mapping(src, os.path.join(dst, name), False, False))
            log("mappings:", len(plan), "paks ->", dst, "| empty dir", empty)
            return out
        except Exception:
            log_exc("pak mappings")
            return []

    def _ref_settings_mappings(self, game):
        """REFramework's own settings (menu key and so on), kept in <base>\\fluffylike_ref and shared by every
        profile: gather them from overwrite first, then map them to the top of the game folder.

        Tested 2026-12-17: REFramework reads and saves a file mapped this way, and a mapped file is used even when
        overwrite holds a file of the same name. A file a mod or the real game folder already has is not mapped."""
        try:
            kept = ref_dir(self._organizer.basePath())
            log_ref_gather("mappings", core.gather_ref_settings(os.path.normpath(self._organizer.overwritePath()), kept))
            mods = active_mod_paths(self._organizer)
            out = []
            for n in core.REF_SETTINGS_FILES:
                src = os.path.join(kept, n)
                if not os.path.isfile(src):
                    continue
                if os.path.isfile(os.path.join(game, n)) or any(os.path.isfile(os.path.join(m, n)) for m in mods):
                    log("mappings: ref settings", n, "is in a mod or the game folder; the kept copy is not used")
                    continue
                out.append(mobase.Mapping(src, os.path.join(game, n), False, False))
            log("mappings: ref settings", [os.path.basename(m.source) for m in out])
            # REFramework's logs: kept in fluffylike_ref\\logs, written there through the mapping
            log_ref_logs("mappings", core.gather_ref_logs(os.path.normpath(self._organizer.overwritePath()), kept))
            logs = []
            for src in core.ref_log_placeholders(kept):
                n = os.path.basename(src)
                if os.path.isfile(os.path.join(game, n)) or any(os.path.isfile(os.path.join(m, n)) for m in mods):
                    log("mappings: ref log", n, "is in a mod or the game folder; not mapped")
                    continue
                logs.append(mobase.Mapping(src, os.path.join(game, n), False, False))
            log("mappings: ref logs", len(logs))
            return out + logs
        except Exception:
            log_exc("ref settings mappings")
            return []

    def _re_data_mappings(self, game):
        """Gather the reframework\\data files of the active mods into one folder and make it appear as the game's
        reframework\\data.

        REFramework's folder listing (fs.glob) only finds files in the one real location of the data folder
        (found by testing). Spread over the mods they are not found, so they are gathered in one place. Files
        the game creates also end up in that folder.
        """
        try:
            # in the instance's base folder: one per instance, shared by every profile (profiles are mostly used to
            # turn mods on and off, and the mods' settings should stay as they are)
            merged, dst = re_data_paths(self._organizer)
            rep = core.sync_re_data(active_mod_paths(self._organizer), merged)
            log("mappings: re data", rep, "->", dst, "| merged", merged)
            # a real data folder in the game folder, even an empty one, makes REFramework look for presets there only
            # (script mods then fail to start); one with files is reported instead (PROBLEM_GAME_RE_DATA)
            try:
                if core.remove_empty_tree(dst):
                    log("mappings: empty reframework\\data removed from the game folder")
            except OSError:
                log_exc("remove empty re data")
            if os.path.isdir(dst):
                log("mappings: reframework\\data really exists in the game folder; the gathered folder may be ignored")
            return [mobase.Mapping(merged, dst, True, True)]
        except Exception:
            log_exc("re data mappings")
            return []

    def _natives_mappings(self, game):
        """<base>\\fluffylike_natives, shared by every profile, mapped as the place for new files of the game's natives:
        what script mods make there while the game runs (skeletons of Unified Bone System) is written to it. Files that
        got to overwrite anyway are moved there first. What the game made goes before a mod's file of the same path, as
        in overwrite and in the reframework\\data folder."""
        try:
            kept = natives_dir(self._organizer.basePath())
            log_natives("mappings", core.gather_natives(os.path.normpath(self._organizer.overwritePath()), kept))
            os.makedirs(kept, exist_ok=True)
            rels = [os.path.relpath(os.path.join(root, n), kept) for root, _dirs, files in os.walk(kept) for n in files]
            mods = active_mod_paths(self._organizer)
            over = [r for r in rels if any(os.path.isfile(os.path.join(m, "natives", r)) for m in mods)]
            log("mappings: natives", len(rels), "files | merged", kept)
            if over:
                log("mappings: natives files in", core.NATIVES_DIR, "that hide a mod's file:", over)
            return [mobase.Mapping(kept, os.path.join(game, "natives"), True, True)]
        except Exception:
            log_exc("natives mappings")
            return []

    # ---- user interface ----
    def _ui_ready(self, main_window):
        try:
            self._main_window = main_window
            if not is_wilds(self._organizer):
                return
            self._mod_list = main_window.findChild(QtWidgets.QAbstractItemView, "modList")
            if self._mod_list is None:
                log("modList widget not found")
                return
            QtWidgets.QApplication.instance().installEventFilter(self._watcher)
            self._tabs = self._find_right_tabs(main_window)
            if self._tabs is None:
                log("right tab group not found: no preview tab")
            else:
                self._hide_saves_tab(main_window)
                self._preview = PreviewTab(self, self._tabs)
                self._tabs.addTab(self._preview, tr("Preview"))
                log("preview tab added at", self._tabs.indexOf(self._preview), "in", self._tabs.objectName())
                self._tabs.setTabToolTip(self._tabs.indexOf(self._preview), KEY_PREVIEW)
                self._tab_before = self._tabs.currentWidget()
                # MO2 restores the tab it was closed on, but this one did not exist yet then: remember it ourselves
                if ui.load_preview_tab():
                    self._tabs.setCurrentWidget(self._preview)
                self._tabs.currentChanged.connect(lambda _i: self._on_tab())
                ui.window_key(main_window, KEY_PREVIEW, self._toggle_preview)       # not in MO2's other windows
            ui.window_key(main_window, ui.KEY_OPTIONS, self._options_key)
            self._mod_list.selectionModel().currentChanged.connect(lambda cur, _prev: self._on_current(cur))
            self._mod_list.clicked.connect(self._on_current)
            self._on_current(self._mod_list.currentIndex())
            self._refresh_later()
            later(800, self._startup_check)      # ask once the window is fully up
        except Exception:
            log_exc("ui_ready")

    def _preview_open(self):
        """Whether the Preview tab is the open one. While it is not, no mod is read for it (0.6 s for a mod with many
        options, at every selection): _on_tab catches up."""
        if self._preview is None:
            return False
        if self._tabs.currentWidget() is self._preview:
            return True
        self._preview_stale = True
        return False

    def _on_tab(self):
        try:
            is_open = self._tabs.currentWidget() is self._preview
            if not is_open:
                self._tab_before = self._tabs.currentWidget()
            ui.save_preview_tab(is_open)
            if is_open and self._preview_stale:
                self._preview_stale = False
                self._preview.show_mod(self._previewed(), force=True)
        except Exception:
            log_exc("preview tab")

    def _toggle_preview(self):
        """KEY_PREVIEW: open the preview tab, or go back to the tab that was open before it."""
        try:
            if self._tabs.currentWidget() is not self._preview:
                self._tabs.setCurrentWidget(self._preview)
                return
            index = self._tabs.indexOf(self._tab_before) if self._tab_before is not None else -1
            if index >= 0 and self._tabs.isTabVisible(index):       # MO2 can hide a tab
                self._tabs.setCurrentIndex(index)
        except Exception:
            log_exc("preview key")

    def _options_key(self):
        """ui.KEY_OPTIONS: "Change options" for the mod selected in the list, also while the preview tab is closed."""
        try:
            mod = self.current_mod()
            if mod is not None and not mod.isSeparator() and has_choice(mod):
                self._change_by_name(mod.name())
        except Exception:
            log_exc("options key")

    def _on_current(self, _index):
        try:
            if self._preview_open():
                # one selection after another (an arrow key held down): only the one it stops at is read
                now = time.monotonic()
                self._select_timer.start(SELECT_WAIT if now - self._selected_at > SELECT_RUN else SELECT_WAIT_RUN)
                self._selected_at = now
        except Exception:
            log_exc("preview")

    def _show_selected(self):
        try:
            if tool_instance is self and self._preview_open():
                self._preview.show_mod(self._previewed())
        except Exception:
            log_exc("preview")

    def _refresh_later(self):
        self._refresh_timer.start()        # if already scheduled, the countdown starts over

    def _refresh(self):
        try:
            if tool_instance is not self:
                return              # the instance was switched meanwhile
            if not self._preview_open():
                return
            # the mod content may have changed, so read it again even if it is the same mod
            self._preview.show_mod(self._previewed(), force=True)
        except Exception:
            log_exc("refresh")

    def mod_at(self, index):
        """A row of the mod list -> IModInterface (None for separators and the like)."""
        if index is None or not index.isValid():
            return None
        name = index.sibling(index.row(), 0).data(Qt.ItemDataRole.DisplayRole)
        if not name:
            return None
        return self._organizer.modList().getMod(str(name))

    def mod_or_separator(self, name):
        """The mod of that name, else the separator the mod list shows under it (its folder is <name>_separator)."""
        mods = self._organizer.modList()
        mod = mods.getMod(name)
        if mod is None:
            mod = mods.getMod(name + SEPARATOR)
            if mod is not None and not mod.isSeparator():
                mod = None
        return mod

    def _previewed(self):
        """What the preview tab shows: current_mod, or the selected separator (it can have an image too)."""
        mod = self.current_mod()
        if mod is not None or self._mod_list is None:
            return mod
        index = self._mod_list.currentIndex()
        if not index.isValid():
            return None
        name = index.sibling(index.row(), 0).data(Qt.ItemDataRole.DisplayRole)
        return self.mod_or_separator(str(name)) if name else None

    def current_mod(self):
        if self._mod_list is None:
            return None
        return self.mod_at(self._mod_list.currentIndex())

    def select_mod(self, name):
        """Select the mod of that name in the mod list (after options were added to it from another archive)."""
        self._reselect(name)

    def _reselect(self, name):
        """Select the row of that name in the mod list again (left alone if it is already selected)."""
        try:
            view = self._mod_list
            if view is None:
                return
            cur = self.current_mod()
            selected = view.selectionModel().hasSelection()
            log("reselect", name, "| current", cur.name() if cur is not None else None, "| selected", selected)
            if cur is not None and cur.name() == name and selected:
                return
            model = view.model()
            hits = model.match(model.index(0, 0), Qt.ItemDataRole.DisplayRole, name, 1,
                               Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive)
            if hits:
                view.setCurrentIndex(hits[0])
                view.scrollTo(hits[0])
                cur = self.current_mod()
                log("reselect done | current", cur.name() if cur is not None else None,
                    "| selected", view.selectionModel().hasSelection())
        except Exception:
            log_exc("reselect")

    def _focus_list(self):
        """Give the keyboard back to the mod list after one of the mod's windows, so the arrow keys pick the next mod
        (the focus stayed on the button that opened the window). A text field being typed in keeps it."""
        try:
            if self._mod_list is not None and not isinstance(self._main_window.focusWidget(), QtWidgets.QLineEdit):
                self._mod_list.setFocus()
        except Exception:
            log_exc("focus list")

    def on_menu_show(self, menu):
        if menu.property("fluffylike_added"):
            return
        w = menu.parentWidget()
        while w is not None and w is not self._mod_list:
            w = w.parentWidget()
        if w is None:
            return
        # Only the outermost menu gets the entry. Submenus such as "Send to" and "Change Categories" also hang
        # directly off the mod list (found by testing), so the parent alone cannot tell them apart. If another
        # menu is already showing, this one is taken to be a submenu.
        for other in QtWidgets.QApplication.topLevelWidgets():
            if other is not menu and isinstance(other, QtWidgets.QMenu) and other.isVisible():
                return
        mod = self.current_mod()
        if mod is None:
            return
        seen = {}               # when not remembered yet: the option folders are read once for the three moves
        options = has_choice(mod)
        # "Move armor": armor mods only, also those Fluffylike did not install
        armor = armor_can_move(mod, seen)
        weapon = weapon_can_move(mod, seen)
        hair = hair_can_move(mod, seen)
        if not options and not armor and not weapon and not hair:
            return
        menu.setProperty("fluffylike_added", True)
        first = menu.actions()[0] if menu.actions() else None
        if options:
            act = QtGui.QAction(ui.with_keys(tr("Change options"), ui.KEY_OPTIONS), menu)
            act.triggered.connect(lambda _checked=False, name=mod.name(): self._change_by_name(name))
            menu.insertAction(first, act)
        if armor:
            act = QtGui.QAction(tr("Move armor"), menu)
            act.triggered.connect(lambda _checked=False, name=mod.name(): self._move_by_name(name))
            menu.insertAction(first, act)
        if weapon:
            act = QtGui.QAction(tr("Move weapon"), menu)
            act.triggered.connect(lambda _checked=False, name=mod.name(): self._weapon_by_name(name))
            menu.insertAction(first, act)
        if hair:
            act = QtGui.QAction(tr("Move hairstyle"), menu)
            act.triggered.connect(lambda _checked=False, name=mod.name(): self._hair_by_name(name))
            menu.insertAction(first, act)
        if first is not None:
            menu.insertSeparator(first)
        # its place was chosen before the entries made it longer: near the bottom the last entries would be cut off
        area = menu.screen().availableGeometry()
        y = max(area.top(), area.bottom() + 1 - menu.sizeHint().height())
        if menu.y() > y:
            menu.move(menu.x(), y)

    def _change_by_name(self, name):
        # open the window after the menu has closed
        later(0, lambda: self._change_now(name))

    def _change_now(self, name):
        mod = self._organizer.modList().getMod(name)
        if mod is not None:
            self.change_options(mod)

    # ---- changing options ----
    def change_options(self, mod):
        try:
            path = mod.absolutePath()
            if ui.tell_broken(self._main_window, path):
                return False
            if core.locked_files(path):
                # the running game holds deployed files: changing now would leave files behind
                QtWidgets.QMessageBox.warning(self._main_window, "Fluffylike", tr("A file of this mod is in use by another program (usually the game). Close it and try again."))
                return False
            options = core.scan_installed(path)
            name = mod.name()
            length, longest = core.longest_option_path(path, options)
            if length > core.MAX_PATH_CHARS:
                # Windows reports a too-long path as missing: old files would stay behind unlisted
                log("change options: path too long", length, longest)
                over = length - core.MAX_PATH_CHARS
                text = tr("Some file paths are too long for Windows (longest %d characters, limit %d).") % (
                    length, core.MAX_PATH_CHARS)
                if over < len(name.strip()):
                    text += "\n" + tr("Shorten the mod name by %d characters, or move MO2 to a shorter folder.") % over
                else:
                    text += "\n" + tr("Move MO2 to a shorter folder.")
                QtWidgets.QMessageBox.warning(self._main_window, "Fluffylike", text)
                return False
            state = core.load_state(path)
            dlg = OptionsDialog(name, options, state["enabled"], self._main_window,
                                other_paks=other_paks(self._organizer, name) + len(core.top_paks(path)), sources=core.option_sources(path),
                                mod_path=path, armors=armor_info(self._organizer, name))
            if self._preview is not None:       # the main window's keys do not work while this window is open
                ui.window_key(dlg, KEY_PREVIEW, self._toggle_preview)
            # take the values out first, then delete the window (otherwise it stays until MO2 closes)
            ok = run_dialog(dlg)
            later(0, self._focus_list)
            enabled = dlg.enabled() if ok else None
            order = dlg.order() if ok else None
            deleted = list(dlg.deleted)
            dlg.deleteLater()
            if deleted:
                # deleted at once from the right-click menu, whether or not the window was then cancelled
                log("options deleted", name, deleted)
            if not ok:
                if deleted:
                    tell_changed(self._organizer, [name])
                    self._refresh_later()
                return False
            try:
                if order is not None:
                    core.set_order(path, order)
                    log("options moved", name, order or "default order")
                rep = core.apply_options(path, enabled)
            except Exception:
                # part of the files changed (the state lists what is really there): MO2 still has to be told
                tell_changed(self._organizer, [name])
                raise
            log("options changed", name, enabled, "| loose files", rep,
                "| paks", len(core.mod_paks(path)), "(linked into pak_mods when the game starts)")
            tell_skipped(self._main_window, rep["skipped"])
            # MO2 may have rebuilt its list while the window was open, so the mod is looked up again by name
            tell_changed(self._organizer, [name])
            # rebuilding the list drops the selected row, so select it again by name
            later(200, lambda: (self._reselect(name), self._focus_list()))
            self._refresh_later()
            pak_changed()
            return True
        except Exception:
            log_exc("change_options")
            QtWidgets.QMessageBox.warning(self._main_window, "Fluffylike",
                                          tr("Something went wrong while changing options. "
                                             "Check fluffylike.log in the plugin folder."))
            return False

    # ---- moving armor ----
    def _move_by_name(self, name):
        # open the window after the menu has closed
        later(0, lambda: self._move_now(name))

    def _move_now(self, name):
        mod = self._organizer.modList().getMod(name)
        if mod is not None:
            self.move_armor(mod)

    def move_armor(self, mod):
        """The "Move armor" window of a mod. Each change tells MO2 and the warnings at once; closing the window
        shows the mod again in the preview tab (its armor line, the overlaps)."""
        try:
            path = mod.absolutePath()
            if ui.tell_broken(self._main_window, path):
                return False
            name = mod.name()
            paths = active_mod_paths(self._organizer)
            extra = core.armor_list_names(paths)
            names = core.armor_display_names(equip_names_language(self._organizer), extra)
            english = core.armor_display_names("en", extra)     # the search finds the English names too
            others = armor_others(self._organizer, name)

            def changed():
                # MO2 may have rebuilt its list meanwhile, so the mod is looked up again by name
                tell_changed(self._organizer, [name])
                pak_changed()               # the armor overlap warning looks again

            dlg = armor_move_ui.ArmorMoveDialog(self._organizer, name, path, self._main_window, names=names,
                                                others=others, on_changed=changed, plugin=self.name(),
                                                english=english)
            run_dialog(dlg)
            later(0, self._focus_list)
            done = dlg.changed
            dlg.deleteLater()
            if done:
                # rebuilding the list drops the selected row, so select it again by name
                later(200, lambda: (self._reselect(name), self._focus_list()))
                self._refresh_later()
            return done
        except Exception:
            log_exc("move_armor")
            QtWidgets.QMessageBox.warning(self._main_window, "Fluffylike",
                                          tr("Something went wrong while changing options. "
                                             "Check fluffylike.log in the plugin folder."))
            return False


    # ---- moving a weapon ----
    def _weapon_by_name(self, name):
        later(0, lambda: self._weapon_now(name))

    def _weapon_now(self, name):
        mod = self._organizer.modList().getMod(name)
        if mod is not None:
            self.move_weapon(mod)

    def move_weapon(self, mod):
        """The "Move weapon" window of a mod, like move_armor."""
        try:
            path = mod.absolutePath()
            if ui.tell_broken(self._main_window, path):
                return False
            name = mod.name()
            names = core.weapon_display_names(equip_names_language(self._organizer))
            english = core.weapon_display_names("en")       # the search finds the English names too
            others = armor_others(self._organizer, name)

            def changed():
                tell_changed(self._organizer, [name])
                pak_changed()

            dlg = weapon_move_ui.WeaponMoveDialog(self._organizer, name, path, self._main_window, names=names,
                                                  others=others, on_changed=changed, english=english)
            run_dialog(dlg)
            later(0, self._focus_list)
            done = dlg.changed
            dlg.deleteLater()
            if done:
                later(200, lambda: (self._reselect(name), self._focus_list()))
                self._refresh_later()
            return done
        except Exception:
            log_exc("move_weapon")
            QtWidgets.QMessageBox.warning(self._main_window, "Fluffylike",
                                          tr("Something went wrong while changing options. "
                                             "Check fluffylike.log in the plugin folder."))
            return False

    # ---- moving a hairstyle ----
    def _hair_by_name(self, name):
        later(0, lambda: self._hair_now(name))

    def _hair_now(self, name):
        mod = self._organizer.modList().getMod(name)
        if mod is not None:
            self.move_hair(mod)

    def move_hair(self, mod):
        """The "Move hairstyle" window of a mod, like move_armor."""
        try:
            path = mod.absolutePath()
            if ui.tell_broken(self._main_window, path):
                return False
            name = mod.name()
            names = core.equip_display_names(equip_names_language(self._organizer), None, ui.hair_texts())
            others = armor_others(self._organizer, name)

            def changed():
                tell_changed(self._organizer, [name])
                pak_changed()

            dlg = hair_move_ui.HairMoveDialog(self._organizer, name, path, self._main_window, names=names,
                                              others=others, on_changed=changed)
            run_dialog(dlg)
            later(0, self._focus_list)
            done = dlg.changed
            dlg.deleteLater()
            if done:
                later(200, lambda: (self._reselect(name), self._focus_list()))
                self._refresh_later()
            return done
        except Exception:
            log_exc("move_hair")
            QtWidgets.QMessageBox.warning(self._main_window, "Fluffylike",
                                          tr("Something went wrong while changing options. "
                                             "Check fluffylike.log in the plugin folder."))
            return False


PROBLEM_TOO_MANY = 0       # the mod paks are close to the limit
PROBLEM_UNREADABLE = 1     # some mods could not be read and their paks were left out
PROBLEM_GAME_RE_DATA = 2   # reframework\data has files in the game folder or overwrite, apart from the gathered data
PROBLEM_NUMBERED_PAK = 3   # there are mod paks with numbered names (not loaded by the latest REFramework)
PROBLEM_OTHER_INSTALLER = 4    # a plugin that does not work with Fluffylike is active (other installer, LootPaks)
PROBLEM_GAME_FOLDER_PAK = 5    # mod paks were put straight into the game folder (not loaded, not managed by MO2)
PROBLEM_ARMOR_OVERLAP = 6      # two or more enabled mods change the same armor (only one of them shows in the game)
diagnose_instance = None   # used by the test harness to find the warning plugin

# Other MO2 plugins that also install Fluffy layout archives: (file in the plugins folder, plugin name, label).
# Without a known plugin name only the file is checked (then it warns even if that plugin is turned off).
OTHER_INSTALLERS = (
    ("installer_monsterhunterwilds.py", "Monster Hunter Wilds Installer",
     "Mod Organizer 2 Support Plugin - Monster Hunter Wilds (Nexus site/1783)"),
    ("MhwsInstaller.py", None, "Fluffy installer plugin by aqeqqq"),
    # not an installer: a tool that renames mod paks to numbered names (re_chunk_000...patch_NNN.pak), which the
    # latest REFramework does not load and Fluffylike renames back
    ("LootPaks.py", "LootPaks", "LootPaks by aqeqqq"),
)


def plugin_reason(plugin_path):
    """Why a plugin in OTHER_INSTALLERS has to go, in one short line."""
    if os.path.basename(plugin_path).lower() == "lootpaks.py":
        return tr("Renames mod paks to numbered names, which the latest REFramework does not load.")
    return tr("Installs Fluffy layout mods in place of Fluffylike, so their options cannot be changed.")


def plugin_translations(plugin_path):
    """Translation files that came with a plugin file: MO2's translations\\<plugin file name>_<language>.qm."""
    stem = os.path.splitext(os.path.basename(plugin_path))[0].lower()
    folder = os.path.join(os.path.dirname(os.path.dirname(plugin_path)), "translations")
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    return [os.path.join(folder, n) for n in sorted(names)
            if n.lower().startswith(stem + "_") and n.lower().endswith(".qm")]


def other_installers(organizer):
    """Labels and files of the plugins that do not work with Fluffylike (other Fluffy layout installers, LootPaks)
    that are present and not turned off."""
    plugins = os.path.dirname(PLUGIN_DIR)
    found = []
    for file_name, plugin_name, label in OTHER_INSTALLERS:
        path = os.path.join(plugins, file_name)
        if not os.path.isfile(path):
            continue
        if plugin_name is None:
            found.append((label, path))
            continue
        try:
            if not organizer.isPluginEnabled(plugin_name):
                continue
        except Exception:
            pass
        try:
            if organizer.pluginSetting(plugin_name, "enabled") is False:     # that plugin's own on/off setting
                continue
        except Exception:
            pass
        found.append((label, path))
    return found


class FluffylikeDiagnose(mobase.IPluginDiagnose):
    """Reports problems to the MO2 warnings (triangle icon), such as mod paks getting close to the limit."""

    def __init__(self):
        super().__init__()
        self._organizer = None
        self._cached = None            # (time measured, (pak count, mods left out), numbered_pak_mods)
        self._armor = None             # armor_status, kept until something changes
        global diagnose_instance
        diagnose_instance = self

    def init(self, organizer):
        global _closing
        _closing = None             # another instance was opened: its window is new
        self._organizer = organizer
        i18n.init(organizer)
        # recompute the warnings on everything that may change the pak count
        organizer.modList().onModStateChanged(lambda _changes: self._changed())
        organizer.modList().onModInstalled(lambda _mod: self._changed())
        organizer.modList().onModRemoved(lambda _name: self._changed())
        organizer.onProfileChanged(lambda _old, _new: self._changed())
        # options changed in the options window (pak_changed). Not added to the list: switching the MO2 instance makes the
        # plugins anew in the same process, and telling the old one, which is gone, closes MO2 (seen 2026-12-24)
        _pak_listeners[:] = [self._changed]
        return True

    def _changed(self):
        try:
            self._cached = None
            self._armor = None
            self._invalidate()
        except Exception:
            log_exc("diagnose changed")

    def name(self):
        return "Fluffylike Pak Count"

    def master(self):
        return MASTER_NAME      # shown under Fluffylike in the settings

    def localizedName(self):
        return "Fluffylike Checks"     # plugin names stay English everywhere; descriptions are translated

    def author(self):
        return AUTHOR

    def description(self):
        return (tr("Warns about problems that keep mods from loading: %d or more enabled paks (the limit is %d), "
                   "numbered pak names, mod paks in the game folder, a separate reframework\\data, mods that could "
                   "not be read, plugins that do not work with Fluffylike, and enabled mods that change the same armor, "
                   "weapon or hairstyle.")
                % (core.pak_warn(), core.pak_limit()))

    def version(self):
        return mobase.VersionInfo(*VERSION)

    def settings(self):
        return []

    def requirements(self):
        return wilds_only()

    def _status(self):
        """(pak count, names of the mods left out as unreadable).

        MO2 asks for the problems, the short and the long description one after another. So that every mod is not
        walked again each time, the result is kept for 2 seconds only (short, so a new value shows soon after
        options change).
        """
        now = time.monotonic()
        if self._cached is not None and now - self._cached[0] < 2.0:
            return self._cached[1]
        numbered = []
        try:
            value = pak_status(self._organizer, numbered)
        except Exception:
            log_exc("diagnose")
            value = (0, [])
        self._cached = (now, value, numbered)
        return value

    def _count(self):
        return self._status()[0]

    def _game_re_data_blocks(self):
        """Whether the game folder or overwrite has files in its own reframework\\data (then the data is split and may not be read)."""
        try:
            if not mapping_on(self._organizer):
                return False
            return any(count_files(src) for _label, src in re_data_sources(self._organizer))   # empty: nothing split
        except Exception:
            log_exc("diagnose re data")
            return False

    @until_closing(list)
    def activeProblems(self):
        n, failed = self._status()
        out = []
        if n >= core.pak_warn():
            out.append(PROBLEM_TOO_MANY)
        if failed:
            out.append(PROBLEM_UNREADABLE)
        stop_if_closing()
        if self._game_re_data_blocks():
            out.append(PROBLEM_GAME_RE_DATA)
        if self._numbered():
            out.append(PROBLEM_NUMBERED_PAK)
        stop_if_closing()
        if self._others():
            out.append(PROBLEM_OTHER_INSTALLER)
        stop_if_closing()
        if self._game_paks():
            out.append(PROBLEM_GAME_FOLDER_PAK)
        stop_if_closing()
        if self._armors_alerted()[0]:
            out.append(PROBLEM_ARMOR_OVERLAP)
        return out

    def _armors_alerted(self):
        """_armors without the overlaps turned off in the preview tab (forgetting those of removed mods)."""
        found, names = self._armors()
        if not found:
            return found, names
        try:
            path = armor_muted_path()
            muted = core.load_armor_muted(path)
            if muted:
                kept = core.prune_armor_muted(muted, self._organizer.modList().allMods())
                if kept != muted:
                    core.save_armor_muted(path, kept)
                    log("armor alerts: forgot", len(muted) - len(kept), "of removed mods")
                found = core.armor_unmuted(found, kept)
        except Exception:
            log_exc("armor alerts")
        return found, names

    def _armors(self):
        if not equip_check_on(self._organizer):    # turned off in the settings: no alert at once, not a mod change
            return {}, {}
        if self._armor is None:
            try:
                started = time.monotonic()
                self._armor = armor_status(self._organizer)
                log("diagnose armors: overlaps", len(self._armor[0]), "%.3fs" % (time.monotonic() - started))
            except Exception:
                log_exc("diagnose armors")
                return {}, {}           # not kept: looked at again the next time MO2 asks
        return self._armor

    def _game_paks(self):
        try:
            return game_folder_paks(self._organizer)
        except Exception:
            log_exc("diagnose game folder paks")
            return []

    def _others(self):
        try:
            return other_installers(self._organizer)
        except Exception:
            log_exc("diagnose other installers")
            return []

    def _numbered(self):
        """numbered_pak_mods, from the same look into the mods as _status."""
        self._status()
        return self._cached[2]

    @until_closing(str)
    def shortDescription(self, key):
        if key == PROBLEM_ARMOR_OVERLAP:
            return tr("Mods that overlap on the same gear: %d") % len(self._armors_alerted()[0])
        if key == PROBLEM_GAME_FOLDER_PAK:
            return tr("Mod paks put directly in the game folder are not loaded: %d") % len(self._game_paks())
        if key == PROBLEM_OTHER_INSTALLER:
            return tr("A plugin that does not work with Fluffylike is active")
        if key == PROBLEM_NUMBERED_PAK:
            return tr("Some mod paks have a number in their name and are not loaded by the latest REFramework")
        if key == PROBLEM_GAME_RE_DATA:
            return tr("A separate reframework\\data exists, so the REFramework data of mods may not be read")
        if key == PROBLEM_UNREADABLE:
            return tr("Mods whose paks were left out because they could not be read: %d") % len(self._status()[1])
        return tr("Mod paks enabled: %d (limit %d)") % (self._count(), core.pak_limit())

    @until_closing(str)
    def fullDescription(self, key):
        if key == PROBLEM_ARMOR_OVERLAP:
            found, names = self._armors_alerted()
            if not found:
                return ""
            return armor_overlap_html(found, names, {spot: overlap_shown(self._organizer, spot, mods)
                                                     for spot, mods in found.items()})
        if key == PROBLEM_GAME_FOLDER_PAK:
            found = self._game_paks()
            if not found:
                return ""
            return game_paks_text(game_dir(self._organizer), found).replace("\n", "<br>")
        if key == PROBLEM_OTHER_INSTALLER:
            found = self._others()
            if not found:
                return ""
            return (tr("These plugins do not work with Fluffylike:<br>%s<br><br>"
                       "Another installer may install Fluffy layout mods instead of Fluffylike; their options then "
                       "cannot be changed. LootPaks gives mod paks numbered names, which the latest REFramework does "
                       "not load. Turn them off in Settings > Plugins, or remove their files from the plugins folder "
                       "and restart MO2.")
                    % "<br>".join("%s (%s)" % (label, path) for label, path in found))
        if key == PROBLEM_NUMBERED_PAK:
            found = self._numbered()
            if not found:
                return ""
            return (numbered_text(found).replace("\n", "<br>")
                    + "<br><br>" + tr("Press 'Fix' to rename the files of those paks."))
        if key == PROBLEM_GAME_RE_DATA:
            return re_data_text(self._organizer)
        if key == PROBLEM_UNREADABLE:
            return (tr("Reading the folders of these mods failed, so their paks are left out when the game starts "
                       "(other mods are fine): %s. The detailed error is in fluffylike.log in the plugin folder. "
                       "Try installing the mod again.")
                    % ", ".join(self._status()[1]))
        return too_many_text(self._count())

    def hasGuidedFix(self, key):
        return key in (PROBLEM_GAME_RE_DATA, PROBLEM_NUMBERED_PAK)

    def startGuidedFix(self, key):
        if key == PROBLEM_NUMBERED_PAK:
            try:
                mods, count = strip_numbered_paks(self._organizer)
                log("guided fix: numbered paks", count, mods)
                tell_changed(self._organizer, mods)
                self._changed()
            except Exception:
                log_exc("guided fix numbered")
            return
        if key != PROBLEM_GAME_RE_DATA or not mapping_on(self._organizer):
            return
        try:
            rep = import_re_data(self._organizer)
            log("guided fix: import re data", rep)
            self._changed()
            show_re_data_result(QtWidgets.QApplication.activeWindow(), rep)
        except Exception:
            log_exc("guided fix")


class ReDataDialog(QtWidgets.QDialog):
    """Window with the folders shared by every profile: the REFramework data folder (with a button that moves
    data files kept separately in the game folder or overwrite into it), the folder of the files made under natives
    (only when it holds any) and the REFramework settings folder."""

    def __init__(self, organizer, parent=None):
        super().__init__(parent)
        self._organizer = organizer
        self.setWindowTitle(tr("Fluffylike: REFramework data"))
        self.setMinimumWidth(640)
        lay = QtWidgets.QVBoxLayout(self)

        # mod data: reframework\data of script mods
        box, self.data_path, self.data_count = self._folder_box(
            lay, tr("data files"), tr("Settings and presets of script mods (reframework\\data)"),
            self._merged)
        self.sep_label = QtWidgets.QLabel()
        self.sep_label.setWordWrap(True)
        self.import_btn = QtWidgets.QPushButton()
        self.import_btn.clicked.connect(self.do_import)
        sep_row = QtWidgets.QHBoxLayout()
        sep_row.addWidget(self.sep_label, 1)
        sep_row.addWidget(self.import_btn)
        box.layout().addLayout(sep_row)
        self.note = QtWidgets.QLabel()
        self.note.setWordWrap(True)
        box.layout().addWidget(self.note)

        # files script mods made under natives while the game ran
        self.made_box, self.made_path, self.made_count = self._folder_box(
            lay, tr("natives files"), tr("Newly made game files (natives)"),
            self._made)

        # REFramework's own settings (re2_fw_config.txt ...)
        _box, self.ref_path, self.ref_count = self._folder_box(
            lay, tr("REFramework settings"), tr("REFramework's own settings and logs"),
            self._ref)

        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        close_btn = QtWidgets.QPushButton(tr("Close"))
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        lay.addLayout(row)
        self.refresh()

    def _folder_box(self, lay, title, about, where):
        """A titled box: one line about the folder, its path and file count, and an 'Open folder' button."""
        box = QtWidgets.QGroupBox(title)
        ui.bold_title(box)
        inner = QtWidgets.QVBoxLayout(box)
        about_label = QtWidgets.QLabel(about)
        about_label.setWordWrap(True)
        inner.addWidget(about_label)
        row = QtWidgets.QHBoxLayout()
        path = QtWidgets.QLabel()
        path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        count = QtWidgets.QLabel()
        open_btn = QtWidgets.QPushButton(tr("Open folder"))
        open_btn.clicked.connect(lambda: self.open_folder(where()))
        row.addWidget(path, 1)
        row.addWidget(count)
        row.addWidget(open_btn)
        inner.addLayout(row)
        lay.addWidget(box)
        return box, path, count

    def _merged(self):
        return re_data_paths(self._organizer)[0]

    def _made(self):
        return natives_dir(self._organizer.basePath())

    def _ref(self):
        return ref_dir(self._organizer.basePath())

    def refresh(self, note=""):
        for path_label, count_label, where in ((self.data_path, self.data_count, self._merged()),
                                               (self.made_path, self.made_count, self._made()),
                                               (self.ref_path, self.ref_count, self._ref())):
            path_label.setText(where)
            count_label.setText(tr("Files: %d") % count_files(where))
        self.made_box.setVisible(count_files(self._made()) > 0)
        on = mapping_on(self._organizer)
        # with map_re_data off this folder is not used by the game and the separate files are the real ones: no moving
        found = []
        if on:
            for label, src in re_data_sources(self._organizer):
                n = count_files(src)
                if n:
                    found.append((label, src, n))     # the separate reframework\\data places that hold files
        total = sum(n for _label, _src, n in found)
        # the separate files line and its button show only when there is something to move
        if on:
            self.sep_label.setText("\n".join(tr("⚠ Separate files in %s: %d") % (label, n)
                                             for label, _src, n in found))
        else:
            self.sep_label.setText(tr("Data mapping (map_re_data) is off, so the game does not use this folder."))
        self.sep_label.setToolTip("\n".join(src for _label, src, _n in found))
        self.import_btn.setText(tr("Move into this folder (%d)") % total)
        self.sep_label.setVisible(bool(found) or not on)
        self.import_btn.setVisible(bool(found))
        self.note.setText(note)
        self.note.setVisible(bool(note))

    def open_folder(self, folder):
        os.makedirs(folder, exist_ok=True)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(folder))

    def do_import(self):
        try:
            rep = import_re_data(self._organizer)
            self.refresh(" ".join(re_data_result_lines(rep)))
            pak_changed()                   # make the warnings recompute
        except Exception:
            log_exc("import re data")
            self.refresh(tr("Moving failed. Check fluffylike.log in the plugin folder."))


class FluffylikeDataTool(mobase.IPluginTool):
    """The 'REFramework data folder' entry in the tools menu."""

    def __init__(self):
        super().__init__()
        self._organizer = None
        self._parent = None

    def init(self, organizer):
        self._organizer = organizer
        i18n.init(organizer)
        return True

    def name(self):
        return "Fluffylike RE Data"

    def master(self):
        return MASTER_NAME

    def localizedName(self):
        return "Fluffylike REFramework Data"     # plugin names stay English everywhere; descriptions are translated

    def author(self):
        return AUTHOR

    def description(self):
        return tr("Opens the REFramework mod data and settings folders, and moves data files kept separately in "
                  "the game folder or overwrite into the mod data folder.")

    def version(self):
        return mobase.VersionInfo(*VERSION)

    def settings(self):
        return []

    def requirements(self):
        return wilds_only()

    def displayName(self):
        return tr("Fluffylike: REFramework data folder")

    def tooltip(self):
        return tr("Opens the folder where the settings and presets of script mods are gathered, or imports data "
                  "files kept elsewhere.")

    def icon(self):
        return QtGui.QIcon()

    def setParentWidget(self, widget):
        self._parent = widget

    def display(self):
        try:
            dlg = ReDataDialog(self._organizer, self._parent)
            run_dialog(dlg)
            dlg.deleteLater()
        except Exception:
            log_exc("re data tool")
