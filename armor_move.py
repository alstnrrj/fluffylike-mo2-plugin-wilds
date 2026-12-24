# -*- coding: utf-8 -*-
"""Move armor: put the files an armor mod has for one armor (its number and body) onto another armor.

No window code here (armor_move_ui.py). What it does:
  scan()         the rows of a mod: one per armor number and body, with the files that belong to it
  target_info()  what is known about moving a row to another armor (physics the same or not, missing pieces, slinger, in use)
  plan()         the files to rename, copy and set aside, option by option
  apply()        does it on copies of the options, swaps them in and deploys the enabled options again
  undo()         puts everything back from what apply() wrote down
  row_undo()     the rows that can be put back alone, and the rows that must go back with each
  undo_lines()   puts those rows back (and the ones that must go with them)
  can_move()     whether the mod gets the menu entry at all (file paths only, so it is quick)

A file belongs to the armors whose own game prefab uses it (armor_refs.json, built by dev\\build_armor_refs.py):
a file under ch02 is often used by the female prefab too, and a gamma armor borrows physics files of its base
armor. A file the table does not know (a texture, a hair adjust file, a new name) goes by its folder. A file the
mod's own prefab or material points to goes with that prefab's row.
"""
import json
import os
import re
import shutil
import struct
import uuid

from . import core

REFS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "armor_refs.json")    # dev\build_armor_refs.py
STATE_KEY = "armor_move"                        # in Fluffylike's state file: what was moved, to put it back
RECORD_DIR = "fluffylike_armor_move.mohidden"   # in a mod Fluffylike did not install: the same, and the files set aside
RECORD_FILE = "record.json"
STASH_DIR = "armor_move"                        # in the extras folder of a Fluffylike mod: the files set aside
WORK_DIR = "fluffylike_armor_move"              # next to the mods folder while applying; removed after
TOP = ""                                        # the root of a mod Fluffylike did not install: the mod folder itself

PIECES = {"arm": "1", "body": "2", "helm": "3", "leg": "4", "waist": "5", "slinger": "6"}
PIECE_NAMES = {"1": "Arm", "2": "Body", "3": "Helm", "4": "Leg", "5": "Waist", "6": "Slinger"}   # the game's folders
INNERWEAR = ("002_000", "002_001", "002_100", "002_101")    # Innerwear α/β: shown where no armor is worn
PHYSICS = ("chain2", "clsp", "jcns", "gpuc", "jntexprgraph")    # jntexprgraph: joints that follow others (a skirt)
JUDGED = PHYSICS + ("sfur",)        # what physics_same compares: a prefab that does not point to the fur shows none
KIND_MODEL, KIND_HAIR, KIND_AVP = "model", "hair", "avp"
# what a file is, for the Kind column (a row's kind is one of the three above; its files are of these seven)
KIND_MATERIAL, KIND_PHYSICS, KIND_PREFAB, KIND_DATA = "material", "physics", "prefab", "data"
FILE_KINDS = (KIND_MODEL, KIND_MATERIAL, KIND_PHYSICS, KIND_PREFAB, KIND_HAIR, KIND_AVP, KIND_DATA)
_BACKUP = re.compile(r"(\.bak\d*)+$")       # a copy a patch tool left ("x.mdf2.45.bak0"): the kind of its original
# a row's own warnings; the physics on the armor picked (physics_same) and the innerwear are told by the window
WARN_OUTFITS, WARN_OLD_CHAIN = "outfits", "old_chain"

_PREFAB = re.compile(r"^natives/stm/gamedesign/equip/_prefab/armor/(female|male)/(\d{3})/(\d{3})/(.+)$")
_MODEL = re.compile(r"^natives/stm/(?:streaming/)?art/model/character/((?:ch|mh)0[23])/(\d{3})/(\d{3})/(.+)$")
_DATA = "reframework/data/"
_VERSION = re.compile(r"\.\d+$")
_EDITED = re.compile(r"\.(pfb|user|mdf2)\.\d+$")
_TEXT = re.compile(rb"(?:[A-Za-z0-9_.\-/@]\x00){8,}")
_PART_NAME = re.compile(r"((?:ch|mh)0([23]))_\d{3}_\d{3}(\d)$", re.I)
_AVP_NAME = re.compile(r"^\d{3}_\d{3}_avp\.user(\.\d+)?$")
_MALE_AVP = re.compile(r"^gamedesign/equip/_prefab/armor/male/(\d{3})/(\d{3})/(\d{3})_(\d{3})_avp\.user$")


class InUse(Exception):
    """Files of the mod are held by another program (the running game). Nothing was changed."""


class OtherMoves(Exception):
    """The mod has moves of the other feature ("Move armor" or "Move hairstyle") that are not put back. A helm's hair
    adjust file has the helm and the hairstyle in its name, and each feature's records name the files as it left
    them, so one mod takes one feature at a time. Nothing was changed."""


class Store(object):
    """Where a feature keeps its records and the files it set aside, and its folder while applying."""

    def __init__(self, state_key, record_dir, stash_dir, work_dir):
        self.state_key = state_key
        self.record_dir = record_dir
        self.stash_dir = stash_dir
        self.work_dir = work_dir


ARMOR = Store(STATE_KEY, RECORD_DIR, STASH_DIR, WORK_DIR)
HAIR = Store("hair_move", "fluffylike_hair_move.mohidden", "hair_move", "fluffylike_hair_move")   # hair_move.py
STORES = (ARMOR, HAIR)             # the features of which a mod takes one at a time (OtherMoves)
# weapon_move.py. Not in STORES: a weapon's files share nothing with an armor's or a hairstyle's, so its moves neither
# wait for theirs nor make them wait (user, 2026-12-21)
WEAPON = Store("weapon_move", "fluffylike_weapon_move.mohidden", "weapon_move", "fluffylike_weapon_move")


# ---------------------------------------------------------------- the game's own prefabs

_refs = {}
HIDE_HAIR = "hide_hair"


def load_refs(path=None):
    """{"slots": {armor: {body: {piece: [model paths]}}}, "female_avp": {armor: armor},
    "owners": {model path: {(armor, body)}}, "hair": {hair adjust folder: {(armor, body)}}} from armor_refs.json
    (read once). Empty if it cannot be read. The hair adjust files of a helm sit in one folder (under ch02) that
    both bodies' lists name: slots[armor][body]["hair"] gives the folders. slots[armor][body]["hide_hair"] is 1 where
    the avp hides the hair under the helm."""
    path = path or core.table_path(REFS)
    if path not in _refs:
        table = {"slots": {}, "female_avp": {}, "owners": {}, "hair": {}}
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            table["slots"] = data["slots"]
            table["female_avp"] = data.get("female_avp") or {}
            for armor, bodies in data["slots"].items():
                for body, pieces in bodies.items():
                    for piece, refs in pieces.items():
                        if piece == HIDE_HAIR:
                            continue
                        for r in refs:
                            table["hair" if piece == "hair" else "owners"].setdefault(r, set()).add((armor, body))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            table = {"slots": {}, "female_avp": {}, "owners": {}, "hair": {}}
        _refs[path] = table
    return _refs[path]


def targets(body, refs=None):
    """The armors a row of this body can move to: every armor the game has a prefab or avp for on that body."""
    refs = refs or load_refs()
    return sorted(a for a, bodies in refs["slots"].items() if bodies.get(body))


# ---------------------------------------------------------------- telling files apart

class FileInfo(object):
    """One file path of the mod (the same path in several options is one file)."""

    def __init__(self, key):
        self.key = key              # lowercase relative path ("natives/stm/art/...")
        self.area = None            # "model" (art/model/character/chNN), "prefab" (the armor prefab folder), "data"
        self.body = None            # "F"/"M" by the path (ch03, mh03, Female / ch02, mh02, Male)
        self.nums = None            # ("021", "301"): the armor folder it sits in
        self.piece = None           # "1".."6", "avp" or None
        self.ref = None             # how a prefab writes it: "ch03/021/301/3/ch03_021_3013.mesh" (model files)
        self.where = {}             # root -> the relative path as written there
        self.lines = set()          # the rows it belongs to: {(armor, body)}
        self.weak = False           # its row was only guessed from the folder (no game prefab uses the file)

    @property
    def armor(self):
        return "%s_%s" % self.nums if self.nums else None

    @property
    def edited(self):
        """Whether the paths written inside it are changed along (prefab, user and material files)."""
        return self.area in ("model", "prefab") and bool(_EDITED.search(self.key))

    @property
    def hair(self):
        return self.area == "model" and ("/hair/" in self.key or "hairadjust" in self.key)


