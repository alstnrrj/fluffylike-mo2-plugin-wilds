# -*- coding: utf-8 -*-
import datetime
import os
import re
import traceback

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(PLUGIN_DIR, "fluffylike.log")
GAME_SHORT_NAME = "monsterhunterwilds"
GAME_NAME = "Monster Hunter: Wilds"      # GameName of the MO2 game plugin (used in requirements)
MASTER_NAME = "Fluffylike"               # name of the main plugin (the tool). The others attach to it through master()
AUTHOR = "alstn"
VERSION = (0, 3, 2)


LOG_MAX_BYTES = 256 * 1024          # when the log file grows past this,
LOG_KEEP_BYTES = 128 * 1024         # only this much of the latest part is kept (about 800 lines)


def trim_log():
    """If the log file is over the limit, drop the front (old entries) and keep the latest. Called once when MO2 starts."""
    try:
        if os.path.isfile(os.path.join(PLUGIN_DIR, "devhook.py")):
            return      # development build (deploy.ps1 adds the test hook): keep the whole log for testing
        if os.path.getsize(LOG_PATH) <= LOG_MAX_BYTES:
            return
        with open(LOG_PATH, "rb") as f:
            f.seek(-LOG_KEEP_BYTES, os.SEEK_END)
            tail = f.read()
        cut = tail.find(b"\n")          # start at the next line so the kept part does not begin mid-line
        tail = tail[cut + 1:] if cut >= 0 else tail
        tmp = LOG_PATH + ".tmp"
        with open(tmp, "wb") as f:
            f.write(tail)
        os.replace(tmp, LOG_PATH)
    except OSError:
        pass


# the folder after Users in a path: this user's (it may hold an apostrophe or a space, or end the path), or another name
# that a path goes on from, such as the short form in TEMP (LONGNA~1)
_USER = re.compile(r"""([a-z]:[\\/]+Users[\\/]+)(?:%s(?=[\\/'"\s,)\]]|$)|[^\\/:*?"<>|'\r\n]+(?=[\\/]))"""
                   % re.escape(os.path.basename(os.path.expanduser("~")) or "user"), re.I)


def hide_user(text):
    """The text with the Windows user name in paths written as user: people paste the log into public bug reports."""
    return _USER.sub(r"\1user", text)


def log(*a):
    try:
        text = hide_user(" ".join(str(x) for x in a))
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(datetime.datetime.now().strftime("%m-%d %H:%M:%S ") + text + "\n")
    except OSError:
        pass


def log_exc(where):
    log("ERROR", where, traceback.format_exc())


_data_dir = None


def set_data_dir(organizer):
    """Set the folder where the plugin keeps its own data. Uses the place MO2 provides (plugins\\data)."""
    global _data_dir
    try:
        _data_dir = os.path.normpath(os.path.join(organizer.pluginDataPath(), "fluffylike_wilds"))
    except Exception:
        log_exc("set_data_dir")


def mo2_ini(organizer):
    """Path of the running instance's ModOrganizer.ini, or None. It is in the instance folder: the base folder,
    unless the base folder was set elsewhere; then the MO2 folder (portable) or one in %LOCALAPPDATA%\\ModOrganizer."""
    from PyQt6 import QtCore
    from . import core
    base = organizer.basePath()
    folders = [base, QtCore.QCoreApplication.applicationDirPath()]
    root = os.path.join(os.environ.get("LOCALAPPDATA", ""), "ModOrganizer")
    try:
        folders += [os.path.join(root, n) for n in sorted(os.listdir(root))]
    except OSError:
        pass
    return core.find_mo2_ini(base, folders)


def data_dir():
    """The data folder (created if missing). Falls back to the plugin folder if MO2 gave no place."""
    path = _data_dir or PLUGIN_DIR
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        return PLUGIN_DIR
    return path


def wilds_only():
    """Value for a plugin's requirements(): active only while Wilds is managed.

    MO2 2.5.2 does not call isActive(); the game restriction is done with this (as the official plugins do).
    """
    import mobase
    return [mobase.PluginRequirementFactory.gameDependency(GAME_NAME)]


_session = 0        # counts the times MO2 made the plugins: again at every switch to another instance


def new_session():
    """Called when MO2 makes the plugins."""
    global _session
    _session += 1


def later(ms, fn):
    """Call fn after ms, unless the MO2 instance was switched meanwhile: MO2 made the plugins anew then, and using what
    belonged to the old ones closes it."""
    from PyQt6 import QtCore
    made = _session

    def run():
        if made == _session:
            fn()
        else:
            log("put off work dropped: the instance was switched")
    QtCore.QTimer.singleShot(ms, run)


def tell_changed(organizer, names):
    """Tell MO2 the files of these mods changed. Each mod is looked up again by name: a mod object used again after
    modDataChanged closes MO2 2.5.2 without a word (seen 2026-12-16), so the caller's object must not be passed."""
    for name in names:
        mod = organizer.modList().getMod(name)
        if mod is not None:
            organizer.modDataChanged(mod)
            log("mod data changed", name)


def game_dir(organizer):
    """The managed game's folder, with backslashes."""
    return organizer.managedGame().gameDirectory().absolutePath().replace("/", "\\")


def is_wilds(organizer):
    try:
        return organizer.managedGame().gameShortName().lower() == GAME_SHORT_NAME
    except Exception:
        return False
