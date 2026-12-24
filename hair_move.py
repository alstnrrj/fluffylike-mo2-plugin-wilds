# -*- coding: utf-8 -*-
"""Move hairstyle: put the files a hair mod has for one hairstyle number onto another number, so that two hair mods
for the same number can be used together.

No window code here (hair_move_ui.py). A row is one hairstyle model ("0501": number 30 in the character editor) with
the files of both bodies: the material and physics of a hairstyle are one set both bodies' prefabs share, in the male
or the female folder, so the bodies cannot move apart. What moves to where:
  the mesh (and any file of the hair's folder the table does not name)   the same body's folder of the new number
  a file the old number's prefabs point to (material, physics, motion)   the file the new number's prefab of that body
                                                                          points to (its folder may be the other body's)
  the mod's own hair prefab                                               the new number's prefab name
  a helm's hair adjust file (ch02_004_0003__ch01_001_0501__...)          the same name with the new number
Paths written inside a material or prefab that name a file moving with the row are rewritten. Applying, the records,
setting files aside and putting back are armor_move's (store armor_move.HAIR). Paks cannot be moved.
"""
import json
import os
import re

from . import armor_move, core

STORE = armor_move.HAIR
WORK_DIR = STORE.work_dir
InUse = armor_move.InUse
OtherMoves = armor_move.OtherMoves

_MODEL = re.compile(r"^natives/stm/(?:streaming/)?art/model/character/ch01/(000|001)/0/(\d{3})/(.+)$")
_PREFAB = re.compile(r"^natives/stm/gamedesign/equip/_prefab/hair/ch01_(000|001)_(\d{4})\.pfb(?:\.\d+)?$")
_ADJUST = re.compile(r"^natives/stm/(?:streaming/)?art/model/character/(?:ch|mh)0[23]/\d{3}/\d{3}/3/hair/"
                     r"[^/]*__ch01_(000|001)_(\d{4})__[^/]*$")
_REF = re.compile(r"^art/model/character/ch01/(000|001)/0/(\d{3})/[^/]+\.([a-z0-9]+)$")
BODIES = {"000": "M", "001": "F"}
KIND_MODEL, KIND_PREFAB, KIND_ADJUST = "model", "prefab", "adjust"
NO_BODY = ""            # the second half of a row's key: a row is both bodies (armor_move's rows are (armor, body))

_table = {}


def load_table(path=None):
    """{"prefabs": {"001/0501": [model paths the prefab points to]}, "numbers": {"0501": 30}} from hair_names.json
    (read once): the editor's hairstyles (both bodies have each). Empty if it cannot be read."""
    path = path or core.table_path(core.HAIR_NAMES)
    if path not in _table:
        out = {"prefabs": {}, "numbers": {}}
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            out["prefabs"] = dict((k, list(v)) for k, v in (data.get("prefabs") or {}).items())
            for key, number in data["models"].items():
                if isinstance(number, int) and key[:3] in BODIES:
                    out["numbers"][key[4:]] = number
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            out = {"prefabs": {}, "numbers": {}}
        _table[path] = out
    return _table[path]


def targets(table=None):
    """The hairstyle models a row can move to, in the editor's order: those the character editor shows."""
    numbers = (table or load_table())["numbers"]
    return sorted(numbers, key=lambda n: numbers[n])


# ---------------------------------------------------------------- telling files apart

class HairFile(object):
    """One file path of the mod (the same path in several options is one file)."""

    def __init__(self, key, kind, body, num):
        self.key = key              # lowercase relative path
        self.kind = kind            # KIND_MODEL, KIND_PREFAB, KIND_ADJUST
        self.body = body            # "000"/"001": the hair's body (of an adjust file: the hairstyle in its name)
        self.num = num              # "0501": the hairstyle model it belongs to
        self.area = "hair"          # for armor_move._settle
        self.where = {}             # root -> the relative path as written there
        self.lines = set()          # {(num, NO_BODY)}
        self.ref = _written(key) if kind == KIND_MODEL else None

    @property
    def armor(self):                # armor_move._settle: a row's own file wins a name over one it borrowed
        return self.num


def _written(key):
    k = key[len("natives/stm/"):] if key.startswith("natives/stm/") else key
    if k.startswith("streaming/"):
        k = k[len("streaming/"):]
    return re.sub(r"\.\d+$", "", k)


def classify(key, numbers):
    """A HairFile for a lowercase relative path of one of the editor's hairstyles, or None."""
    m = _MODEL.match(key)
    if m and "0" + m.group(2) in numbers:
        return HairFile(key, KIND_MODEL, m.group(1), "0" + m.group(2))
    m = _PREFAB.match(key)
    if m and m.group(2) in numbers:
        return HairFile(key, KIND_PREFAB, m.group(1), m.group(2))
    m = _ADJUST.match(key)
    if m and m.group(2) in numbers:
        return HairFile(key, KIND_ADJUST, m.group(1), m.group(2))
    return None