def classify(key):
    """A FileInfo for a lowercase relative path, or None when the path is not an armor's."""
    m = _PREFAB.match(key)
    if m:
        f = FileInfo(key)
        f.area, f.body, f.nums = "prefab", "F" if m.group(1) == "female" else "M", (m.group(2), m.group(3))
        rest = m.group(4)
        if "/" in rest:
            f.piece = PIECES.get(rest.split("/")[0])
        elif _AVP_NAME.match(rest):
            f.piece = "avp"
        return f
    m = _MODEL.match(key)
    if m:
        f = FileInfo(key)
        code, s, v, rest = m.groups()
        f.area, f.body, f.nums = "model", "F" if code.endswith("3") else "M", (s, v)
        first = rest.split("/")[0]
        if "/" in rest and len(first) == 1 and first.isdigit():
            f.piece = first
        f.ref = _VERSION.sub("", "%s/%s/%s/%s" % (code, s, v, rest))
        return f
    if key.startswith(_DATA):
        f = FileInfo(key)
        f.area = "data"
        return f
    return None


def _written(key):
    """A file path as a prefab or material writes it: no natives/stm, no streaming/, no version at the end."""
    k = key[len("natives/stm/"):] if key.startswith("natives/stm/") else key
    if k.startswith("streaming/"):
        k = k[len("streaming/"):]
    return _VERSION.sub("", k)


def texts(data):
    """[(byte offset, text)] of the path-like UTF-16 texts inside a prefab, user or material file."""
    out = []
    for m in _TEXT.finditer(data):
        t = m.group().decode("utf-16le")
        if "/" in t:
            out.append((m.start(), t))
    return out


def renumber(path, old, new):
    """A model or prefab path (file path or the text inside a file, either case) with the armor numbers old
    ("021", "301") replaced by new: the two folders after ch03/ch02/mh03/mh02 or Female/Male, and the armor number
    in the file name (ch03_021_3013, 021_301_avp). Same length. Other numbers are left alone."""
    head, sep, base = path.rpartition("/")
    head = re.sub(r"((?:^|/)(?:(?:ch|mh)0[23]|female|male)/)%s/%s(?=/|$)" % old,
                  lambda m: "%s%s/%s" % ((m.group(1),) + tuple(new)), head, count=1, flags=re.I)
    base = re.sub(r"(^|(?<=ch02_)|(?<=ch03_)|(?<=mh02_)|(?<=mh03_))%s_%s" % old, "%s_%s" % tuple(new), base,
                  flags=re.I)
    return head + sep + base


def _token(body, nums):
    """The part name of an armor on a body, as REFramework data files are named: ch03_008_001 (then the piece)."""
    return re.compile(r"(?<![a-z0-9])((?:ch|mh)0%s)_%s_%s(?=\d?(?![0-9]))" % (("3" if body == "F" else "2",) + nums),
                      re.I)


def renumber_data(path, body, old, new):
    """A reframework/data path (or the text of a json there) with the part names of old on that body replaced."""
    return _token(body, old).sub(lambda m: "%s_%s_%s" % ((m.group(1),) + tuple(new)), path)


# ---------------------------------------------------------------- the rows of a mod

class Line(object):
    """One row: an armor number and a body, and the mod's files that belong to it."""

    def __init__(self, armor, body):
        self.armor = armor
        self.body = body
        self.files = []             # keys, sorted
        self.kind = KIND_MODEL
        self.parts = []             # what its files are, for the Kind column: [(FILE_KINDS kind, files, a name)]
        self.pieces = []            # "1".."6" the files are for
        self.warnings = []          # WARN_*
        self.in_pak = False         # a pak of the mod changes this armor too (those files cannot be moved)
        self.movable = True         # False: only in a pak
        self.off = False            # every file of it is in options that are turned off

    @property
    def key(self):
        return (self.armor, self.body)

    @property
    def nums(self):
        return tuple(self.armor.split("_"))


class Scan(object):
    def __init__(self, mod_path):
        self.mod_path = mod_path
        self.managed = core.is_managed(mod_path)
        self.roots = {}             # root -> its folder (root: the option's folder name in the storage, or TOP)
        self.names = {}             # root -> option name
        self.files = {}             # key -> FileInfo
        self.lines = {}             # (armor, body) -> Line
        self._written = {}          # path as written in a file -> [keys]
        self._texts = {}            # (root, key) -> texts of the file
        self.hide_hair = {}         # row -> whether its own avp hides the hair (_own_hide_hair)

    def rows(self):
        return [self.lines[k] for k in sorted(self.lines)]

    def read(self, root, key):
        hit = self._texts.get((root, key))
        if hit is None:
            try:
                with open(os.path.join(self.roots[root], self.files[key].where[root]), "rb") as fh:
                    hit = texts(fh.read())
            except OSError:
                hit = []
            self._texts[(root, key)] = hit
        return hit

    def find(self, written):
        """The mod's files a path written inside a file points to (text as written, any case, maybe '@' first)."""
        return [self.files[k] for k in self._written.get(written.lstrip("@").lower(), ())]

    def edits(self, op, data):
        """The texts to change inside a file that moves (see edits)."""
        return edits(self, op, data)


def mod_roots(mod_path):
    """({root: folder}, {root: option name}): the option folders of a Fluffylike mod, or the mod folder itself."""
    if not core.is_managed(mod_path):
        return {TOP: mod_path}, {TOP: os.path.basename(os.path.normpath(mod_path))}
    base = core.options_root(mod_path)
    table = core.option_names(mod_path)
    roots, names = {}, {}
    try:
        folders = sorted(os.listdir(base))
    except OSError:
        folders = []
    for folder in folders:
        full = os.path.join(base, folder)
        if os.path.isdir(full) and not core.is_extras(folder) and not folder.lower().endswith(".old"):
            roots[folder] = full
            names[folder] = table.get(folder, folder)
    return roots, names


def _walk(folder, seen=None):
    """Relative paths (forward slashes) of the files under natives and reframework/data of a root.
    seen {folder: files}: folders already read are taken from it, others are added, so that one look at a mod reads
    each folder once. Made for that one look and thrown away: the files may change."""
    if seen is not None and folder in seen:
        files = [rel.replace("\\", "/") for rel in seen[folder]]
        return [rel for rel in files if rel.lower().startswith(("natives/", "reframework/data/"))]
    out = []
    for top in ("natives", os.path.join("reframework", "data")):
        for dp, fn in core.walk_files(os.path.join(folder, top)):
            for f in fn:
                out.append(os.path.relpath(os.path.join(dp, f), folder).replace("\\", "/"))
    if seen is not None:
        seen[folder] = out
    return out


def _gather(mod_path):
    """Scan with the files found and nothing worked out yet."""
    sc = Scan(mod_path)
    sc.roots, sc.names = mod_roots(mod_path)
    for root, folder in sc.roots.items():
        for rel in _walk(folder):
            key = rel.lower()
            f = sc.files.get(key)
            if f is None:
                f = classify(key)
                if f is None:
                    continue
                sc.files[key] = f
            f.where[root] = rel
    for key, f in sc.files.items():
        if f.area in ("model", "prefab"):
            sc._written.setdefault(_written(key), []).append(key)
    return sc


def _game_uses(f, owners):
    """Whether the game reads this file for an armor without the mod's help: a prefab or avp, or a model file a
    game prefab points to."""
    return f.area == "prefab" or (f.area == "model" and f.ref in owners)


