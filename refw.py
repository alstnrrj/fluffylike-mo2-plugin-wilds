# -*- coding: utf-8 -*-
"""The update entry in the tools menu: installs the latest REFramework nightly from GitHub into an MO2 mod, keeps the
previous version and can put it back. Its window also updates the equipment list (tables_ui.py)."""
import datetime
import json
import os

import mobase
from PyQt6 import QtCore, QtGui, QtNetwork, QtWidgets

from . import core, i18n
from .common import AUTHOR, MASTER_NAME, VERSION, data_dir, game_dir, log, log_exc, tell_changed, wilds_only
from .i18n import tr
from .ui import bold_title, run_dialog

Qt = QtCore.Qt
API = "https://api.github.com/repos/%s/releases" % core.REF_REPO
USER_AGENT = "Fluffylike-MO2-plugin"
TIMEOUT_MS = 30000          # no data for 30 seconds: the request is given up
NEW_MOD_NAMES = ("REFramework", "REFramework Nightly")   # then "REFramework Nightly 2", 3, ...
RELEASE_PAGES = 5           # pages of 100 releases looked through to name an older installed build
BACKUP_DIR = "reframework_backup"
_busy_now = False           # an install or revert is running (its window is already closed)


class Cancelled(Exception):
    pass


_manager = None


def _net():
    global _manager
    if _manager is None:
        _manager = QtNetwork.QNetworkAccessManager()
    return _manager