# ---------------------------------------------------------------- the rows of a mod

class Line(object):
    """One row: a hairstyle model and the mod's files that belong to it."""

    def __init__(self, num):
        self.num = num
        self.files = []             # keys, sorted
        self.bodies = []            # "F"/"M" the row's meshes, prefabs or adjust files are for
        self.in_pak = False         # a pak of the mod changes this hairstyle too (those files cannot be moved)
        self.movable = True         # False: only in a pak
        self.off = False            # every hair file of it (not the adjust files) is in options turned off
        self.adjust = 0             # helm hair adjust files

    @property
    def key(self):
        return (self.num, NO_BODY)


class Scan(object):
    def __init__(self, mod_path):
        self.mod_path = mod_path
        self.managed = core.is_managed(mod_path)
        self.roots = {}
        self.names = {}
        self.files = {}             # key -> HairFile
        self.lines = {}             # (num, NO_BODY) -> Line
        self._written = {}          # model path as written in a file (lowercase) -> [keys]
        self.table = None

    def rows(self):
        return [self.lines[k] for k in sorted(self.lines, key=lambda k: self.table["numbers"].get(k[0], 0))]

    def edits(self, op, data):
        """[(byte offset, new bytes)]: in a material or prefab that moves, the paths of the mod's files that move with
        the same row. Game files and other rows' files stay."""
        f = op.f
        if not (f.kind == KIND_PREFAB or (f.kind == KIND_MODEL and armor_move._EDITED.search(f.key))):
            return []
        out = []
        for at, text in armor_move.texts(data):
            plain = text.lstrip("@")
            hits = [self.files[k] for k in self._written.get(plain.lower(), ()) if op.line in self.files[k].lines]
            if not hits:
                continue
            g = hits[0]
            news = dests(self, g, plain, op.new, self.table)
            after = next((n for n in news if body_of(n) == f.body), news[0]) if news else None
            if after is not None and after != plain and len(after) == len(plain):
                out.append((at + 2 * (len(text) - len(plain)), after.encode("utf-16le")))
        return out


def body_of(path):
    m = re.search(r"ch01/(000|001)/0/", path, re.I)
    return m.group(1) if m else None


def _gather(mod_path, table):
    sc = Scan(mod_path)
    sc.table = table
    sc.roots, sc.names = armor_move.mod_roots(mod_path)
    for root, folder in sc.roots.items():
        for rel in armor_move._walk(folder):
            key = rel.lower()
            f = sc.files.get(key)
            if f is None:
                f = classify(key, table["numbers"])
                if f is None:
                    continue
                sc.files[key] = f
            f.where[root] = rel
    for key, f in sc.files.items():
        if f.kind == KIND_MODEL:
            sc._written.setdefault(f.ref, []).append(key)
    return sc


def can_move(mod_path, table=None, seen=None):
    """Whether "Move hairstyle" is offered for a mod: it has a hair model or prefab of the editor's hairstyles (the
    adjust files alone are not a hairstyle). Only file paths are read (seen: see armor_move._walk)."""
    table = table or load_table()
    try:
        roots, _names = armor_move.mod_roots(mod_path)
        for folder in roots.values():
            for rel in armor_move._walk(folder, seen):
                f = classify(rel.lower(), table["numbers"])
                if f is not None and f.kind != KIND_ADJUST:
                    return True
    except OSError:
        pass
    return False


def scan(mod_path, table=None):
    """The rows of a mod: one per hairstyle model it has a hair model or prefab for, with that model's adjust files."""
    table = table or load_table()
    sc = _gather(mod_path, table)
    nums = set(f.num for f in sc.files.values() if f.kind != KIND_ADJUST)
    for key in sorted(sc.files):
        f = sc.files[key]
        if f.num not in nums:
            continue                # adjust files of a hairstyle the mod does not change: left alone
        f.lines = {(f.num, NO_BODY)}
        line = sc.lines.setdefault(f.lines.copy().pop(), Line(f.num))
        line.files.append(key)
    paks = _pak_nums(sc)
    for num in paks:
        if (num, NO_BODY) not in sc.lines and num in table["numbers"]:
            sc.lines[(num, NO_BODY)] = Line(num)
            sc.lines[(num, NO_BODY)].movable = False
    on = None
    if sc.managed:
        enabled = set(core.load_state(mod_path)["enabled"])
        on = set(r for r in sc.roots if sc.names.get(r, r) in enabled or r in enabled)
    for line in sc.lines.values():
        files = [sc.files[k] for k in line.files]
        line.bodies = sorted(set(BODIES[f.body] for f in files if f.kind != KIND_ADJUST)
                             | set(paks.get(line.num, ())))
        line.adjust = sum(len(f.where) for f in files if f.kind == KIND_ADJUST)
        line.in_pak = line.num in paks
        # by the options with the hair itself: helm adjust files alone turned on do not show the hairstyle
        line.off = bool(on is not None and line.files
                        and not any(r in on for f in files if f.kind != KIND_ADJUST for r in f.where))
    return sc