def can_move(mod_path, seen=None):
    """Whether "Move armor" is offered for a mod: it has armor files the game uses, and is not Mangie's
    Essentials (fixes for many armors). A mod of hair adjust files only, or textures only, has nothing to move.
    Also while a change can be put back: the files may be at an armor that does not use them.
    Only file paths are read (seen: see _walk)."""
    try:
        if core.is_managed(mod_path) and core.is_essentials(mod_path):
            return False
        owners = load_refs()["owners"]
        roots, _names = mod_roots(mod_path)
        for folder in roots.values():
            for rel in _walk(folder, seen):
                f = classify(rel.lower())
                if f is not None and _game_uses(f, owners):
                    return True
    except OSError:
        pass
    return bool(history(mod_path))


def _assign(armor_files, refs):
    """Give each armor file (model and prefab FileInfo) the rows it belongs to, by its path and the game's prefabs
    alone (no file is read)."""
    owners, hair = refs["owners"], refs.get("hair", {})
    female_avp = refs.get("female_avp", {})

    def male_avp(f):
        return f.area == "prefab" and f.piece == "avp" and f.body == "M"

    def users(f):
        """The (armor, body) whose game prefab uses the file; of a hair adjust file, those whose list names its
        folder; of a male avp, the male body and the female bodies whose avp points to it."""
        if male_avp(f):
            return set([(f.armor, "M")] + [(a, "F") for a, m in female_avp.items() if m == f.armor])
        got = owners.get(f.ref)
        if not got and f.hair:
            got = hair.get(f.ref.rsplit("/", 1)[0])
        return got or ()

    # 1. rows that are certain: the prefab folder says the armor and body; a model file one game prefab alone uses
    for f in armor_files:
        if male_avp(f):
            continue                # step 2: the female body's avp points to it, so it may be that row's
        if f.area == "prefab":
            f.lines = {(f.armor, f.body)}
        elif not f.hair and len(users(f)) == 1:
            f.lines = set(users(f))
    # (an avp alone does not make its row one of them: a mod for the female body often brings the male avp, which
    # the female one points to, and the physics files both bodies share are not meant for the male body then)
    certain = set(k for f in armor_files for k in f.lines if f.piece != "avp")
    # 2. a model file several game prefabs use (both bodies, a gamma armor and its base), the hair adjust files
    #    (one folder for both bodies) and the male avp (the female avp points to it): the certain rows among them;
    #    with none, and for a file no game prefab uses, the folder it sits in
    for f in armor_files:
        if f.lines:
            continue
        hits = set(users(f)) & certain
        if hits:
            f.lines = hits
        else:
            f.lines = {(f.armor, f.body)}
            f.weak = not users(f) and f.area != "prefab"


def spots_of(paths, refs=None):
    """{(armor, body)} the armor files among these paths ("natives/STM/...", as in a mod) change: what the armor
    line and the overlap warning name. Only the paths are looked at. In three steps:
    1. an armor that gets a model, a material or a prefab is always in it;
    2. one with physics but none of those is left out when an armor of the same first number (the gamma armor of a
       plain one, the other body) gets a model or a material: the game uses its physics for that one too;
    3. one that gets nothing but hair adjust files or an avp is left out when the files have another armor row."""
    refs = refs or load_refs()
    files = []
    for p in paths:
        f = classify(p.replace("\\", "/").lstrip("/").lower())
        if f is not None and f.area in ("model", "prefab"):
            files.append(f)
    _assign(files, refs)
    kinds = {}
    for f in files:
        for k in f.lines:
            kinds.setdefault(k, set()).add(file_kind(f))
    looks = set(a[:3] for (a, _b), got in kinds.items() if got & {KIND_MODEL, KIND_MATERIAL})
    out = set()
    for (a, b), got in kinds.items():
        if got & {KIND_MODEL, KIND_MATERIAL, KIND_PREFAB} or (KIND_PHYSICS in got and a[:3] not in looks):
            out.add((a, b))
    return out or set(kinds)


def scan(mod_path, refs=None):
    """The rows of a mod (see the top of this file)."""
    refs = refs or load_refs()
    sc = _gather(mod_path)
    armor_files = [f for f in sc.files.values() if f.area in ("model", "prefab")]
    _assign(armor_files, refs)      # steps 1 and 2
    # 3. a file the mod's own prefab or material points to goes with that row (a prefab's material, its textures)
    order = sorted(armor_files, key=lambda f: (f.area != "prefab", f.key))
    for _round in range(6):
        changed = False
        for f in order:
            if not f.edited or f.hair:          # hair adjust files point to nothing (and there are hundreds)
                continue
            for root in f.where:
                for _at, text in sc.read(root, f.key):
                    for g in sc.find(text):
                        if g is f:
                            continue
                        if g.weak:
                            g.weak = False
                            if g.lines != f.lines:
                                g.lines = set(f.lines)
                                changed = True
                        elif not f.lines <= g.lines:
                            g.lines |= f.lines
                            changed = True
        if not changed:
            break

    for f in armor_files:
        for k in f.lines:
            sc.lines.setdefault(k, Line(*k)).files.append(f.key)
    # 4. REFramework data named after a part of a row (BoneSystem/ch03_008_0012.json, ShapeKeySystem/mods/ch03_008_001/)
    for f in sc.files.values():
        if f.area != "data":
            continue
        for line in sc.lines.values():
            if _token(line.body, line.nums).search(f.key[len(_DATA):]):
                f.lines.add(line.key)
                line.files.append(f.key)

    paks = _pak_spots(sc)
    for spot in paks:
        if spot not in sc.lines:
            line = sc.lines.setdefault(spot, Line(*spot))
            line.movable = False
    on = None
    if sc.managed:
        enabled = set(core.load_state(mod_path)["enabled"])
        on = set(r for r in sc.roots if sc.names.get(r, r) in enabled or r in enabled)
    for line in sc.lines.values():
        line.files.sort()
        line.in_pak = line.key in paks
        line.off = bool(on is not None and line.files
                        and not any(r in on for k in line.files for r in sc.files[k].where))
        _describe(sc, line)
    return sc


def _pak_spots(sc):
    """The armors the mod's paks change (every option's, on or off)."""
    out = set()
    for folder in sc.roots.values():
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for n in names:
            if n.lower().endswith(".pak") and os.path.isfile(os.path.join(folder, n)):
                out |= {s for s in core.pak_spots(os.path.join(folder, n)) if core.is_armor(s)}
    return out


def file_kind(f):
    """What a file of a row is: one of FILE_KINDS. Materials: mdf2, textures and gpbf; physics: chain2, clsp, jcns,
    gpuc, jntexprgraph and uclp; anything else among the model files (the fur .sfur, ziva) counts as the model."""
    if f.area == "data":
        return KIND_DATA
    if f.piece == "avp":
        return KIND_AVP
    if f.area == "prefab":
        return KIND_PREFAB
    if f.hair:
        return KIND_HAIR
    name = _VERSION.sub("", _BACKUP.sub("", f.key.rsplit("/", 1)[-1]))
    ext = name.rsplit(".", 1)[-1]
    if ext in PHYSICS or name.endswith("_uclp.user"):
        return KIND_PHYSICS
    if ext in ("mdf2", "tex", "gpbf"):          # gpbf: material blend data, beside the textures
        return KIND_MATERIAL
    return KIND_MODEL


def _parts(sc, line):
    """[(kind, files, name)] of a row, in the order of FILE_KINDS: how many files of that kind move with the row
    (the same path in several options counts once for each) and the name of one of them, without its version."""
    found = {}
    for k in line.files:
        f = sc.files[k]
        found.setdefault(file_kind(f), []).append(f)
    out = []
    for kind in FILE_KINDS:
        if kind in found:
            # the one named: not a backup copy, an mdf2 before a texture, then by the path
            first = min(found[kind], key=lambda f: (bool(_BACKUP.search(f.key)), f.key.endswith(".tex"), f.key))
            name = sorted(first.where.values())[0].replace("\\", "/").rsplit("/", 1)[-1]
            out.append((kind, sum(len(f.where) for f in found[kind]), _VERSION.sub("", name)))
    return out