def fetch(url, progress=None):
    """Download url and return the bytes. Waits in a local event loop so MO2 keeps drawing.
    progress(received, total) may return False to cancel. Raises Cancelled or OSError."""
    req = QtNetwork.QNetworkRequest(QtCore.QUrl(url))
    req.setRawHeader(b"User-Agent", USER_AGENT.encode())
    req.setAttribute(QtNetwork.QNetworkRequest.Attribute.RedirectPolicyAttribute,
                     QtNetwork.QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
    # give up when nothing arrives for this long (a stalled GitHub would otherwise keep the window waiting forever);
    # it counts silence, not the whole download, so a slow but moving download is not cut off
    req.setTransferTimeout(TIMEOUT_MS)
    reply = _net().get(req)
    loop = QtCore.QEventLoop()
    state = {"cancel": False}

    def on_progress(got, total):
        if progress is not None and progress(got, total) is False:
            state["cancel"] = True
            reply.abort()

    reply.downloadProgress.connect(on_progress)
    reply.finished.connect(loop.quit)
    if not reply.isFinished():
        loop.exec()
    try:
        if state["cancel"]:
            raise Cancelled()
        if reply.error() != QtNetwork.QNetworkReply.NetworkError.NoError:
            raise OSError("%s: %s" % (url, reply.errorString()))
        return bytes(reply.readAll())
    finally:
        reply.deleteLater()


def latest_release():
    """(number, commit, zip url) of the newest nightly."""
    rel = json.loads(fetch(API + "/latest").decode("utf-8"))
    tag = core.parse_nightly_tag(rel.get("tag_name"))
    url = next((a.get("browser_download_url") for a in rel.get("assets", [])
                if a.get("name", "").lower() == core.REF_ASSET.lower()), None)
    if not tag or not url:
        raise OSError("unexpected latest release: %s" % rel.get("tag_name"))
    return tag[0], tag[1], url


def name_commits(commits, known):
    """Fill known {commit: number} from the release list until one of commits is named. A dll holds other
    40-character strings besides its commit, so waiting for all of them would read every page."""
    want = set(commits)
    page = 1
    while not (want & set(known)) and page <= RELEASE_PAGES:
        rels = json.loads(fetch(API + "?per_page=100&page=%d" % page).decode("utf-8"))
        if not rels:
            break
        for rel in rels:
            tag = core.parse_nightly_tag(rel.get("tag_name"))
            if tag:
                known[tag[1]] = tag[0]
        page += 1


def dll_number(path, known):
    """Nightly number of a dinput8.dll from the commit inside it (None when it is not a known nightly)."""
    try:
        with open(path, "rb") as f:
            commits = core.dll_commits(f.read())
    except OSError:
        return None
    if not any(c in known for c in commits):
        try:
            name_commits(commits, known)
        except Exception:
            # no network or GitHub refused: the caller falls back to the mod's version field
            log_exc("reframework: name installed dll")
    return next((known[c] for c in commits if c in known), None)


def ref_mod(organizer):
    """The mod whose dinput8.dll the game uses: the enabled one with the highest priority, else any that has one."""
    ml = organizer.modList()
    found, active = [], []
    for name in ml.allModsByProfilePriority():
        mod = ml.getMod(name)
        if mod is None or mod.isSeparator() or mod.isForeign() or mod.isOverwrite():
            continue
        if os.path.isfile(os.path.join(mod.absolutePath(), core.REF_DLL)):
            found.append(mod)
            if ml.state(name) & mobase.ModState.ACTIVE:
                active.append(mod)
    return (active or found or [None])[-1]


def game_is_using(path):
    """Whether the dll is loaded somewhere (the running game keeps it open and it cannot be written)."""
    if not os.path.isfile(path):
        return False
    try:
        with open(path, "r+b"):
            return False
    except PermissionError:
        return True
    except OSError:
        return False


def backup_dir():
    return os.path.join(data_dir(), BACKUP_DIR)


def backup_file():
    """(path, number or '') of the kept previous dinput8.dll, or (None, None)."""
    d = backup_dir()
    try:
        names = sorted(n for n in os.listdir(d) if n.lower().startswith("dinput8_") and n.lower().endswith(".dll"))
    except OSError:
        return None, None
    if not names:
        return None, None
    num = names[-1][len("dinput8_"):-len(".dll")]
    return os.path.join(d, names[-1]), (num if num.isdigit() else "")


def keep_backup(data, number):
    """Keep the dll bytes as the one previous version. Called only after the new dll is in place, and the one kept
    before is removed only after this one is complete, so a failure or a kill never leaves no previous version."""
    d = backup_dir()
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, "_incoming.tmp")
    with open(tmp, "wb") as f:
        f.write(data)
    name = "dinput8_%s.dll" % (number or datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
    os.replace(tmp, os.path.join(d, name))
    for n in os.listdir(d):
        if n.lower().endswith(".dll") and n.lower() != name.lower():
            os.remove(os.path.join(d, n))
    log("reframework: kept previous", name)


def touch_created(folder):
    """Set the folder's creation time to now. MO2 shows it as the mod's installation date, and replacing a file
    inside does not change it."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.SetFileTime.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME), wintypes.LPVOID, wintypes.LPVOID]
    k32.GetSystemTimeAsFileTime.argtypes = [ctypes.POINTER(wintypes.FILETIME)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    FILE_WRITE_ATTRIBUTES, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS = 0x100, 3, 0x02000000
    h = k32.CreateFileW(folder, FILE_WRITE_ATTRIBUTES, 7, None, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, None)
    if h in (None, wintypes.HANDLE(-1).value):
        raise OSError(ctypes.get_last_error(), "cannot open folder", folder)
    try:
        now = wintypes.FILETIME()
        k32.GetSystemTimeAsFileTime(ctypes.byref(now))
        if not k32.SetFileTime(h, ctypes.byref(now), None, None):
            raise OSError(ctypes.get_last_error(), "cannot set folder time", folder)
    finally:
        k32.CloseHandle(h)


def write_dll(mod_dir, data):
    """Replace dinput8.dll in the mod folder (written next to it first so a failure leaves the old one)."""
    target = os.path.join(mod_dir, core.REF_DLL)
    tmp = target + ".fluffylike.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, target)


def notify_changed(organizer, name):
    """Tell MO2 the mod folder changed, and redraw the list."""
    try:
        tell_changed(organizer, [name])
        # the version column of the mod list is only redrawn by a refresh
        QtCore.QTimer.singleShot(300, organizer.refresh)
    except Exception:
        log_exc("reframework: notify changed")


def turn_on(organizer, name):
    """After the refresh that added a new mod: turn it on (the window has closed by then)."""
    try:
        ok = organizer.modList().setActive(name, True)
        log("reframework: turned on", name, ok)
    except Exception:
        log_exc("reframework: turn on")


class RefDialog(QtWidgets.QDialog):
    def __init__(self, organizer, main_tool, parent=None):
        super().__init__(parent)
        self._organizer = organizer
        self._tool = main_tool
        self._known = {}            # commit -> nightly number
        self._latest = None         # (number, commit, url)
        self._current = None        # nightly number of the installed dll
        self.setWindowTitle(tr("Fluffylike: REFramework and equipment list"))
        self.setMinimumWidth(460)
        whole = QtWidgets.QVBoxLayout(self)
        box = QtWidgets.QGroupBox("REFramework")
        bold_title(box)
        whole.addWidget(box)
        lay = QtWidgets.QVBoxLayout(box)
        # one bold status line, then the versions lined up in a grid, then a note about the game folder
        self.status = QtWidgets.QLabel(tr("Checking GitHub..."))
        font = self.status.font()
        font.setBold(True)
        self.status.setFont(font)
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        grid = QtWidgets.QGridLayout()
        grid.setContentsMargins(12, 4, 0, 4)
        grid.setColumnStretch(1, 1)
        self.versions = {}
        for i, (key, name) in enumerate((("current", tr("Current")), ("latest", tr("Latest")),
                                         ("previous", tr("Previous")))):
            name_label = QtWidgets.QLabel(name)
            value = QtWidgets.QLabel()
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(name_label, i, 0)
            grid.addWidget(value, i, 1)
            self.versions[key] = (name_label, value)
        lay.addLayout(grid)
        self.note = QtWidgets.QLabel()
        self.note.setWordWrap(True)
        self.note.setVisible(False)
        lay.addWidget(self.note)
        row = QtWidgets.QHBoxLayout()
        self.install_btn = QtWidgets.QPushButton(tr("Install"))
        self.install_btn.clicked.connect(self.install)
        self.revert_btn = QtWidgets.QPushButton(tr("Revert"))
        self.revert_btn.clicked.connect(self.revert)
        close_btn = QtWidgets.QPushButton(tr("Close"))
        close_btn.clicked.connect(self.accept)
        row.addWidget(self.install_btn)
        row.addWidget(self.revert_btn)
        row.addStretch(1)
        lay.addLayout(row)
        from .tables_ui import TablesPanel      # not at the top: it takes fetch from this module
        self.tables = TablesPanel()
        whole.addWidget(self.tables)
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        row.addWidget(close_btn)
        whole.addLayout(row)
        self.install_btn.setEnabled(False)
        self.revert_btn.setVisible(False)
        QtCore.QTimer.singleShot(0, self.check)

    # ---- state ----
    def check(self):
        try:
            self._latest = latest_release()
            self._known[self._latest[1]] = self._latest[0]
        except Exception:
            log_exc("reframework: check latest")
            self._latest = None
        self.show_state()
        self.tables.check()

    def _in_game_folder(self):
        """Whether a dinput8.dll sits in the real game folder (put there by hand, outside MO2)."""
        try:
            game = game_dir(self._organizer)
            return os.path.isfile(os.path.join(game, core.REF_DLL))
        except Exception:
            log_exc("reframework: game folder check")
            return False

    def _label(self, number, fallback):
        return core.nightly_label(number) if number else fallback

    def show_state(self):
        mod = ref_mod(self._organizer)
        current = None
        if mod is not None:
            current = dll_number(os.path.join(mod.absolutePath(), core.REF_DLL), self._known)
            if current is None:
                current = core.nightly_from_version(mod.version().displayString())
        self._current = current
        latest = self._latest[0] if self._latest else None
        same = mod is not None and latest is not None and current == latest
        if mod is None:
            status = tr("REFramework is not installed")
        elif latest is None:
            status = tr("Could not check GitHub. Check fluffylike.log in the plugin folder.")
        elif same:
            status = tr("✔ Up to date")
        else:
            status = tr("⬆ A new version is available: %s") % core.nightly_label(latest)
        self.status.setText(status)
        path, number = backup_file()
        values = {"current": tr("Not installed") if mod is None else self._label(current, tr("Unknown")),
                  "latest": core.nightly_label(latest) if latest else None,
                  "previous": self._label(number, tr("Unknown")) if path else None}
        for key, (name_label, value) in self.versions.items():
            value.setText(values[key] or "")
            name_label.setVisible(values[key] is not None)
            value.setVisible(values[key] is not None)
        in_game = self._in_game_folder()
        self.note.setText(tr("REFramework is in the game folder. To manage it with MO2, delete dinput8.dll from the "
                             "game folder and install it here.") if in_game else "")
        self.note.setVisible(in_game)
        # the buttons say which version they put in
        if latest is None:
            self.install_btn.setText(tr("Install"))
        elif same:
            self.install_btn.setText(tr("Reinstall (%s)") % latest)
        elif mod is None:
            self.install_btn.setText(tr("Install %s") % latest)
        else:
            self.install_btn.setText(tr("Update to %s") % latest)
        self.install_btn.setEnabled(latest is not None)
        self.revert_btn.setText(tr("Revert to %s") % (number or tr("Unknown")))
        self.revert_btn.setVisible(bool(path) and mod is not None)

    # ---- actions ----
    def _host(self):
        """Parent of the windows shown while working: MO2's main window, since this one is closed by then."""
        return self.parentWidget() or self

    def _start_work(self):
        """Close this window as the work starts, so no button can be pressed twice (reopening it from the tools
        menu does nothing until the work is done)."""
        global _busy_now
        _busy_now = True
        self.hide()

    def _busy(self, text):
        box = QtWidgets.QProgressDialog(text, tr("Cancel"), 0, 100, self._host())
        box.setWindowTitle(tr("Fluffylike: REFramework"))
        box.setWindowModality(Qt.WindowModality.WindowModal)
        box.setMinimumDuration(0)
        box.setValue(0)
        return box

    def _tell(self, text, warn=False):
        parent = self if self.isVisible() else self._host()
        if warn:
            QtWidgets.QMessageBox.warning(parent, tr("Fluffylike: REFramework"), text)
        else:
            QtWidgets.QMessageBox.information(parent, tr("Fluffylike: REFramework"), text)

    def _finish(self, number):
        """Common end of install and revert: force-load entry and the closing message."""
        text = tr("REFramework was changed to %s.") % self._label(number, tr("Unknown"))
        if self._tool.forced_load_now("reframework"):
            text += "\n" + tr("Close and reopen MO2 to use REFramework.")
        self._tell(text)
        self.accept()       # the work is done: this window closes with the message

    def _mod_again(self, name):
        """Look the mod up again by name: MO2 may have rebuilt its list while GitHub was read (the window keeps
        running), and using an object from before that can close MO2 without a word."""
        mod = self._organizer.modList().getMod(name)
        if mod is None:
            raise OSError("mod %s is gone" % name)
        return mod

    def install(self):
        global _busy_now
        try:
            number, commit, url = self._latest
            mod = ref_mod(self._organizer)
            name = mod.name() if mod is not None else None
            old = os.path.join(mod.absolutePath(), core.REF_DLL) if mod is not None else None
            mod = None
            if old and game_is_using(old):
                self._tell(tr("Close the game and try again."), True)
                return
            self._start_work()
            old_number = dll_number(old, self._known) if old else None      # may read GitHub
            box = self._busy(tr("Downloading REFramework..."))

            def progress(got, total):
                if total > 0:
                    box.setValue(int(got * 100 / total))
                return not box.wasCanceled()

            try:
                data = fetch(url, progress)
            except Cancelled:
                log("reframework: download cancelled")
                return
            finally:
                box.close()
                box.deleteLater()
            dll = core.dll_from_zip(data)
            if dll is None:
                raise OSError("no %s in %s" % (core.REF_DLL, url))
            if commit not in core.dll_commits(dll):
                log("reframework: commit", commit, "not found in the downloaded dll (installed anyway)")
            new = name is None
            old_data = None
            if new:
                mod = self._new_mod()
            else:
                if old_number != number:
                    with open(old, "rb") as f:
                        old_data = f.read()
                mod = self._mod_again(name)
            write_dll(mod.absolutePath(), dll)
            if old_data is not None:
                keep_backup(old_data, old_number)          # only once the new dll is in place
            name = self._after_write(mod, number, new)
            log("reframework: installed", core.nightly_label(number), "into", name)
            self._finish(number)
        except Exception:
            log_exc("reframework: install")
            self._tell(tr("Installing failed. Check fluffylike.log in the plugin folder."), True)
        finally:
            _busy_now = False
            if not self.isVisible():
                self.reject()

    def revert(self):
        global _busy_now
        try:
            path, number = backup_file()
            mod = ref_mod(self._organizer)
            if not path or mod is None:
                return
            label = self._label(number, tr("Unknown"))
            ask = QtWidgets.QMessageBox.question(self, tr("Fluffylike: REFramework"),
                                                 tr("Revert to %s?") % label)
            if ask != QtWidgets.QMessageBox.StandardButton.Yes:
                return
            name = mod.name()
            cur = os.path.join(mod.absolutePath(), core.REF_DLL)
            mod = None
            if game_is_using(cur):
                self._tell(tr("Close the game and try again."), True)
                return
            self._start_work()
            with open(path, "rb") as f:
                data = f.read()
            cur_number = dll_number(cur, self._known)          # may read GitHub
            with open(cur, "rb") as f:
                cur_data = f.read()
            mod = self._mod_again(name)
            write_dll(mod.absolutePath(), data)
            keep_backup(cur_data, cur_number)                   # the current one becomes the previous one, after
            name = self._after_write(mod, number)
            log("reframework: reverted to", label, "in", name)
            self._finish(number)
        except Exception:
            log_exc("reframework: revert")
            self._tell(tr("Installing failed. Check fluffylike.log in the plugin folder."), True)
        finally:
            _busy_now = False
            if not self.isVisible():
                self.reject()

    def _new_mod(self):
        """Make an REFramework mod (at the bottom of the list, as MO2 adds new mods) for the dll."""
        names = set(n.lower() for n in self._organizer.modList().allMods())
        # a mod already named REFramework without the dll is left alone (it may be kept that way on purpose)
        tries = NEW_MOD_NAMES + tuple("%s %d" % (NEW_MOD_NAMES[-1], i) for i in range(2, 100))
        name = next(n for n in tries if n.lower() not in names)
        mod = self._organizer.createMod(mobase.GuessedString(name))
        if mod is None:
            raise OSError("could not create mod " + name)
        mod.setUrl(core.REF_RELEASES_URL)
        log("reframework: created mod", name)
        return mod

    def _after_write(self, mod, number, new=False):
        """Version field, the mod turned on, and MO2 told about the new file. MO2 2.5.2 closes without a word when a
        mod object is used again after modDataChanged (seen 2026-12-16 and again here), so the object is not used
        after that call: it is looked up by name a moment later, when this window's work is done.
        A mod made by createMod is not in the profile's list until MO2 refreshes (setActive right away did nothing,
        seen 2026-12-17), so a new mod is turned on after the next refresh."""
        name = mod.name()
        if number:
            mod.setVersion(mobase.VersionInfo("Nightly" + number))
        else:
            mod.setVersion(mobase.VersionInfo())    # unknown build: the old number must not show as the current one
        try:
            touch_created(mod.absolutePath())
        except Exception:
            log_exc("reframework: installation date")
        if new:
            organizer = self._organizer
            organizer.onNextRefresh(lambda: turn_on(organizer, name), False)
            self._organizer.refresh(True)
            return name
        ml = self._organizer.modList()
        if not (ml.state(name) & mobase.ModState.ACTIVE):
            ml.setActive(name, True)
        QtCore.QTimer.singleShot(500, lambda: notify_changed(self._organizer, name))
        return name


class FluffylikeRefTool(mobase.IPluginTool):
    """The entry in the tools menu that installs and updates REFramework and updates the equipment list."""

    def __init__(self, main_tool):
        super().__init__()
        self._organizer = None
        self._parent = None
        self._tool = main_tool

    def init(self, organizer):
        self._organizer = organizer
        i18n.init(organizer)
        return True

    def name(self):
        return "Fluffylike REFramework"

    def master(self):
        return MASTER_NAME

    def localizedName(self):
        return "Fluffylike REFramework Installer"     # plugin names stay English everywhere; descriptions are translated

    def author(self):
        return AUTHOR

    def description(self):
        return tr("Installs the latest REFramework nightly from GitHub into a mod, and can put the previous "
                  "version back.")

    def version(self):
        return mobase.VersionInfo(*VERSION)

    def settings(self):
        return []

    def requirements(self):
        return wilds_only()

    def displayName(self):
        return tr("Fluffylike: update REFramework and equipment list")

    def tooltip(self):
        return tr("Installs the latest REFramework nightly from GitHub, or puts the previous version back.") \
            + " " \
            + tr("Downloads the names and file lists of new armor, weapons and hairstyles from GitHub.")

    def icon(self):
        return QtGui.QIcon()

    def setParentWidget(self, widget):
        self._parent = widget

    def display(self):
        if _busy_now:
            log("reframework tool: still working, not opened again")
            return
        try:
            dlg = RefDialog(self._organizer, self._tool, self._parent)
            run_dialog(dlg)
            dlg.deleteLater()
        except Exception:
            log_exc("reframework tool")