def _pak_nums(sc):
    """{model: {"F", "M"}} of the hairstyles the mod's paks change (every option's, on or off)."""
    out = {}
    for folder in sc.roots.values():
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for n in names:
            if n.lower().endswith(".pak") and os.path.isfile(os.path.join(folder, n)):
                for spot in core.pak_spots(os.path.join(folder, n)):
                    if core.is_hair(spot) and spot[0][:3] in BODIES:
                        out.setdefault(spot[0][4:], set()).add(BODIES[spot[0][:3]])
    return out


# ---------------------------------------------------------------- what a move does

def _own(table, body, num):
    """{extension: [the model files the prefab of that body points to in num's own folder]}: another number's
    file it borrows (0024's female physics is 0021's) is not num's place to take."""
    out = {}
    for ref in table["prefabs"].get("%s/%s" % (body, num), ()):
        m = _REF.match(ref)
        if m and m.group(2) == num[1:]:
            out.setdefault(m.group(3), []).append(ref)
    return out


def mapping(num, new, table=None):
    """{model path of num as a prefab writes it: [the paths of new it goes to]}: body by body, the one file of each
    kind num's prefab points to goes to the one of that kind new's prefab points to. A file both bodies share goes
    where each body's new prefab looks (one place or two)."""
    table = table or load_table()
    out = {}
    for body in sorted(BODIES):
        old, now = _own(table, body, num), _own(table, body, new)
        for ext, refs in old.items():
            if len(refs) == 1 and len(now.get(ext, ())) == 1 and now[ext][0] not in out.setdefault(refs[0], []):
                out[refs[0]].append(now[ext][0])
    return out


def _swap(path, body, num, body2, new):
    """path (any case) with the hair folder ch01/<body>/0/<num> and the name ch01_<body>_<num> of new on body2."""
    head, sep, base = path.rpartition("/")
    head = re.sub(r"(ch01/)%s/0/%s(?=/|$)" % (body, num[1:]), lambda m: "%s%s/0/%s" % (m.group(1), body2, new[1:]),
                  head, count=1, flags=re.I)
    base = re.sub(r"(ch01_)%s_%s" % (body, num), lambda m: "%s%s_%s" % (m.group(1), body2, new), base, flags=re.I)
    return head + sep + base


def dests(sc, f, rel, new, table=None):
    """The paths (as rel is written: a path in the mod or a path inside a file) the file goes to when its row moves
    to new; two when a file both bodies share goes to two places."""
    table = table or sc.table or load_table()
    if f.kind == KIND_PREFAB:
        return [_swap(rel, f.body, f.num, f.body, new)]
    if f.kind == KIND_ADJUST:
        head, sep, base = rel.rpartition("/")
        return [head + sep + re.sub(r"(__ch01_)%s_%s(?=__)" % (f.body, f.num),
                                    lambda m: "%s%s_%s" % (m.group(1), f.body, new), base, flags=re.I)]
    to = mapping(f.num, new, table).get(f.ref)
    if not to:
        return [_swap(rel, f.body, f.num, f.body, new)]
    return [_swap(rel, f.body, f.num, _REF.match(t).group(1), new) for t in to]


def target_info(sc, line, new, others=None):
    """{"used": [other enabled mods that change new on the bodies of the row]}."""
    used = set()
    for body, code in BODIES.items():
        if code in line.bodies:
            used.update((others or {}).get(("%s/%s" % (body, new), core.HAIR), []))
    return {"used": sorted(used, key=str.lower)}


def plan(sc, choices):
    """choices {(num, NO_BODY): new num}. {root: [armor_move.Op]} for the roots with something to do. A file that
    goes to two places is moved to one and copied to the other. A file already at a new name is set aside."""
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
            k = next(iter(f.lines))
            new = choices.get(k)
            if not new:
                continue
            seen, news = set(), []
            for d in dests(sc, f, rel, new):
                if d.lower() not in seen and d.lower() != rel.lower():
                    seen.add(d.lower())
                    news.append(d)
            for i, where in enumerate(news):
                ops.append(armor_move.Op("copy" if i else "move", rel, where, f, k, new))
        if ops:
            out[root] = armor_move._settle(sc, root, ops)
    return dict((r, ops) for r, ops in out.items() if ops)


# ---------------------------------------------------------------- doing it, and putting it back (armor_move's)

def apply(mod_path, sc, plans, work):
    return armor_move.apply(mod_path, sc, plans, work, STORE)


def undo(mod_path, work):
    return armor_move.undo(mod_path, work, STORE)


def history(mod_path):
    return armor_move.history(mod_path, STORE)


def row_undo(mod_path):
    return armor_move.row_undo(mod_path, STORE)


def undo_lines(mod_path, keys, work):
    return armor_move.undo_lines(mod_path, keys, work, STORE)


def count(plans):
    return armor_move.count(plans)