def _describe(sc, line):
    """Fill in the kind, pieces and warnings of a row."""
    line.parts = _parts(sc, line)
    files = [sc.files[k] for k in line.files if sc.files[k].area != "data"]
    if not files:
        line.kind = KIND_MODEL
        return
    if all(f.piece == "avp" for f in files):
        line.kind = KIND_AVP
    elif all(f.piece == "avp" or f.hair for f in files):
        line.kind = KIND_HAIR
    else:
        line.kind = KIND_MODEL
    line.pieces = sorted(set(f.piece for f in files if f.piece and f.piece != "avp"))
    warnings = []
    if line.kind == KIND_MODEL:
        outfits = 0
        for root in sc.roots:
            here = [f for f in files if root in f.where]
            pre = set(f.piece for f in here if f.area == "prefab" and f.piece != "avp")
            mesh = set(f.piece for f in here if f.area == "model" and ".mesh." in f.key)
            if pre & mesh:
                outfits += 1
        if outfits > 1:
            warnings.append(WARN_OUTFITS)
    keys = set(sc.files)
    if any(k.endswith(".chain2.13") and k[:-2] + "14" not in keys for k in line.files):
        warnings.append(WARN_OLD_CHAIN)
    line.warnings = warnings


def rides_along(sc, line):
    """Whether a row has no model of its own and shares files with a row that has one: an armor whose physics the
    game uses for another one too (a gamma armor and its plain one). Moving it brings no outfit anywhere, and the
    other row takes its own copies of those files along."""
    has_model = lambda l: any(p[0] == KIND_MODEL for p in l.parts)
    if has_model(line):
        return False
    mine = set(line.files)
    return any(other is not line and has_model(other) and mine.intersection(other.files) for other in sc.rows())


# ---------------------------------------------------------------- what a move does

def moved_ref(f, new):
    """A model file's path as a prefab writes it, after the file moved to armor new ("050_001")."""
    return renumber(f.ref, f.nums, tuple(new.split("_")))


PHYSICS_SAME = "same"       # the new armor uses the same kinds of physics files at the same places
PHYSICS_READ = "read"       # the mod's physics files are read there, and the new armor adds others or lacks some
PHYSICS_OFF = "off"         # a physics file of the mod is not read at the new armor
# the new armor's game prefab puts cloth physics (gpuc) on a piece the mod has no prefab for: it is made for that
# armor's own shape, and broke a mod's waist each time the game loaded it, until worn again (user, 2026-12-21)
PHYSICS_CLOTH = "cloth"
PHYSICS_DIFFERENT = (PHYSICS_OFF, PHYSICS_CLOTH)


def row_pieces(sc, line):
    """The pieces a row brings: those with a model file (not the hair settings) or the mod's own prefab."""
    files = [sc.files[k] for k in line.files]
    own = set(f.piece for f in files if f.area == "prefab" and f.piece != "avp")
    return set(f.piece for f in files if f.area == "model" and f.piece and not f.hair) | own


def missing_pieces(sc, line, new, refs=None):
    """The game's names of the row's pieces armor new has no prefab for on the row's body (["Body", "Helm"]):
    nothing wears them there, so they would not show. The slinger is told apart (target_info "no_slinger")."""
    refs = refs or load_refs()
    has = refs["slots"].get(new, {}).get(line.body, {})
    return [PIECE_NAMES.get(p, p) for p in sorted(row_pieces(sc, line) - {"6"}) if p not in has]


def physics_same(sc, line, new, refs=None):
    """How the physics of a row work on armor new: PHYSICS_SAME, PHYSICS_READ, PHYSICS_OFF, PHYSICS_CLOTH, or None
    when the row has no model piece. For a piece the mod has its own prefab for: the same, the prefab moves along. For the others
    the game's prefab of the new armor is used. The physics files the old armor's prefab pointed to are taken to
    the new number (the mod's own and the game's alike: a game file such as the .clsp is each armor's own, so its
    number always differs): off when one of the mod's files is not among those the new prefab points to, the same
    when the two sets are equal."""
    refs = refs or load_refs()
    files = [sc.files[k] for k in line.files]
    own = set(f.piece for f in files if f.area == "prefab" and f.piece != "avp")
    pieces = row_pieces(sc, line)
    if not pieces:
        return None
    mine = dict((f.ref, f) for f in files if f.area == "model")

    def physics(armor, piece):
        got = refs["slots"].get(armor, {}).get(line.body, {}).get(piece)
        if got is None:
            return None
        return set(r for r in got if r.rsplit(".", 1)[-1] in JUDGED or r.endswith("_uclp.user"))

    old, target = tuple(line.armor.split("_")), tuple(new.split("_"))
    for piece in pieces - own - {"6"}:
        if any(r.endswith(".gpuc") for r in refs["slots"].get(new, {}).get(line.body, {}).get(piece, ())):
            return PHYSICS_CLOTH
    found = PHYSICS_SAME
    for piece in pieces - own - {"6"}:
        before, after = physics(line.armor, piece), physics(new, piece)
        if before is None or after is None:
            return PHYSICS_OFF
        brought = set(moved_ref(mine[r], new) for r in before if r in mine)
        if not brought <= after:
            return PHYSICS_OFF
        if brought | set(renumber(r, old, target) for r in before if r not in mine) != after:
            found = PHYSICS_READ
    return found


# How the hair under the helm changes on another armor (hair_change): an avp hides the hair or not, each body its own
# value. Ver.R Seregios F-F, with no avp, lost its hair on Bone (F) (user, 2026-12-21).
HAIR_HIDDEN, HAIR_SHOWN = "hidden", "shown"


# the type and layout marks of app.user_data.PlayerArmorVisualParam, and where its _DispOffHear sits: all that comes
# after it has a fixed size (the same place in all 521 avp files of the game and of mods, 2026-12-24)
_AVP_TYPE, _AVP_HIDE_HAIR = (0xdbc36410, 0xcc484ce8), -188


def avp_hides_hair(data):
    """Whether an avp file (its bytes) hides the hair under the helm; None if it is not laid out as known (another
    game version)."""
    rsz = data.rfind(b"RSZ\0")
    try:
        count = struct.unpack_from("<i", data, rsz + 12)[0]
        first = struct.unpack_from("<Q", data, rsz + 24)[0]
        if rsz < 0 or count < 1 or struct.unpack_from("<II", data, rsz + first + 8 * (count - 1)) != _AVP_TYPE:
            return None
        return {0: False, 1: True}.get(data[_AVP_HIDE_HAIR])
    except (struct.error, IndexError):
        return None


def _own_hide_hair(sc, line):
    """Whether the row's own avp hides the hair: of the options turned on, or of all when none of them has one.
    None without an avp for the row's body, or when they differ or cannot be read. Read once per look."""
    if line.key not in sc.hide_hair:
        found = {}
        for k in line.files:
            f = sc.files[k]
            if f.area == "prefab" and f.piece == "avp" and f.body == line.body and _AVP_NAME.match(k.rsplit("/", 1)[-1]):
                for root, rel in f.where.items():
                    try:
                        with open(os.path.join(sc.roots[root], rel), "rb") as fh:
                            found[root] = avp_hides_hair(fh.read())
                    except OSError:
                        found[root] = None
        on = set(core.load_state(sc.mod_path)["enabled"]) if sc.managed else set()
        values = set(v for r, v in found.items() if sc.names.get(r, r) in on) or set(found.values())
        sc.hide_hair[line.key] = values.pop() if len(values) == 1 else None
    return sc.hide_hair[line.key]


