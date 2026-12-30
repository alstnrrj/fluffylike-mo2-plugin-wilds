# -*- coding: utf-8 -*-
"""Installer that accepts archives in the Fluffy layout (modinfo.ini).

Every option folder is installed under mo2_options\\ in the mod folder, and only the enabled options are
deployed to the top of the mod folder.
The name to install under is set in a window. Picking the name of an installed mod carries over the options
that were enabled in it.
"""
import os
import shutil
import tempfile
import time

import mobase
from PyQt6 import QtCore, QtGui, QtWidgets

from . import armor_move, core, i18n
from .common import AUTHOR, MASTER_NAME, VERSION, later, log, log_exc, tell_changed, wilds_only
from .i18n import tr
from .ui import NameDialog, OptionsDialog, run_dialog, tell_broken, tell_skipped


NOTIFY_DELAY_MS = 500       # interval for checking whether MO2 can be told that the mod content changed after install
KEEP_DIR = "fluffylike_keep"    # next to the mods folder: copies of added options set aside while a mod is replaced


def _real_mod(mod):
    """Whether a mod list entry is a mod installed in the mods folder (not a separator, an outside file, overwrite or
    a backup)."""
    return not (mod is None or mod.isSeparator() or mod.isForeign() or mod.isOverwrite() or mod.isBackup())


class _ReplaceOnShow(QtCore.QObject):
    """Application event filter: when MO2's "already installed" question is shown, make it transparent and hand it to
    `press` on the next turn of the event loop (its own loop is running by then). Made opaque again if not pressed."""

    def __init__(self, press):
        super().__init__()
        self._press = press

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.Type.Show and isinstance(obj, QtWidgets.QDialog) \
                and "overwrite" in obj.metaObject().className().lower():
            obj.setWindowOpacity(0.0)

            def answer():
                try:
                    if not self._press(obj, "on show"):
                        obj.setWindowOpacity(1.0)
                except Exception:
                    log_exc("answer replace on show")
                    obj.setWindowOpacity(1.0)
            QtCore.QTimer.singleShot(0, answer)
        return False