def hair_change(sc, line, new, refs=None):
    """HAIR_HIDDEN or HAIR_SHOWN when the row's helm, moved to armor new, hides the hair where the old armor did not,
    or the other way round; None when nothing changes. A mod with its own avp for the row's body keeps its value (the
    avp moves along); without one, the game's avp of the new armor is used.
    A row without a helm that brings its own avp: the game's helm of the new armor is worn with the mod's value, so
    that is told when the game has the other one for that helm (hair through the helm, or none where it shows)."""
    refs = refs or load_refs()
    if line.kind != KIND_MODEL:
        return None
    slots = refs["slots"]
    if "3" not in row_pieces(sc, line):
        game = slots.get(new, {}).get(line.body, {})
        own = _own_hide_hair(sc, line)
        if own is None or "3" not in game or own == bool(game.get(HIDE_HAIR)):
            return None
        return HAIR_HIDDEN if own else HAIR_SHOWN
    if any(sc.files[k].area == "prefab" and sc.files[k].piece == "avp" for k in line.files):
        return None
    before = bool(slots.get(line.armor, {}).get(line.body, {}).get(HIDE_HAIR))
    after = bool(slots.get(new, {}).get(line.body, {}).get(HIDE_HAIR))
    if before == after:
        return None
    return HAIR_HIDDEN if after else HAIR_SHOWN


def target_info(sc, line, new, others=None, refs=None):
    """{"physics": PHYSICS_SAME/PHYSICS_READ/PHYSICS_OFF/PHYSICS_CLOTH/None, "no_slinger": the old armor has a slinger and the new one has none,
    "used": [other enabled mods that change the new armor on this body], "hair": hair_change, "missing": [the row's pieces the new
    armor has none of (missing_pieces)]}. With a piece missing there is no physics verdict: the same or not means
    nothing for a piece that does not show."""
    refs = refs or load_refs()
    slots = refs["slots"]
    had = "6" in slots.get(line.armor, {}).get(line.body, {})
    has = "6" in slots.get(new, {}).get(line.body, {})
    missing = missing_pieces(sc, line, new, refs) if line.kind == KIND_MODEL else []
    return {"missing": missing,
            "physics": physics_same(sc, line, new, refs) if line.kind == KIND_MODEL and not missing else None,
            "no_slinger": bool(line.kind == KIND_MODEL and had and not has),
            "hair": hair_change(sc, line, new, refs),
            "used": sorted((others or {}).get((new, line.body), []), key=str.lower)}


def _new_rel(f, rel, line, new):
    """Where the file at rel goes when the row line moves to armor new (rel as written in the mod)."""
    target = tuple(new.split("_"))
    if f.area == "data":
        return rel[:len(_DATA)] + renumber_data(rel[len(_DATA):], line.body, line.nums, target)
    return renumber(rel, f.nums, target)


class Op(object):
    """One file of one root: moved or copied to dst, or set aside (stash) because another file took its name."""

    def __init__(self, mode, src, dst, f=None, line=None, new=None):
        self.mode = mode            # "move", "copy", "stash"
        self.src = src
        self.dst = dst
        self.f = f
        self.line = line            # the row whose move this follows
        self.new = new              # the armor it moves to
        # What the rows used besides the row of an op, for putting them back (_closure): [file, row] of a copy not
        # made because this op took its name (_settle), [file, row, dst] of another row that goes to dst with this one
        self.dropped = []


def plan(sc, choices):
    """choices {(armor, body): new armor}. {root: [Op]} for the roots with something to do.

    A file of several rows (both bodies' physics file, a file two prefabs point to) is copied when the rows part:
    the original stays for a row that stays. When two files end up with one name, the moving row's own file wins
    over one it borrowed from another armor, and both over a file that was already there; the others are set
    aside (and come back on undo)."""
    choices = dict((k, v) for k, v in choices.items() if v and v != k[0] and k in sc.lines and sc.lines[k].movable)
    out = {}
    if not choices:
        return out
    for root in sc.roots:
        ops = []
        for key in sorted(sc.files):
            f = sc.files[key]
            rel = f.where.get(root)
            if rel is None or not f.lines:
                continue
            images = {}             # new path lowercase -> (new path, row, new armor); the old path: it stays
            for k in sorted(f.lines):
                new = choices.get(k)
                where = _new_rel(f, rel, sc.lines[k], new) if new else rel
                images.setdefault(where.lower(), (where, k if new else None, new, []))
                if new and images[where.lower()][1] != k:
                    images[where.lower()][3].append(k)      # goes to the same new file as a row before it
            stays = rel.lower() in images
            movers = [v for low, v in sorted(images.items()) if low != rel.lower()]
            for i, (where, k, new, others) in enumerate(movers):
                ops.append(Op("copy" if stays or i else "move", rel, where, f, k, new))
                ops[-1].dropped = [[rel, list(o), where] for o in others]
        if ops:
            out[root] = _settle(sc, root, ops)
    return dict((r, ops) for r, ops in out.items() if ops)


def _settle(sc, root, ops):
    """Give each new name to one file (see plan) and turn the others into stash ops or drop them."""
    leaving = set(op.src.lower() for op in ops if op.mode == "move")
    here = dict((f.where[root].lower(), f.where[root]) for f in sc.files.values() if root in f.where)
    by_dst = {}
    for op in ops:
        by_dst.setdefault(op.dst.lower(), []).append(op)

    def rank(op):
        own = op.f.area == "data" or op.f.armor == op.line[0]
        return (0 if own else 1, op.src.lower())

    out = []
    for low in sorted(by_dst):
        cands = sorted(by_dst[low], key=rank)
        out.append(cands[0])
        for loser in cands[1:]:
            if loser.mode == "move":
                out.append(Op("stash", loser.src, None, loser.f, loser.line))
            else:                   # nothing to do, but its row did use that file (_closure)
                cands[0].dropped.append([loser.src, list(loser.line)])
            cands[0].dropped += [d[:2] for d in loser.dropped]
        if low in here and low not in leaving:        # a file already at the new name: goes back with the row
            out.append(Op("stash", here[low], None, sc.files[low], cands[0].line))
    return out


def count(plans):
    """(files moved or copied to a new place, files set aside) of a plan."""
    ops = [op for root_ops in plans.values() for op in root_ops]
    return sum(1 for op in ops if op.mode != "stash"), sum(1 for op in ops if op.mode == "stash")


def edits(sc, op, data):
    """[(byte offset, new bytes)] for the texts inside a file that follows a row to a new armor: the paths of the
    mod's own files that move with the same row; of a json under reframework/data, the row's part names.
    Paths of game files and of other armors stay. A female avp that pointed to the male avp of its own old
    number points to the one of the new number, even when the mod has no such file (the game's avp do the same).
    The name of the part's object in a prefab ("ch03_008_0012", "mh03_..." by Mangie) gets the new number whatever
    number it had: scripts look for the reframework/data files of a part by that name."""
    f, line, new = op.f, sc.lines[op.line], tuple(op.new.split("_"))
    out = []
    if f.area == "data":
        if not f.key.endswith(".json"):
            return out
        rx = re.compile(_token(line.body, line.nums).pattern.encode("ascii"), re.I)
        for m in rx.finditer(data):
            out.append((m.start(), m.group(1) + ("_%s_%s" % new).encode("ascii")))
        return out
    if not f.edited:
        return out
    avp = f.area == "prefab" and f.piece == "avp" and f.body == "F"
    for at, text in texts(data):
        plain = text.lstrip("@")
        after = None
        hits = [g for g in sc.find(plain) if op.line in g.lines]
        if hits:
            after = renumber(plain, hits[0].nums, new)
        elif avp:
            m = _MALE_AVP.match(plain.lower())
            if m and m.group(1, 2) == f.nums and m.group(3, 4) == f.nums:
                after = renumber(plain, f.nums, new)
        if after is not None and after != plain and len(after) == len(plain):
            out.append((at + 2 * (len(text) - len(plain)), after.encode("utf-16le")))
    if f.area == "prefab" and f.piece and f.piece != "avp":
        for m in _TEXT.finditer(data):
            text = m.group().decode("utf-16le")
            name = _PART_NAME.match(text)
            if name and name.group(2) == ("3" if f.body == "F" else "2") and name.group(3) == f.piece:
                after = "%s_%s_%s%s" % ((name.group(1),) + new + (f.piece,))
                if after != text:
                    out.append((m.start(), after.encode("utf-16le")))
    return out