class FluffylikeInstaller(mobase.IPluginInstallerSimple):
    def __init__(self):
        super().__init__()
        self._organizer = None
        self._pending = None        # option folder names to turn on once installation ends
        self._store = None          # (state tag, {storage folder: option folder name}) of the options being installed
        self._version = None        # version read from the archive's modinfo.ini, when MO2 has none
        self._new_version = ""      # version of the archive being installed (MO2's, else modinfo.ini's), for showing
        self._plain = False         # a mod without options is being installed (made a mod with one option at the end)
        self._carry = None          # (deleted options of the replaced mod, delete them again) for after installing
        self._preview = None        # chosen preview image of the replaced mod (core.read_preview), for the new one
        self._order = []            # the user's option order in the replaced mod (core.saved_order), for the new one
        self._current_name = None   # name of the installed mod MO2 says this archive belongs to
        self._nexus_id = 0          # Nexus id of the archive being installed (0 if none)
        self._file_name = None      # Nexus file name of the archive, from the .meta file MO2 writes next to it
        self._archive_file = ""     # file name of the archive being installed
        self._other_files = set()   # installed mods from another file of the same Nexus page (see _same_file)
        self._add_to = None         # installed mod the user chose to add this archive's options to
        self._add_again = None      # deleted options of that mod to delete again after adding (None: not asked)
        self._archive_path = ""     # full path of the archive being installed
        self._replace_timer = None  # watches for MO2's "already installed" question to answer Replace
        self._replace_filter = None # catches that question as it is shown, before it is drawn
        self._keep = None           # options added from other archives, set aside to put back after replacing
        self._keep_dir = None       # the folder holding them (in KEEP_DIR)
        self._keep_from = None      # folder of the mod they were taken from
        self._keep_tried = False    # putting them back was started (the mod may then hold some of them)
        self._keep_put_back = False # they were put back into the new mod

    # ---- IPlugin ----
    def init(self, organizer):
        self._organizer = organizer
        i18n.init(organizer)
        return True

    def name(self):
        return "Fluffylike Installer"

    def master(self):
        return MASTER_NAME      # shown under Fluffylike in the settings

    def localizedName(self):
        return "Fluffylike Installer"     # plugin names stay English everywhere; descriptions are translated

    def author(self):
        return AUTHOR

    def description(self):
        return tr("Installs mods in the Fluffy Mod Manager layout (modinfo.ini) together with their options.")

    def version(self):
        return mobase.VersionInfo(*VERSION)

    def settings(self):
        return [
            # Always English: MO2 reads setting descriptions before init(), when the language cannot be read yet.
            mobase.PluginSetting("priority", "Installer priority", 500),
        ]

    def requirements(self):
        return wilds_only()

    # ---- IPluginInstaller ----
    def priority(self):
        try:
            return int(self._organizer.pluginSetting(self.name(), "priority"))
        except Exception:
            return 500

    def isManualInstaller(self):
        return False

    def onInstallationStart(self, archive, reinstallation, current_mod):
        self._pending = None
        self._store = None
        self._version = None
        self._new_version = ""
        self._plain = False
        self._carry = None
        self._preview = None
        self._order = []
        self._current_name = None
        self._file_name = None
        self._archive_file = os.path.basename(str(archive or ""))
        self._archive_path = str(archive or "")
        self._other_files = set()
        self._add_to = None
        self._add_again = None
        self._drop_keep()
        self._stop_replace()        # in case the last installation ended without MO2 telling
        try:
            if current_mod is not None:
                self._current_name = current_mod.name()
        except Exception:
            log_exc("onInstallationStart")
        self._file_name = self._read_meta_name(archive)
        log("installation start | MO2 points to", repr(self._current_name), "| Nexus file name", repr(self._file_name))

    @staticmethod
    def _read_meta_name(archive):
        """The Nexus file name MO2 wrote in '<archive>.meta' (key name= under [General]). None if there is none."""
        try:
            meta = str(archive) + ".meta"
            if not os.path.isfile(meta):
                return None
            value = QtCore.QSettings(meta, QtCore.QSettings.Format.IniFormat).value("name")
            value = str(value).strip() if value else ""
            return value or None
        except Exception:
            log_exc("read meta name")
            return None

    def onInstallationEnd(self, result, new_mod):
        keep, self._keep = self._keep, None
        self._keep_tried = self._keep_put_back = False
        try:
            self._installation_end(result, new_mod, keep)
        finally:
            # MO2 removes the old mod folder before extracting, so the copy may be the only one left
            if keep and not self._keep_put_back and (self._keep_tried or not self._still_in_old_mod(keep)):
                self._leave_keep()
            else:
                self._drop_keep()

    def _still_in_old_mod(self, keep):
        """Whether the mod the added options were taken from still has all of them (installation cancelled before
        MO2 removed it)."""
        try:
            path = self._keep_from
            have = set(dict(core.added_sources(path))) if path and os.path.isdir(path) else set()
            return set(s for s, _o, _c in keep) <= have
        except Exception:
            log_exc("keep: check the old mod")
            return False

    def _leave_keep(self):
        """Leave the copy of the added options in place (not removed by the next installation) and say where."""
        self._keep = None
        folder, self._keep_dir = self._keep_dir, None
        if folder:
            log("keep: not put back, copy left in", folder)
            self._tell_kept(folder)

    def _tell_kept(self, folder):
        later(NOTIFY_DELAY_MS, lambda: QtWidgets.QMessageBox.warning(
            self._parentWidget(), "Fluffylike",
            tr("The added options could not be put back. A copy is kept in:\n%s\n\n"
               "To put them back, make an archive of this folder and install it with "
               "\"Add as options to an installed mod\".") % folder))

    def _drop_keep(self):
        self._keep = None
        folder, self._keep_dir = self._keep_dir, None
        if folder:
            shutil.rmtree(folder, ignore_errors=True)
            try:
                os.rmdir(os.path.dirname(folder))       # KEEP_DIR itself, unless copies were left in it
            except OSError:
                pass

    def _read_preview(self, mod_name):
        """The preview image chosen for the installed mod about to be replaced (MO2 removes its folder before the new
        version is put in place). None without one."""
        try:
            mod = self._organizer.modList().getMod(mod_name)
            if mod is not None and core.is_managed(mod.absolutePath()):
                return core.read_preview(mod.absolutePath())
        except Exception:
            log_exc("read preview image")
        return None

    def _read_order(self, mod_name):
        """The user's option order in the installed mod about to be replaced, [] if none were moved."""
        try:
            mod = self._organizer.modList().getMod(mod_name)
            if mod is not None and core.is_managed(mod.absolutePath()):
                return core.saved_order(core.load_state(mod.absolutePath()))
        except Exception:
            log_exc("read option order")
        return []

    def _moved_gear(self, mod_name):
        """armor_move.changed of an installed mod."""
        mod = self._organizer.modList().getMod(mod_name)
        return mod is not None and armor_move.changed(mod.absolutePath())

    def _added_names(self, mod_name):
        """core.added_names of an installed mod managed by this plugin, else []."""
        mod = self._organizer.modList().getMod(mod_name)
        if mod is None or not core.is_managed(mod.absolutePath()):
            return []
        return core.added_names(mod.absolutePath())

    def _deleted_of(self, mod_name, adding=False):
        """core.deleted_options of an installed mod managed by this plugin, else []. adding: named as in this
        archive, whose options are added to that mod (core.deleted_from)."""
        mod = self._organizer.modList().getMod(mod_name)
        if mod is None or not core.is_managed(mod.absolutePath()):
            return []
        if adding:
            return core.deleted_from(mod.absolutePath(), self._source())
        return core.deleted_options(mod.absolutePath())

    @staticmethod
    def _shown_version(text):
        """A version as MO2 shows it ('' if none, or MO2's made-up date)."""
        text = str(text or "").strip()
        if not text or core.is_date_version(text):
            return ""
        try:
            return mobase.VersionInfo(text).displayString()
        except Exception:
            return text

    def _versions(self, mod_name):
        """(version of the installed mod, version being installed) as MO2 shows them, '' where unknown."""
        mod = self._organizer.modList().getMod(mod_name)
        old = ""
        if mod is not None:
            try:
                old = self._shown_version(mod.version().canonicalString())
            except Exception:
                log_exc("installed version")
        return old, self._shown_version(self._new_version)

    def _stash_added(self, mod_name):
        """Set aside the options added to the installed mod about to be replaced. False (after telling the user) if
        that failed: the installation is then cancelled rather than losing them."""
        mod = self._organizer.modList().getMod(mod_name)
        folder = None
        try:
            # next to the mods folder: not cleaned up by Windows, and paths stay no longer than in the mod
            root = os.path.join(os.path.dirname(os.path.normpath(self._organizer.modsPath())), KEEP_DIR)
            os.makedirs(root, exist_ok=True)
            folder = tempfile.mkdtemp(prefix="k", dir=root)
            self._keep = core.stash_added(mod.absolutePath(), folder)
            self._keep_dir = folder
            self._keep_from = mod.absolutePath()
            log("keep: set aside", [(s, len(o), len(c)) for s, o, c in self._keep], "| from", mod_name)
            return True
        except Exception:
            log_exc("keep added options")
            if folder:
                shutil.rmtree(folder, ignore_errors=True)
            self._keep = None
            QtWidgets.QMessageBox.warning(self._parentWidget(), "Fluffylike",
                                          tr("The added options could not be set aside. The installation was cancelled."))
            return False

    def _installation_end(self, result, new_mod, keep):
        self._stop_replace()
        pending, self._pending = self._pending, None
        store, self._store = self._store, None
        version, self._version = self._version, None
        carry, self._carry = self._carry, None
        preview, self._preview = self._preview, None
        order, self._order = self._order, []
        plain, self._plain = self._plain, False
        if new_mod is None or result != mobase.InstallResult.SUCCESS:
            return
        if version:
            try:
                name = new_mod.name()
                later(NOTIFY_DELAY_MS, lambda: self._set_version(name, version))
            except Exception:
                log_exc("onInstallationEnd version")
        if pending is None:
            if not keep and not plain:
                return          # not installed by this plugin
            pending = []        # a mod without options
        name = None
        try:
            path = new_mod.absolutePath()
            name = new_mod.name()
            if store:
                # the names of the short storage folders, before anything reads the options
                tag, table = store
                state = core.load_state(path)
                state["dirs"] = table
                core.save_state(path, state, tag=tag)
            if plain and not keep:
                if not self._plain_to_option(path, name):
                    return
                pending = [name]
            if keep:
                self._keep_tried = True
                if not core.is_managed(path):
                    core.first_option(path, name, core.new_state_tag(core.used_tags(self._organizer.modsPath())))
                    pending = [name]
                restored = core.restore_added(path, keep)
                self._keep_put_back = True
                log("keep: put back", sum(len(o) for _s, o, _c in keep), "options | enabled", restored)
                pending = list(pending) + [n for n in restored if n not in pending]
            if order:
                try:
                    core.set_order(path, order)
                    log("option order carried over", core.saved_order(core.load_state(path)))
                except Exception:
                    log_exc("carry option order")
            rep = core.apply_options(path, pending)
            if carry:
                try:        # only a record and a clean-up: the installation itself is done
                    old, again = carry
                    done = core.carry_deleted(path, old, again)
                    log("deleted options carried over", core.deleted_options(path), "| deleted again", done)
                except Exception:
                    log_exc("carry deleted options")
            if preview:
                try:
                    core.restore_preview(path, preview)
                    log("preview image carried over")
                except Exception:
                    log_exc("carry preview image")
            # Calling organizer.modDataChanged() here crashes MO2 2.5.2 (installation is still running).
            # Not telling MO2 at all means that, after installing over an active mod, MO2 does not know the files
            # just deployed (in testing getFileOrigins stayed empty until a refresh). So it is told after
            # the installation has fully ended.
            log("installed", name, "enabled", len(pending), "| loose files", rep,
                "| paks", len(core.mod_paks(path)), "(linked into pak_mods when the game starts)")
            from .tool import remember_mod
            remember_mod(path)
            later(NOTIFY_DELAY_MS, lambda: self._notify_when_idle(name, select=True))
            if rep["skipped"]:
                skipped = rep["skipped"]
                later(NOTIFY_DELAY_MS, lambda: tell_skipped(self._parentWidget(), skipped))
        except Exception:
            log_exc("onInstallationEnd")
            # some option files may be in place: still tell MO2, and tell the user once the installation has ended
            if name:
                later(NOTIFY_DELAY_MS, lambda: self._notify_when_idle(name, select=True))
            later(NOTIFY_DELAY_MS, lambda: QtWidgets.QMessageBox.warning(
                self._parentWidget(), "Fluffylike",
                tr("The options could not be put in place. Check fluffylike.log in the plugin folder, "
                   "then try Change options.")))

    def _plain_to_option(self, path, name):
        """Make a mod just installed without options one with a single option holding its files (core.first_option), so
        it has a state file like any other. False if it stays as it is: REFramework itself, or this failed."""
        if core.is_managed(path) or not core.can_add_to(path):
            log("installed plain, left as it is", name)
            return False
        try:
            core.first_option(path, name, core.new_state_tag(core.used_tags(self._organizer.modsPath())))
            return True
        except Exception:
            log_exc("plain mod to an option (left as it is)")
            return False

    def _set_version(self, name, version):
        """Put the modinfo.ini version in the version field when MO2 did not know one (it puts in a date then,
        such as d2026.12.16, for an archive opened from outside its downloads). Looked up by name, after the
        installation has ended."""
        try:
            mod = self._organizer.modList().getMod(name)
            if mod is None:
                return
            old = mod.version().canonicalString()
            if old and not core.is_date_version(old):
                log("version kept", name, old)
                return
            mod.setVersion(mobase.VersionInfo(version))
            log("version set", name, repr(old), "->", version)
        except Exception:
            log_exc("set version")

    def _notify_when_idle(self, name, select=False, downloads=False):
        """Tell MO2 only once it has finished wrapping up the installation (not trusting a fixed delay alone).

        - While a window is open (such as one MO2 shows after installing), the install call may not have
          returned yet, so wait and look again, for as long as it stays open (telling MO2 too early can crash it).
        - If MO2 is reloading its list, tell it after that is done (onNextRefresh).
        """
        try:
            if QtWidgets.QApplication.activeModalWidget() is not None:
                later(NOTIFY_DELAY_MS, lambda: self._notify_when_idle(name, select, downloads))
                return
            self._organizer.onNextRefresh(lambda: self._notify_changed(name, select, downloads), True)
        except Exception:
            log_exc("notify_when_idle")

    def _notify_changed(self, name, select=False, downloads=False):
        """Tell MO2 that the mod folder content changed. select: then select the mod in the mod list again (MO2 selects
        a mod it installed, but rebuilding the list after this call drops the selection, so a moment later).
        downloads (after options were added from another archive): reload the download list, so the archive shows
        as installed."""
        try:
            tell_changed(self._organizer, [name])
            from . import tool
            tool.pak_changed()      # the warnings look again (options added: MO2 reports no installation)
            if select:
                if tool.tool_instance is not None:
                    later(200, lambda: tool.tool_instance.select_mod(name))
            if downloads:
                later(200, self._refresh_downloads)
        except Exception:
            log_exc("notify_changed")

    @staticmethod
    def _refresh_downloads():
        """Press the Refresh button of MO2's download tab. MO2 keeps the download list in memory: the .meta written
        by _mark_installed only showed after that button was pressed (or MO2 restarted) (2026-12-18)."""
        try:
            for w in QtWidgets.QApplication.topLevelWidgets():
                btn = w.findChild(QtWidgets.QAbstractButton, "btnRefreshDownloads")
                if btn is not None:
                    btn.click()
                    log("download list refreshed")
                    return
            log("download list refresh button not found")
        except Exception:
            log_exc("refresh downloads")

    # ---- inspecting the archive ----
    @staticmethod
    def _file_entries(tree):
        entries = []

        def fn(_path, entry):
            if entry.isFile():
                entries.append(entry)
            return mobase.IFileTree.WalkReturn.CONTINUE

        tree.walk(fn)
        return entries

    def isArchiveSupported(self, tree):
        try:
            paths = [e.path("/") for e in self._file_entries(tree)]
            if core.has_fomod(paths):
                log("archive has a FOMOD installer: left to MO2's FOMOD installer")
                return False
            return bool(core.find_option_dirs(paths) or core.find_content_roots(paths))
        except Exception:
            log_exc("isArchiveSupported")
            return False

    def _read_options(self, tree):
        """Read the options from the archive. [(Option, folder entry in the archive)] sorted by name."""
        entries = self._file_entries(tree)
        by_path = dict((e.path("/"), e) for e in entries)
        dirs = core.find_option_dirs(list(by_path))
        if dirs:
            by_lower = dict((p.lower(), e) for p, e in by_path.items())
            ini_entries = [by_lower[((d + "/" if d else "") + "modinfo.ini").lower()] for d in dirs]
            ini_paths = self._manager().extractFiles(ini_entries, silent=True)
            if len(ini_paths) != len(ini_entries):
                return None
        else:
            # archive without modinfo.ini: several game folder places mean one option per folder
            dirs = core.find_content_roots(list(by_path))
            ini_paths = [None] * len(dirs)
        if sum(self._lift_pak_mods(tree.find(d) if d else tree) for d in dirs):
            by_path = dict((e.path("/"), e) for e in self._file_entries(tree))
        out = []
        used = set()
        for d, ini_path in zip(dirs, ini_paths):
            pre = d + "/" if d else ""
            rel = [p[len(pre):] for p in by_path if p.startswith(pre)]
            _has, files, images = core.split_option_files(rel)
            info = {}
            if ini_path:
                with open(ini_path, "rb") as f:
                    info = core.parse_modinfo(f.read())
            folder = d.rpartition("/")[2] or info.get("name", "").strip() or "main"
            folder = "".join("_" if c in core._BAD_NAME_CHARS else c for c in folder).strip(" .") or "main"
            base, n = folder, 2
            while folder.lower() in used:
                folder = "%s (%d)" % (base, n)
                n += 1
            used.add(folder.lower())
            opt = core.Option(folder, info, files, images)
            if opt.kind == "skip":
                continue
            opt.archive_dir = pre
            out.append((opt, tree.find(d) if d else tree))
        key = core.added_order_key({}, [(o.folder, o.info) for o, _e in out])
        out.sort(key=lambda t: key(t[0].folder, t[0].info))

        # Extract the images to show and, if two or more options have paks, the paks whose TOCs get compared
        want = []
        for opt, _e in out:
            if opt.image_name:
                want.append((opt, "image", by_path[opt.archive_dir + opt.image_name]))
        if sum(1 for opt, _e in out if opt.paks) > 1:
            for opt, _e in out:
                for p in opt.paks:
                    want.append((opt, p, by_path[opt.archive_dir + p]))
        if want:
            got = self._manager().extractFiles([e for _o, _k, e in want], silent=False)
            if len(got) != len(want):
                return None          # cancelled while extracting
            for (opt, kind, _e), path in zip(want, got):
                if kind == "image":
                    opt.image = path
                else:
                    opt.pak_paths[kind] = path
        return out

    @staticmethod
    def _bundle_name(found, lone=True):
        """Name from modinfo.ini: the most common bundle name, or (with lone) the name of a lone option. '' if none."""
        infos = [o.info for o, _e in found]
        bundles = [i["nameasbundle"].strip() for i in infos if i.get("nameasbundle", "").strip()]
        best = max(set(bundles), key=bundles.count) if bundles else ""
        if not best and lone and len(infos) == 1:
            best = infos[0].get("name", "").strip()
        return "".join(c for c in best if c not in core._BAD_NAME_CHARS).strip(" .-")

    def _suggest_name(self, name, found):
        """A better mod name than the guess from the archive file name: the bundle name, or the name of a lone option."""
        best = self._bundle_name(found)
        if best:
            name.update(best, mobase.GuessQuality.GOOD)

    # ---- name ----
    def _installed_names(self):
        """Names of installed mods (without separators, backups and the like)."""
        out = []
        try:
            ml = self._organizer.modList()
            for n in ml.allMods():
                mod = ml.getMod(n)
                if not _real_mod(mod):
                    continue
                out.append(n)
        except Exception:
            log_exc("installed names")
        return out

    def _previous_enabled(self, mod_name, adding=False):
        """What was enabled in the mod of that name: its option folder names followed by their display names
        (so options still match when a new version renames the folders). None if this plugin does not manage it.
        adding: only the options added earlier from this same file count (None if there are none)."""
        mod = self._organizer.modList().getMod(mod_name)
        if mod is None:
            return None
        path = mod.absolutePath()
        if not core.is_managed(path):
            return None
        state = core.load_state(path)
        enabled = list(state["enabled"])
        if adding:
            key = self._source().lower()
            srcs = state.get("sources") if isinstance(state.get("sources"), dict) else {}
            mine = set(f for f, v in srcs.items() if isinstance(v, str) and v.strip().lower() == key)
            if not mine:
                return None
            enabled = [f for f in enabled if f in mine]
        on = set(enabled)
        return enabled + [o.name for o in core.scan_installed(path) if o.folder in on]

    # ---- adding the options to an installed mod ----
    def _source(self):
        return core.archive_source(self._file_name, self._archive_file)

    def _adds(self, found, same):
        """What the name row needs to offer adding the options to an installed mod (see ui.NameRow), or None. Mods
        without options are offered too (core.can_add_to): their files become their first option (_add_options).
        Suggested (check box on) only for a mod this file was added to before, and never when the archive was found to
        be an installed mod itself (same: an update or reinstall): it can still be turned on then, in case that mod
        was found wrongly."""
        try:
            ml = self._organizer.modList()
            info = []
            for mod_name in ml.allMods():
                mod = ml.getMod(mod_name)
                if not _real_mod(mod):
                    continue
                path = mod.absolutePath()
                if core.can_add_to(path):
                    info.append((mod_name, core.mod_bundles(path), core.mod_sources(path)))
            if not info:
                return None
            bundles, _keys = core.option_identity([o for o, _e in found])
            before = core.add_target(bundles, self._source(), info)
            default = None if same else before
            names = [m for m, _b, _s in info]
            # shown first if the check box is ticked without a suggestion (the box stays off): the mod with the same
            # bundle name, else the one named in the file's name
            guess = None if default else (before or core.add_same_bundle(bundles, info)
                                          or core.add_guess(self._source(), names))
            log("add target", repr(default), "| guess", repr(guess), "| source", repr(self._source()),
                "| mods to add to", len(info))
            count = len(core.options_to_add([o for o, _e in found]))
            return names, default, lambda mod_name: self._add_note(mod_name, count), guess, self._add_title
        except Exception:
            log_exc("adds")
            return None

    def _added_before(self, mod_name):
        """How many options were added to mod_name from this archive's file before."""
        mod = self._organizer.modList().getMod(mod_name)
        return len(core.added_from(mod.absolutePath(), self._source())) if mod is not None else 0

    def _add_title(self, mod_name):
        """Window title while adding to mod_name: named after this archive's file, "Update options" when options
        were added from it before."""
        try:
            again = self._added_before(mod_name)
        except Exception:
            log_exc("add title")
            again = 0
        return (tr("Update options - %s") if again else tr("Add options - %s")) % self._source()

    def _add_note(self, mod_name, count):
        """Hint under the name row while adding to mod_name (count: options this archive adds)."""
        try:
            n = self._added_before(mod_name)
            if n:
                return tr("The %d options added before from this file are removed, and the %d options of this file "
                          "are added.") % (n, count)
            mod = self._organizer.modList().getMod(mod_name)
            if mod is not None and not core.is_managed(mod.absolutePath()):
                return tr("This mod's own files become its first option, and the options are added after it.")
            return tr("The options are added to this mod. Its other options stay as they are.")
        except Exception:
            log_exc("add note")
            return ""

    def _mark_installed(self):
        """Mark the download installed in '<archive>.meta': MO2 does that only for an installation that finished, and
        adding options ends by cancelling it. Written through QSettings: MO2's download list then showed it as
        installed at once, while replacing the file with an edited copy only showed after a restart (2026-12-18).
        An archive put into the downloads folder by hand has no .meta: it is made with these two keys, as MO2 does
        when it installs one (seen 2026-12-24). None is made next to an archive in another folder."""
        try:
            meta = self._archive_path + ".meta"
            if not self._archive_path:
                return
            if not os.path.isfile(meta):
                folder, downloads = (os.path.normcase(os.path.abspath(p)) for p in (
                    os.path.dirname(self._archive_path), self._organizer.downloadsPath()))
                if folder != downloads or not os.path.isfile(self._archive_path):
                    return
            qs = QtCore.QSettings(meta, QtCore.QSettings.Format.IniFormat)
            qs.setValue("installed", True)
            qs.setValue("uninstalled", False)
            qs.sync()
            log("download marked installed", os.path.basename(self._archive_path), "| status", qs.status().name)
        except Exception:
            log_exc("mark download installed")

    def _add_options(self, found, chosen):
        """Copy the options into the installed mod chosen in the name row, and put the enabled ones in place.
        The installation itself is then cancelled (MO2 would replace or merge the whole mod folder)."""
        target = self._add_to
        mod = self._organizer.modList().getMod(target)
        if mod is None:
            return mobase.InstallResult.FAILED
        path = mod.absolutePath()
        if tell_broken(self._parentWidget(), path):
            return mobase.InstallResult.CANCELED
        plain = not core.is_managed(path)
        if plain and any(armor_move.history(path, s) for s in armor_move.STORES + (armor_move.WEAPON,)):
            # their records are kept in another place in a mod with options, and name the files where they are now
            log("add: the mod has changes to put back first", target)
            QtWidgets.QMessageBox.warning(self._parentWidget(), "Fluffylike", tr(
                "Put this mod's armor, hairstyle and weapon changes back first, then add the options."))
            return mobase.InstallResult.CANCELED
        # the options added before from this file are replaced: a folder that cannot be removed would stay
        # behind as an option of its own, and deployed files held open would stay in place
        held = core.locked_added(path, self._source()) + core.locked_files(path)
        if held:
            log("add: files in use", held[:5])
            QtWidgets.QMessageBox.warning(self._parentWidget(), "Fluffylike", tr("A file of this mod is in use by another program (usually the game). Close it and try again."))
            return mobase.InstallResult.CANCELED
        entries = []
        keep = set(id(o) for o in core.options_to_add([o for o, _e in found]))
        for opt, entry in found:
            if id(opt) not in keep:
                log("add: cover left out", opt.folder)
                continue
            self._strip_numbered(entry)
            pre = opt.archive_dir
            for e in self._file_entries(entry):
                p = e.path("/")
                entries.append((opt.folder, p[len(pre):] if pre and p.startswith(pre) else p, e))
        got = self._manager().extractFiles([e for _f, _r, e in entries], silent=False)
        if len(got) != len(entries):
            return mobase.InstallResult.CANCELED
        new = []
        by_folder = {}
        for (folder, rel, _e), real in zip(entries, got):
            if folder not in by_folder:
                by_folder[folder] = {}
                new.append((folder, by_folder[folder]))
            by_folder[folder][rel] = real
        source = self._source()
        if plain:
            rep = self._add_to_plain(target, path, new, source, chosen)
            if rep is None:
                return mobase.InstallResult.CANCELED
            enabled = core.load_state(path)["enabled"]
        else:
            enabled = core.add_options(path, new, source, chosen)
            rep = core.apply_options(path, enabled)
        log("added", len(new), "options from", repr(source), "to", target, "| enabled", len(enabled),
            "| loose files", rep, "| paks", len(core.mod_paks(path)))
        old, self._add_again = self._add_again, None
        if old:
            try:
                log("deleted again after adding", core.carry_deleted(path, old, True))
            except Exception:
                log_exc("delete again after adding")
        from .tool import remember_mod
        remember_mod(path)
        self._mark_installed()
        later(NOTIFY_DELAY_MS, lambda: self._notify_when_idle(target, select=True, downloads=True))
        if rep["skipped"]:
            skipped = rep["skipped"]
            later(NOTIFY_DELAY_MS, lambda: tell_skipped(self._parentWidget(), skipped))
        return mobase.InstallResult.CANCELED

    def _add_to_plain(self, name, path, new, source, chosen):
        """_add_options for a mod without options: its files are made its first option, then the options are added.
        The result of apply_options, or None (after telling the user) if it failed: the mod is then as it was."""
        made = False
        try:
            core.first_option(path, name, core.new_state_tag(core.used_tags(self._organizer.modsPath())))
            made = True
            rep = core.apply_options(path, core.add_options(path, new, source, chosen))
            log("add: the mod had no options, its files are now the option", repr(name))
            return rep
        except Exception as e:
            log_exc("add to a mod without options")
            if made:
                core.undo_first_option(path, name)
            QtWidgets.QMessageBox.warning(self._parentWidget(), "Fluffylike", tr(
                "A file of this mod is in use by another program (usually the game). Close it and try again.")
                if isinstance(e, PermissionError) else
                tr("The options could not be added. The mod was left as it was."))
            return None

    def _guesses(self, name, found=None, with_variants=True):
        """Names this archive itself suggests: bundle name, Nexus file name, the name of a lone option, MO2's guess
        and the other candidates MO2 holds. The name of the installed mod MO2 points to is left out: MO2 pre-fills
        the guess with it whenever an installed mod has the same Nexus id, and one Nexus page can hold several
        different mods. A lone option's name comes after the Nexus file name since it is often decorated
        (e.g. 'Ver.R ---Basic Textures---')."""
        cur = (self._current_name or "").strip().lower()
        out = [self._bundle_name(found, lone=False) if found is not None else "", self._file_name or ""]
        if found is not None:
            out.append(self._bundle_name(found))
        out.append(str(name))
        if with_variants:
            try:
                out += sorted(name.variants(), key=core.natural_key)
            except Exception:
                log_exc("name variants")
        return [n for n in out if n and n.strip().lower() != cur]

    def _same_file(self):
        """The installed mod that was installed from an earlier version of the same Nexus file. None if none.

        MO2 writes the archive a mod was installed from into its meta.ini (installationFile). The Nexus file name
        in front of '<Nexus id> <version> <date>' stays the same across versions even when the user renamed the
        mod. Only taken when the Nexus id matches and exactly one mod matches.

        Also fills self._other_files: lowercase names of installed mods from the same Nexus page but another file.
        Those are different mods (e.g. an add-on pack that uses the main mod's bundle name), so they are never
        taken as the same mod and their names go to the end of the name candidates.
        """
        self._other_files = set()
        if self._nexus_id <= 0:
            return None
        keys = set(k.strip().lower() for k in (core.nexus_file_name(self._archive_file, self._nexus_id),
                                                self._file_name) if k and k.strip())
        if not keys:
            return None
        hits = []
        others = set()
        try:
            ml = self._organizer.modList()
            for mod_name in ml.allMods():
                mod = ml.getMod(mod_name)
                if not _real_mod(mod):
                    continue
                try:
                    if int(mod.nexusId()) != self._nexus_id:
                        continue
                except Exception:
                    continue
                meta = os.path.join(mod.absolutePath(), "meta.ini")
                if not os.path.isfile(meta):
                    continue
                inst = QtCore.QSettings(meta, QtCore.QSettings.Format.IniFormat).value("installationFile")
                old = core.nexus_file_name(os.path.basename(str(inst or "")), self._nexus_id)
                if old and old.strip().lower() in keys:
                    hits.append(mod_name)
                elif old:
                    others.add(mod_name.strip().lower())
        except Exception:
            log_exc("same_file")
            return None
        self._other_files = others
        log("same Nexus file as", hits, "| keys", sorted(keys), "| other files of the page", sorted(others))
        return hits[0] if len(hits) == 1 else None

    def _other_paks(self, same):
        """Paks the other enabled mods send to pak_mods, as the options window counts them when options are changed.
        An update replaces the same mod, so its current paks are not counted."""
        try:
            from .tool import other_paks
            return other_paks(self._organizer, same)
        except Exception:
            log_exc("other paks")
            return 0

    def _armor_info(self, same):
        """(names, others) for the armor line of the options window; the mod this archive replaces is left out."""
        try:
            from .tool import armor_info
            return armor_info(self._organizer, same)
        except Exception:
            log_exc("armor info")
            return None

    def _same_mod(self, name, found):
        """Find the installed mod to treat as the same mod as this archive (update or reinstall). None if none.

        The name alone misses a mod that was installed under a name of the user's choice, or a new version of
        a mod from outside Nexus. So name, Nexus id, bundle name (nameasbundle) and overlapping option names are
        weighed together (core.match_installed). The mod MO2 points to only counts when its options match.
        A mod installed from the same Nexus file (_same_file) comes before all of that.
        """
        # reading every installed mod can take seconds the first time after the PC starts: an hourglass meanwhile
        QtWidgets.QApplication.setOverrideCursor(QtGui.QCursor(QtCore.Qt.CursorShape.WaitCursor))
        try:
            return self._find_same_mod(name, found)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()

    def _find_same_mod(self, name, found):
        t0 = time.perf_counter()
        by_file = self._same_file()
        if by_file:
            return by_file
        try:
            t1 = time.perf_counter()
            t_read = 0.0            # time reading the mods' option folders, the rest of the loop is asking MO2
            ml = self._organizer.modList()
            installed = []
            for mod_name in ml.allMods():
                mod = ml.getMod(mod_name)
                if not _real_mod(mod):
                    continue
                if mod_name.strip().lower() in self._other_files:
                    continue        # another file of the same Nexus page: a different mod
                try:
                    path = mod.absolutePath()
                    t_start = time.perf_counter()
                    bundles, keys = core.installed_identity(path)
                    t_read += time.perf_counter() - t_start
                except Exception:
                    continue
                if not bundles and not keys:
                    continue
                try:
                    nexus = int(mod.nexusId())
                except Exception:
                    nexus = 0
                installed.append((mod_name, bundles, keys, nexus))
            t2 = time.perf_counter()
            new_bundles, new_keys = core.option_identity([o for o, _e in found])
            cand = core.match_installed(self._guesses(name, found), new_bundles, new_keys, installed, self._nexus_id)
            t3 = time.perf_counter()
            log("same mod as", repr(cand), "| guessed", str(name))
            log("same mod timing | same file %.2fs | mods %d: loop %.2fs (reading folders %.2fs) | match %.2fs"
                % (t1 - t0, len(installed), t2 - t1, t_read, t3 - t2))
            return cand
        except Exception:
            log_exc("same_mod")
        return None

    def _name_candidates(self, name, dirs, found=None, same=None):
        """Suggested names for the name row. The first is the default.

        Order: the installed mod found to be the same mod, the bundle name from modinfo.ini, the Nexus file name,
        the name of a lone option, the name guessed by MO2, the wrapper folder names in the archive, the other candidates MO2 holds, and last
        the installed mod MO2 pointed to (unless it was found to be the same mod).
        Names of installed mods from another file of the same Nexus page (_same_file) are moved to the end, so an
        add-on pack that uses the main mod's bundle name does not default to the main mod.
        """
        own = self._guesses(name, found, with_variants=False)
        rest = [n for n in self._guesses(name, found) if n not in own]
        cands = core.name_candidates([same or ""] + own + core.wrapper_names(dirs) + rest + [self._current_name or ""])
        other = [n for n in cands if n.strip().lower() in self._other_files]
        return [n for n in cands if n not in other] + other

    @staticmethod
    def _set_name(name, chosen):
        if chosen:
            name.update(chosen, mobase.GuessQuality.USER)

    def _choose(self, name, found):
        """Choose the name and the options to turn on. Returns the folder names, or None if cancelled."""
        options = [o for o, _e in found if o.kind == "option"]
        start = [options[0].folder] if len(options) == 1 else []
        dirs = [o.archive_dir for o, _e in found]
        same = self._same_mod(name, found)
        cands = self._name_candidates(name, dirs, found, same)
        log("name candidates", cands)
        others = self._other_paks(same)
        log("paks of the other enabled mods", others, "| replacing", same)
        dlg = OptionsDialog(cands[0] if cands else str(name), [o for o, _e in found], start, self._parentWidget(),
                            other_paks=others,
                            names=(cands, self._installed_names(), self._adds(found, same)),
                            previous=self._previous_enabled, added=self._added_names,
                            deleted=self._deleted_of, versions=self._versions, armors=self._armor_info(same),
                            moved=self._moved_gear)
        # take the values out first, then delete the window (otherwise it stays until MO2 closes)
        ok = run_dialog(dlg)
        chosen = dlg.mod_name() if ok else ""
        enabled = dlg.enabled() if ok else None
        self._add_to = dlg.add_to() if ok else None
        replace = dlg.name_row.existing() if ok else None
        keep = bool(ok and dlg.keep_added())
        again = bool(ok and dlg.delete_again())
        dlg.deleteLater()
        if not ok:
            return None
        self._add_again = None
        if self._add_to and again:
            # the full names as the mod lists them (deleted_from gives them as named in this archive)
            mod = self._organizer.modList().getMod(self._add_to)
            self._add_again = core.deleted_options(mod.absolutePath()) if mod is not None else None
            log("add: delete again", self._add_again)
        if replace:
            self._preview = self._read_preview(replace)
            self._order = self._read_order(replace)
            # read now: MO2 removes the old mod folder before the new version is put in place
            old = self._deleted_of(replace)
            if old:
                self._carry = (old, again)
                log("deleted options of", replace, old, "| delete again", again)
        if keep and not self._stash_added(replace):
            return None
        self._set_name(name, chosen)
        if replace:
            self._answer_replace()
        return enabled

    def _ask_name(self, name, root, found=None):
        """Ask for the name of a mod without options (or with a lone option, given in found). False if cancelled."""
        same = self._same_mod(name, found) if found else self._same_file()
        cands = self._name_candidates(name, [root], found, same)
        log("name candidates", cands)
        dlg = NameDialog(cands, self._installed_names(), self._parentWidget(),
                         adds=self._adds(found, same) if found else None, added=self._added_names,
                         versions=self._versions, moved=self._moved_gear)
        ok = run_dialog(dlg)
        chosen = dlg.mod_name() if ok else ""
        self._add_to = dlg.add_to() if ok else None
        replace = dlg.name_row.existing() if ok else None
        keep = dlg.name_row.existing() if ok and dlg.keep_added() else None
        dlg.deleteLater()
        if not ok:
            return False
        if replace:
            self._preview = self._read_preview(replace)
            self._order = self._read_order(replace)
        if keep and not self._stash_added(keep):
            return False
        self._set_name(name, chosen)
        if replace:
            self._answer_replace()
        return True

    REPLACE_WATCH_MS = 300
    REPLACE_WATCH_TICKS = 200        # up to 60 seconds; stopped once installation ends

    def _answer_replace(self):
        """The user installs under the name of an installed mod (the OK button said Replace): when MO2 asks what to do
        with the installed mod, press Replace for them (Merge would keep old files and options). The question's window
        and button are found by their class and object names (QueryOverwriteDialog, ...Replace...), so the language
        does not matter. Watching stops when the installation ends."""
        self._stop_replace()
        # first choice: catch the window as it is shown, make it transparent and answer, so it is not seen;
        # the timer below stays as a fallback in case the show is missed
        self._replace_filter = _ReplaceOnShow(self._press_replace)
        QtWidgets.QApplication.instance().installEventFilter(self._replace_filter)
        state = {"left": self.REPLACE_WATCH_TICKS}
        timer = QtCore.QTimer()
        timer.setInterval(self.REPLACE_WATCH_MS)

        def tick():
            try:
                state["left"] -= 1
                if state["left"] <= 0:
                    self._stop_replace()
                    return
                for w in QtWidgets.QApplication.topLevelWidgets():
                    if w.isVisible() and self._press_replace(w, "timer"):
                        return
            except Exception:
                log_exc("answer replace")
                self._stop_replace()
        timer.timeout.connect(tick)
        self._replace_timer = timer
        timer.start()

    def _press_replace(self, w, how):
        """If w is MO2's "already installed" question, press its Replace button and stop watching. True if pressed."""
        if not isinstance(w, QtWidgets.QDialog) or "overwrite" not in w.metaObject().className().lower():
            return False
        for b in w.findChildren(QtWidgets.QAbstractButton):
            if "replace" in b.objectName().lower():
                self._stop_replace()
                log("install: answered Replace for the installed mod |", how)
                b.click()
                return True
        return False

    def _stop_replace(self):
        timer, self._replace_timer = self._replace_timer, None
        if timer is not None:
            timer.stop()
            timer.deleteLater()
        flt, self._replace_filter = self._replace_filter, None
        if flt is not None:
            QtWidgets.QApplication.instance().removeEventFilter(flt)
            flt.deleteLater()

    def _paths_fit(self, name, final_tree):
        """Before anything is extracted: if a file would get a path longer than Windows handles, say so and let the
        user shorten the mod name. False if the user cancelled."""
        rels = [e.path("/") for e in self._file_entries(final_tree)]
        mods_dir = self._organizer.modsPath()
        while True:
            length, path = core.longest_path(mods_dir, str(name), rels)
            if length <= core.MAX_PATH_CHARS:
                return True
            over = length - core.MAX_PATH_CHARS
            log("install: path too long", length, path)
            text = tr("Some file paths are too long for Windows (longest %d characters, limit %d).") % (
                length, core.MAX_PATH_CHARS)
            can_rename = over < len(str(name).strip())
            if can_rename:
                text += "\n" + tr("Shorten the mod name by %d characters, or move MO2 to a shorter folder.") % over
            else:
                text += "\n" + tr("Move MO2 to a shorter folder.")
            box = QtWidgets.QMessageBox(self._parentWidget())
            box.setIcon(QtWidgets.QMessageBox.Icon.Warning)
            box.setWindowTitle("Fluffylike")
            box.setText(text)
            rename = box.addButton(tr("Change name"), QtWidgets.QMessageBox.ButtonRole.AcceptRole) \
                if can_rename else None
            as_is = box.addButton(tr("Install as is"), QtWidgets.QMessageBox.ButtonRole.DestructiveRole)
            box.addButton(tr("Cancel"), QtWidgets.QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(rename or as_is)
            box.exec()
            clicked = box.clickedButton()
            if clicked is as_is:
                log("install: path too long, installed as is")
                return True
            if rename is None or clicked is not rename:
                return False
            dlg = NameDialog([str(name)], self._installed_names(), self._parentWidget())
            ok = run_dialog(dlg)
            chosen = dlg.mod_name() if ok else ""
            replace = dlg.name_row.existing() if ok else None
            dlg.deleteLater()
            if not ok:
                return False
            self._set_name(name, chosen)
            if self._keep_dir:
                # the mod the added options were set aside from is no longer replaced and keeps them
                log("keep: name changed, copy dropped")
                self._drop_keep()
            if self._carry:
                # the deleted options were read from the mod that was to be replaced; the new name is another mod
                log("deleted options: name changed, not carried", self._carry[0])
                self._carry = None
            self._preview = self._read_preview(replace) if replace else None
            self._order = self._read_order(replace) if replace else []
            if replace:
                self._answer_replace()
            else:
                self._stop_replace()

    @staticmethod
    def _lift_pak_mods(tree):
        """Take the paks directly in the pak_mods folder of an option (or plain mod) out of it, so they are handled like
        paks lying outside: counted as paks, and sent to pak_mods in MO2's order, where two of the same name both load.
        Anything else in that folder stays. Returns the number of paks moved."""
        moved = 0
        try:
            d = tree.find(core.PAK_FOLDER)
            if d is None or not d.isDir():
                return 0
            taken = set(e.name().lower() for e in tree)
            paks = [e for e in d if e.isFile() and e.name().lower().endswith(".pak")]
            for e in sorted(paks, key=lambda e: core.natural_key(e.name())):
                old = e.name()
                new = core.free_pak_name(old, taken)
                tree.move(e, new)
                taken.add(new.lower())
                moved += 1
                log("install: pak taken out of pak_mods", old, "->", new)
            if moved and not list(d):
                d.detach()
        except Exception:
            log_exc("lift pak_mods (install)")
        return moved

    @staticmethod
    def _strip_numbered(tree):
        """Install the numbered paks (re_chunk_000...patch_NNN.pak) at the top of the folder under plain names.

        The latest REFramework does not load such names. Under a plain name we add them to pak_mods ourselves.
        """
        try:
            entries = [e for e in tree if e.isFile()]
            taken = set(e.name().lower() for e in tree)
            for e in sorted(entries, key=lambda e: core.natural_key(e.name())):
                old = e.name()
                if not core.is_numbered_pak_name(old):
                    continue
                new = core.plain_pak_name(old, taken)
                tree.move(e, new)
                taken.add(new.lower())
                log("install: numbered pak renamed", old, "->", new)
        except Exception:
            log_exc("strip numbered (install)")

    def _keep_extras(self, tree, new_tree, tag):
        """Keep the archive's files outside every option (README, preview images, anything else) in
        fo.mohidden/<tag>/extras, under their archive paths. They are not deployed (Fluffy Mod Manager does not install
        them either), but stay where the user can open them. Called after the options were merged out of tree."""
        moved = 0
        for e in self._file_entries(tree):
            path = e.path("/")
            try:
                new_tree.move(e, core.OPTIONS_DIR + "/" + tag[:6] + "/" + core.EXTRAS_NESTED + "/" + path)
                moved += 1
            except Exception:
                log_exc("keep extras " + path)
        if moved:
            log("install: files outside the options kept in", core.OPTIONS_DIR + "/" + tag[:6] + "/" + core.EXTRAS_NESTED,
                moved)

    @staticmethod
    def _drop_states(tree):
        """Throw away state files that came inside the archive (mo2_options/_state*.json at the top, or one level
        down: fo.mohidden/<tag>/). They belong to someone else's folder, and their list of files would be removed
        when options change."""
        try:
            for name in core.OPTIONS_DIRS:
                d = tree.find(name)
                if d is None or not d.isDir():
                    continue
                for folder in [d] + [e for e in list(d) if e.isDir()]:
                    for e in list(folder):
                        n = e.name().lower()
                        if e.isFile() and n.startswith("_state") and n.endswith(".json"):
                            log("install: dropped state file from the archive", e.name())
                            e.detach()
        except Exception:
            log_exc("drop states")

    def install(self, name, tree, version, nexus_id):
        try:
            try:
                self._nexus_id = int(nexus_id)
            except Exception:
                self._nexus_id = 0
            paths = [e.path("/") for e in self._file_entries(tree)]
            if core.has_fomod(paths):
                return mobase.InstallResult.NOT_ATTEMPTED
            if not core.find_option_dirs(paths):
                roots = core.find_content_roots(paths)
                if not roots:
                    return mobase.InstallResult.NOT_ATTEMPTED
                if len(roots) == 1:
                    # plain mod (game folder layout as is, or only paks): strip the wrapper folder and install as is
                    self._new_version = str(version or "")      # MO2's own (no modinfo.ini), for the update title
                    if not self._ask_name(name, roots[0]):
                        return mobase.InstallResult.CANCELED
                    log("install plain", str(name), "root", repr(roots[0]))
                    self._plain = True
                    if not roots[0]:
                        self._lift_pak_mods(tree)
                        self._strip_numbered(tree)
                        self._drop_states(tree)
                        return tree if self._paths_fit(name, tree) else mobase.InstallResult.CANCELED
                    new_tree = tree.createOrphanTree()
                    new_tree.merge(tree.find(roots[0]))
                    self._lift_pak_mods(new_tree)
                    self._strip_numbered(new_tree)
                    self._drop_states(new_tree)
                    return new_tree if self._paths_fit(name, new_tree) else mobase.InstallResult.CANCELED
            found = self._read_options(tree)
            if found is None:
                return mobase.InstallResult.CANCELED
            if not found:
                return mobase.InstallResult.NOT_ATTEMPTED
            self._suggest_name(name, found)
            if not str(version or "").strip() or core.is_date_version(version):     # MO2 passes its made-up date
                self._version = core.options_version([o for o, _e in found])
            log("install | MO2 version", repr(version), "| modinfo version", repr(self._version))
            self._new_version = self._version or str(version or "")
            if core.asks_name_only([o for o, _e in found]):
                # a lone option without an image leaves nothing to choose or look at (with an image the option window
                # shows it, so the user can look before installing): only the name is asked, and it is installed like any
                # option mod (in mo2_options, turned on). Left at the top of the mod folder, its modinfo.ini and
                # image would be files of the same path in every such mod, and MO2 marks those as conflicts
                opt, _entry = found[0]
                if not self._ask_name(name, opt.archive_dir.rstrip("/"), found):
                    return mobase.InstallResult.CANCELED
                chosen = [opt.folder]
                log("install lone option", str(name), "folder", repr(opt.archive_dir))
            else:
                chosen = self._choose(name, found)
            if chosen is None:
                return mobase.InstallResult.CANCELED
            if self._add_to:
                return self._add_options(found, chosen)
            new_tree = tree.createOrphanTree()
            tag = core.new_state_tag(core.used_tags(self._organizer.modsPath()))
            dirs = core.storage_names([opt.folder for opt, _e in found], tag)
            for opt, entry in found:
                self._strip_numbered(entry)          # each option's numbered paks, as for a plain mod
                new_tree.addDirectory(core.OPTIONS_DIR + "/" + tag[:6] + "/" + dirs[opt.folder]).merge(entry)
            self._keep_extras(tree, new_tree, tag)
            if not self._paths_fit(name, new_tree):
                return mobase.InstallResult.CANCELED
            self._pending = chosen
            self._store = (tag, {d: f for f, d in dirs.items()})
            log("install", str(name), "options", len(found), "chosen", chosen, "| storage tag", tag[:6])
            if self._version:
                # handed back with the result, MO2 creates the mod with it and shows it at once (set after the
                # installation, it stayed hidden until a refresh). _set_version still fills it if MO2 kept its date.
                return mobase.InstallResult.SUCCESS, new_tree, self._version, nexus_id
            return new_tree
        except Exception:
            log_exc("install")
            return mobase.InstallResult.FAILED