# ---------------------------------------------------------------- doing it, and putting it back

def _prune(base, rels):
    """Remove the folders these files were in, as far up as they are empty (never base itself)."""
    for rel in sorted(set(r.replace("\\", "/").rpartition("/")[0] for r in rels), key=lambda d: -d.count("/")):
        while rel:
            try:
                os.rmdir(os.path.join(base, rel))
            except OSError:
                break
            rel = rel.rpartition("/")[0]


def _rename_all(base, pairs):
    """Rename every (old, new) under base. In two steps, through a spare name, so that rows swapping places
    (A to B, B to A) do not run over each other."""
    spare = ".flkmove"
    for old, new in pairs:
        dst = os.path.join(base, new)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.rename(os.path.join(base, old), dst + spare)
    for _old, new in pairs:
        dst = os.path.join(base, new)
        os.rename(dst + spare, dst)


def _run(sc, base, root, ops, stash):
    """Do the ops of one root in the folder base (a copy of the option, or the mod folder). What was done:
    {"moved": [[old, new]], "copied": [new], "edited": {new: [[offset, old bytes as hex]]},
    "sizes": {new: bytes of an edited file (_sizes_fit)},
    "stashed": [[old, its name in the stash folder]], "rows": {"moved": [row], "copied": [row], "stashed": [row]},
    "sources": [the file each copy was made from], "dropped": Op.dropped of all}: rows, one for each item of the three lists, [armor, body] of
    the row (as it was before this move) the item is put back with (row_undo). A file set aside gets a short name there (a number): its own path under the
    stash folder would be too long for Windows."""
    rec = {"moved": [], "copied": [], "edited": {}, "sizes": {}, "stashed": [],
           "rows": {"moved": [], "copied": [], "stashed": []}, "sources": [],
           "dropped": [d for op in ops for d in op.dropped]}
    for op in ops:                      # copies first: a file about to be set aside may still be copied from
        if op.mode == "copy":
            dst = os.path.join(base, op.dst)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(os.path.join(base, op.src), dst + ".flkcopy")
    for op in ops:
        if op.mode == "stash":
            os.makedirs(stash, exist_ok=True)
            name = "%s-%04d" % (root or "top", len(rec["stashed"]) + 1)
            shutil.move(os.path.join(base, op.src), os.path.join(stash, name))
            rec["stashed"].append([op.src, name])
            rec["rows"]["stashed"].append(list(op.line) if op.line else None)
    _rename_all(base, [(op.src, op.dst) for op in ops if op.mode == "move"])
    for op in ops:
        if op.mode == "copy":
            os.rename(os.path.join(base, op.dst) + ".flkcopy", os.path.join(base, op.dst))
            rec["copied"].append(op.dst)
            rec["rows"]["copied"].append(list(op.line))
            rec["sources"].append(op.src)
        elif op.mode == "move":
            rec["moved"].append([op.src, op.dst])
            rec["rows"]["moved"].append(list(op.line))
    for op in ops:
        if op.mode == "stash":
            continue
        path = os.path.join(base, op.dst)
        with open(path, "rb") as fh:
            data = fh.read()
        changes = sc.edits(op, data)
        if not changes:
            continue
        buf = bytearray(data)
        done = []
        for at, new in changes:
            done.append([at, bytes(buf[at:at + len(new)]).hex()])
            buf[at:at + len(new)] = new
        # a new file, not a write into the old one: the deployed copy may be a hard link to it
        with open(path + ".flkedit", "wb") as fh:
            fh.write(buf)
        shutil.copystat(path, path + ".flkedit")
        os.replace(path + ".flkedit", path)
        if op.mode == "move":
            rec["edited"][op.dst] = done
            rec["sizes"][op.dst] = len(buf)
    _prune(base, [op.src for op in ops if op.mode != "copy"])
    return rec


def _run_back(base, root, rec, stash):
    """Undo what _run wrote down for one root, in the folder base."""
    for rel, changes in rec.get("edited", {}).items():
        path = os.path.join(base, rel)
        with open(path, "rb") as fh:
            buf = bytearray(fh.read())
        for at, old in changes:
            old = bytes.fromhex(old)
            buf[at:at + len(old)] = old
        with open(path + ".flkedit", "wb") as fh:
            fh.write(buf)
        shutil.copystat(path, path + ".flkedit")
        os.replace(path + ".flkedit", path)
    for rel in rec.get("copied", []):
        try:
            os.remove(os.path.join(base, rel))
        except FileNotFoundError:
            pass
    _rename_all(base, [(new, old) for old, new in rec.get("moved", [])])
    for rel, name in rec.get("stashed", []):        # copied, not moved: the stash goes when the record does
        src = os.path.join(stash, name)
        if os.path.isfile(src):
            dst = os.path.join(base, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
    _prune(base, [new for _old, new in rec.get("moved", [])] + list(rec.get("copied", [])))


def _valid(folder, rec):
    """Whether a root is still as _run left it (the mod was not installed again or changed by hand since)."""
    try:
        for _old, new in rec.get("moved", []):
            if not os.path.isfile(os.path.join(folder, new)):
                return False
        for rel, changes in rec.get("edited", {}).items():
            size = os.path.getsize(os.path.join(folder, rel))
            if any(at + len(old) // 2 > size for at, old in changes):
                return False
    except (OSError, TypeError, ValueError, KeyError):
        return False
    return True


def _sizes_fit(folder, records, root):
    """Whether the files the moves edited in a root still have the size they had then, each followed to where the
    later moves took it. One made longer or shorter by another tool would be garbled by _run_back: it writes at
    offsets. Records from before the sizes were kept say nothing."""
    want = {}                       # path lowercase -> bytes
    for rec in records:
        done = rec["roots"].get(root)
        if not done:
            continue
        for old, _name in done.get("stashed", []):
            want.pop(old.lower(), None)
        went = [(new.lower(), want.pop(old.lower(), None)) for old, new in done.get("moved", [])]
        want.update((new, size) for new, size in went if size is not None)
        want.update((new.lower(), size) for new, size in (done.get("sizes") or {}).items())
    try:
        return all(os.path.getsize(os.path.join(folder, rel)) == size for rel, size in want.items())
    except OSError:
        return False


def _record_dir(mod_path, store=ARMOR):
    return os.path.join(mod_path, store.record_dir)


def _stash_dir(mod_path, record_id, store=ARMOR):
    if core.is_managed(mod_path):
        return os.path.join(core.extras_root(mod_path), store.stash_dir, record_id)
    return os.path.join(_record_dir(mod_path, store), record_id)


def _load_records(mod_path, store=ARMOR):
    if core.is_managed(mod_path):
        got = core.load_state(mod_path).get(store.state_key)
    else:
        try:
            with open(os.path.join(_record_dir(mod_path, store), RECORD_FILE), encoding="utf-8") as fh:
                got = json.load(fh)
        except (OSError, ValueError):
            got = None
    return [r for r in got if isinstance(r, dict) and isinstance(r.get("roots"), dict)
            and isinstance(r.get("id"), str)] if isinstance(got, list) else []


def _save_records(mod_path, records, store=ARMOR):
    if core.is_managed(mod_path):
        state = core.load_state(mod_path)
        if records:
            state[store.state_key] = records
        else:
            state.pop(store.state_key, None)
        core.save_state(mod_path, state)
        if not records:
            shutil.rmtree(os.path.join(core.extras_root(mod_path), store.stash_dir), ignore_errors=True)
        return
    folder = _record_dir(mod_path, store)
    if not records:
        shutil.rmtree(folder, ignore_errors=True)
        return
    os.makedirs(folder, exist_ok=True)
    tmp = os.path.join(folder, RECORD_FILE + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(records, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(folder, RECORD_FILE))


def history(mod_path, store=ARMOR):
    """The moves made on this mod that can still be put back, oldest first. Records that no longer fit the files
    (the mod was installed again, updated or changed by hand) are forgotten here."""
    records = _load_records(mod_path, store)
    if not records:
        return []
    roots, _names = mod_roots(mod_path)
    latest = {}                     # the files are as the last move of each root left them
    for rec in records:
        for root, done in rec["roots"].items():
            latest[root] = done
    for root, done in latest.items():
        if root in roots and not (_valid(roots[root], done) and _sizes_fit(roots[root], records, root)):
            try:
                _save_records(mod_path, [], store)
            except OSError:
                pass
            return []
    return records


def origins(records):
    """{(armor, body): [the armors its files were at before the first move]} for the rows the moves of history()
    made, following a row through several moves. A row moved back to where it began is not in it."""
    out = {}
    for rec in records:
        step = {}
        for armor, body, new in rec.get("lines", ()):
            for first in out.pop((armor, body), [armor]):
                if first not in step.setdefault((new, body), []):
                    step[(new, body)].append(first)
        for key, firsts in step.items():
            for first in firsts:
                if first not in out.setdefault(key, []):
                    out[key].append(first)
    return dict((k, [a for a in v if a != k[0]]) for k, v in out.items() if [a for a in v if a != k[0]])


def changed_by_mangie(before, back_to):
    """Whether the Mangie mod tools changed an armor of the mod, so that "back to the original" does not reach its
    first one. before: core.armor_originals; back_to: origins of the records of "Move armor"."""
    return any(sorted(was) != sorted(back_to.get(key, ())) for key, was in before.items())


def at_first(rows, before, back_to):
    """The rows "Move armor" brought to the first armor of a mod the Mangie mod tools had changed: putting them back
    would take them to the armor in between, not to the original. rows: their (armor, body); the others as above."""
    return set(key for key in rows if key in back_to and key not in before)


def changed(mod_path):
    """Whether "Move armor", "Move hairstyle" or "Move weapon" left something of this mod at another place than its
    own: installing the mod again brings the original back."""
    return any(origins(history(mod_path, store)) for store in STORES + (WEAPON,))


def _locked(folder, rels):
    """Whether one of these files is held open by another program."""
    for rel in rels:
        path = os.path.join(folder, rel)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r+b"):
                pass
        except PermissionError:
            return True
        except OSError:
            pass
    return False


def _swap(mod_path, work, roots):
    """Put the changed copies (work\\<root>) in place of the kept option folders. On an error the old folders are
    put back and the error goes on."""
    base = core.options_root(mod_path)
    moved_out, moved_in = [], []
    try:
        for r in roots:                     # a held kept file stops this step
            os.rename(os.path.join(base, r), os.path.join(base, r + ".old"))
            moved_out.append(r)
        for r in roots:
            os.rename(os.path.join(work, r), os.path.join(base, r))
            moved_in.append(r)
    except OSError:
        for r in moved_in:
            shutil.rmtree(os.path.join(base, r), ignore_errors=True)
        for r in moved_out:
            os.rename(os.path.join(base, r + ".old"), os.path.join(base, r))
        raise
    for r in roots:
        shutil.rmtree(os.path.join(base, r + ".old"), ignore_errors=True)


def _change(mod_path, work, roots, job):
    """Run job(base folder, root) for each root. A Fluffylike mod: on copies of the option folders in work, swapped
    in when all went well, then the enabled options are deployed again. Any other mod: on the mod folder itself.
    Raises InUse before anything changed when the game holds a file. {root: what job returned}."""
    managed = core.is_managed(mod_path)
    all_roots, _names = mod_roots(mod_path)
    roots = [r for r in roots if r in all_roots]
    if managed:
        if core.locked_files(mod_path):
            raise InUse(mod_path)
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        try:
            done = {}
            for r in roots:
                shutil.copytree(all_roots[r], os.path.join(work, r))
                done[r] = job(os.path.join(work, r), r)
            try:
                _swap(mod_path, work, roots)
            except PermissionError:
                raise InUse(mod_path)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return done
    return dict((r, job(all_roots[r], r)) for r in roots)


def apply(mod_path, sc, plans, work, store=ARMOR):
    """Carry out a plan. {"moved": files at a new place, "stashed": files set aside, "deploy": what
    core.apply_options returned (a Fluffylike mod)}. Raises InUse, before changing anything, when the game holds a
    file of the mod, and OtherMoves when the other feature's moves are not put back."""
    if store in STORES and any(history(mod_path, other) for other in STORES if other is not store):
        raise OtherMoves(mod_path)
    record_id = uuid.uuid4().hex[:8]
    stash = _stash_dir(mod_path, record_id, store)
    managed = core.is_managed(mod_path)
    if not managed and _locked(mod_path, [op.src for ops in plans.values() for op in ops]):
        raise InUse(mod_path)
    done = {}

    def forward(base, root):
        try:
            done[root] = _run(sc, base, root, plans[root], stash)
        except BaseException:
            if not managed:             # the mod folder itself was being changed: put back what was done so far
                _undo_partial(base, root, plans[root], stash)
            raise
        return done[root]

    try:
        _change(mod_path, work, sorted(plans), forward)
    except BaseException:
        if not managed:
            for root, rec in done.items():
                _run_back(sc.roots[root], root, rec, stash)
        shutil.rmtree(stash, ignore_errors=True)
        raise
    moved, stashed = count(plans)
    choices = sorted(set((op.line, op.new) for ops in plans.values() for op in ops if op.mode != "stash"))
    records = _load_records(mod_path, store)
    records.append({"id": record_id, "lines": [[a, b, new] for (a, b), new in choices], "roots": done})
    _save_records(mod_path, records, store)
    rep = {"moved": moved, "stashed": stashed, "deploy": None}
    if managed:
        rep["deploy"] = core.apply_options(mod_path, core.load_state(mod_path)["enabled"])
    return rep


def _undo_partial(base, root, ops, stash):
    """After _run stopped on an error in the mod folder itself: put back whatever it had done."""
    for op in ops:
        for tail in (".flkmove", ".flkcopy", ".flkedit"):
            p = os.path.join(base, (op.dst or op.src)) + tail
            if op.mode == "move" and tail == ".flkmove" and os.path.isfile(p):
                os.makedirs(os.path.dirname(os.path.join(base, op.src)), exist_ok=True)
                os.rename(p, os.path.join(base, op.src))
            elif os.path.isfile(p):
                os.remove(p)
        if op.mode == "copy" and os.path.isfile(os.path.join(base, op.dst)):
            os.remove(os.path.join(base, op.dst))
        elif op.mode == "move" and os.path.isfile(os.path.join(base, op.dst)) \
                and not os.path.isfile(os.path.join(base, op.src)):
            os.makedirs(os.path.dirname(os.path.join(base, op.src)), exist_ok=True)
            os.rename(os.path.join(base, op.dst), os.path.join(base, op.src))
    n = 0
    for op in ops:
        if op.mode == "stash":
            n += 1
            src = os.path.join(stash, "%s-%04d" % (root or "top", n))
            if os.path.isfile(src) and not os.path.isfile(os.path.join(base, op.src)):
                os.makedirs(os.path.dirname(os.path.join(base, op.src)), exist_ok=True)
                shutil.move(src, os.path.join(base, op.src))


def undo(mod_path, work, store=ARMOR):
    """Put every move of history() back, the latest first. {"moved": files put back, "deploy": ...}; None when
    there is nothing to put back. Raises InUse like apply."""
    records = history(mod_path, store)
    if not records:
        return None
    managed = core.is_managed(mod_path)
    all_roots, _names = mod_roots(mod_path)
    roots = sorted(set(r for rec in records for r in rec["roots"] if r in all_roots))
    if not managed and _locked(mod_path, [new for rec in records for d in rec["roots"].values()
                                         for _old, new in d.get("moved", [])]):
        raise InUse(mod_path)
    moved = [0]

    def back(base, root):
        for rec in reversed(records):
            done = rec["roots"].get(root)
            if done:
                _run_back(base, root, done, _stash_dir(mod_path, rec["id"], store))
                moved[0] += len(done.get("moved", [])) + len(done.get("copied", []))
        return True

    _change(mod_path, work, roots, back)
    _save_records(mod_path, [], store)
    rep = {"moved": moved[0], "deploy": None}
    if managed:
        rep["deploy"] = core.apply_options(mod_path, core.load_state(mod_path)["enabled"])
    return rep


def put_back_copies(mod_path, copies):
    """Undo every move of every feature on copies of option folders ({root: folder of its copy}), the latest first.
    The mod, its records and the files set aside stay as they are (core.stash_added)."""
    for store in STORES + (WEAPON,):
        for rec in reversed(history(mod_path, store)):
            for root, folder in copies.items():
                done = rec["roots"].get(root)
                if done:
                    _run_back(folder, root, done, _stash_dir(mod_path, rec["id"], store))


# ---------------------------------------------------------------- one row back

_LISTS = ("moved", "copied", "stashed")


def _threads(records):
    """The rows the moves made, each followed through the records: {row as it is now (armor, body): set of
    (record index, (armor, body) the row was in that record)}. Rows moved onto one armor in one apply are one."""
    now = {}                        # (armor, body) now -> set of steps
    for i, rec in enumerate(records):
        step = {}
        for armor, body, new in rec.get("lines", ()):
            steps = now.pop((armor, body), set())
            steps.add((i, (armor, body)))
            step.setdefault((new, body), set()).update(steps)
        for key, steps in step.items():
            now.setdefault(key, set()).update(steps)
    return now


def _items(records):
    """Every item of the records: (record index, root, list name, index, row (armor, body) or None, its paths
    lowercase, the paths it needs back as they were: a copy, the file it was made from; "dropped", a file the row
    used that got no place at the new armor, or that went there as the file of another row). None for the row: a record made before the rows were marked."""
    out = []
    for i, rec in enumerate(records):
        for root, done in rec["roots"].items():
            rows = done.get("rows") if isinstance(done.get("rows"), dict) else {}
            sources = done.get("sources") or []
            for name in _LISTS:
                marks = rows.get(name) or []
                for n, item in enumerate(done.get(name, [])):
                    paths = [item[0], item[1]] if name == "moved" else [item] if name == "copied" else [item[0]]
                    needs = [sources[n]] if name == "copied" and n < len(sources) else []
                    row = tuple(marks[n]) if n < len(marks) and marks[n] else None
                    out.append((i, root, name, n, row, set(p.lower() for p in paths),
                                set(p.lower() for p in needs)))
            for n, (src, row, *dst) in enumerate(done.get("dropped") or []):
                out.append((i, root, "dropped", n, tuple(row), set(d.lower() for d in dst), {src.lower()}))
    return out


def _closure(records, threads, keys):
    """(the rows now that must go back together with keys, the steps of all of them); None when one of them
    reaches a record without row marks. A step's items touch files; an item of another row in the same record
    or a later one that touches one of those files means that row must go back too (it took the place, or its
    file is where this row's was). So does the row that moved away the file a copy of this row was made from
    (rows that shared a file): the copy goes, and the file must be back for this row.
    A row whose only file lost its new name to another file (_settle) was set aside and is in no "lines", so in no
    thread: its step is taken in by itself, or the file would be missing where an earlier step looks for it."""
    items = _items(records)
    known = set(s for st in threads.values() for s in st)
    aside = set()
    unmarked = set(it[0] for it in items if it[4] is None)
    keys = set(keys)
    while True:
        steps = set(aside)
        for k in keys:
            steps |= threads.get(k, set())
        if any(i in unmarked for i, _row in steps):
            return None
        mine = [it for it in items if (it[0], it[4]) in steps]
        more = set()
        for it in items:
            if (it[0], it[4]) in steps:
                continue
            for m in mine:
                if it[1] == m[1] and it[0] >= m[0] and it[5] & (m[5] | m[6]):
                    if it[4] is None:
                        return None
                    if (it[0], it[4]) in known:
                        more |= set(k for k, st in threads.items() if (it[0], it[4]) in st)
                    else:
                        aside.add((it[0], it[4]))
        if more <= keys and aside <= steps:
            return keys, steps
        keys |= more


def row_undo(mod_path, store=ARMOR):
    """{row now (armor, body): [the other rows that must go back with it]} for the moved rows that can be put back
    on their own (undo_lines); a row of a record made before the rows were marked is not in it."""
    records = history(mod_path, store)
    if not records:
        return {}
    threads = _threads(records)
    firsts = origins(records)
    out = {}
    for key in sorted(threads):
        if key not in firsts:
            continue
        got = _closure(records, threads, [key])
        if got is not None:
            out[key] = sorted(k for k in got[0] if k != key)
    return out


def _part(done, keep):
    """The items of one root of a record whose (list name, index) keep says, as a record of their own."""
    out = {name: [item for n, item in enumerate(done.get(name, [])) if keep(name, n)] for name in _LISTS}
    news = set(new for _old, new in out["moved"])
    out["edited"] = dict((k, v) for k, v in done.get("edited", {}).items() if k in news)
    out["sizes"] = dict((k, v) for k, v in (done.get("sizes") or {}).items() if k in news)
    # the file each copy was made from: _closure finds the rows that must go back together by it
    out["dropped"] = [d for n, d in enumerate(done.get("dropped") or []) if keep("dropped", n)]
    out["sources"] = [src for n, src in enumerate(done.get("sources") or []) if keep("copied", n)]
    return out


def undo_lines(mod_path, keys, work, store=ARMOR):
    """Put these rows back where they began, with the rows that must go with them (row_undo), the latest move
    first. {"moved": files put back, "lines": the rows put back, "deploy": ...}; None when nothing can be. Raises
    InUse like apply."""
    records = history(mod_path, store)
    got = _closure(records, _threads(records), keys) if records else None
    if not got:
        return None
    lines, steps = got
    mine = set((it[0], it[1], it[2], it[3]) for it in _items(records) if (it[0], it[4]) in steps)
    managed = core.is_managed(mod_path)
    all_roots, _names = mod_roots(mod_path)
    roots = sorted(set(it[1] for it in mine if it[1] in all_roots))
    if not managed and _locked(mod_path, [new for i, r, name, n in mine if name == "moved"
                                          for new in [records[i]["roots"][r]["moved"][n][1]]]):
        raise InUse(mod_path)
    moved = [0]

    def back(base, root):
        for i in range(len(records) - 1, -1, -1):
            done = records[i]["roots"].get(root)
            if not done:
                continue
            part = _part(done, lambda name, n: (i, root, name, n) in mine)
            if any(part[name] for name in _LISTS):
                _run_back(base, root, part, _stash_dir(mod_path, records[i]["id"], store))
                moved[0] += len(part["moved"]) + len(part["copied"])
        return True

    _change(mod_path, work, roots, back)
    left = []
    for i, rec in enumerate(records):
        stash = _stash_dir(mod_path, rec["id"], store)
        new_roots = {}
        for root, done in rec["roots"].items():
            for n, (_old, name) in enumerate(done.get("stashed", [])):
                if (i, root, "stashed", n) in mine:
                    try:
                        os.remove(os.path.join(stash, name))
                    except OSError:
                        pass
            part = _part(done, lambda name, n: (i, root, name, n) not in mine)
            marks = done.get("rows") or {}
            part["rows"] = {name: [m for n, m in enumerate(marks.get(name) or []) if (i, root, name, n) not in mine]
                            for name in _LISTS}
            if any(part[name] for name in _LISTS):
                new_roots[root] = part
        rec_lines = [l for l in rec.get("lines", ()) if (i, (l[0], l[1])) not in steps]
        if new_roots or rec_lines:
            left.append(dict(rec, roots=new_roots, lines=rec_lines))
        else:
            shutil.rmtree(stash, ignore_errors=True)
    _save_records(mod_path, left, store)
    rep = {"moved": moved[0], "lines": sorted(lines), "deploy": None}
    if managed:
        rep["deploy"] = core.apply_options(mod_path, core.load_state(mod_path)["enabled"])
    return rep
