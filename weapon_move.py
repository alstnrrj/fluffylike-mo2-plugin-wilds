# -*- coding: utf-8 -*-
"""Move weapon: put the files a weapon mod has for one weapon model onto another weapon of the same type.

No window code here (weapon_move_ui.py). A row is one weapon model ("it03/00/0022": Long Sword, model 00/0022) with
all its parts (the blade _0 and the sheath or shield _1 move together). What moves to where:
  the model folder art/model/item/itNN/XX/YYYY (streaming too)       the folder and the names itNNXX_YYYY of the new model
  the mod's own prefab and display settings (_Prefab/Weapon/WpNN/XX/YYYY)   the same, with the new model's numbers
Paths written inside a material or prefab that name a file moving with the row are rewritten; the game's files and the
mod's files elsewhere (WpNN/99, a folder of its own) stay as written. Set aside until the row is put back:
  the second part (_1), when the new weapon has none: left behind it would show on the old weapon
  the colour folders of a Gogma Artian weapon (materials for its mesh): left behind they would paint the game's weapon
Applying, the records, setting files aside and putting back are armor_move's (store armor_move.WEAPON, which is not one
of armor_move.STORES: weapon moves do not wait for armor or hairstyle moves). Paks cannot be moved.

The game's own prefabs (weapon_refs.json, built by dev\\build_weapon_refs.py) tell what is known about a place.
"""
import json
import os
import re

from . import armor_move, core

STORE = armor_move.WEAPON
WORK_DIR = STORE.work_dir
InUse = armor_move.InUse
REFS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "weapon_refs.json")    # dev\build_weapon_refs.py

_MODEL = re.compile(r"^natives/stm/(?:streaming/)?art/model/item/it(\d{2})/(\d{2})/(\d{4})/(.+)$")
_PREFAB = re.compile(r"^natives/stm/gamedesign/equip/_prefab/weapon/wp(\d{2})/(\d{2})/(\d{4})/(.+)$")
_PART = re.compile(r"^it\d{4}_\d{4}_(\d)(?![0-9])")
KIND_MODEL, KIND_PREFAB = "model", "prefab"
NO_BODY = ""            # the second half of a row's key (armor_move's rows are (armor, body))
SECOND = "1"            # the second part: sheath, shield, the other blade, quiver
PHYSICS = ("chain2", "jcns", "jntexprgraph", "sfur")
CHAIN = "chain2"
_NAME = re.compile(rb"[A-Za-z_][A-Za-z0-9_]{2,40}(?=\x00)")       # a bone name among a mesh file's names
# what the second part of a weapon type is; the types not named have one part
SHEATH, SHIELD, BLADE, QUIVER = "sheath", "shield", "blade", "quiver"
SECOND_PARTS = {"01": SHIELD, "02": BLADE, "03": SHEATH, "06": SHIELD, "07": SHIELD, "09": SHIELD, "11": QUIVER}

_table = {}
_named = {}


def load_table(path=None):
    """{"models": {"it03/00/0022": {"0": {"files": [model paths the part's prefab points to], "motion": "wp03gimmick"},
    "attach": [where the part sits when put away, see sits_apart], "chain": [hashes of the bones the game's own chain file of the part moves]}, "1": {...}}}} from weapon_refs.json (read once). Empty if it cannot be read."""
    path = path or core.table_path(REFS)
    if path not in _table:
        out = {"models": {}}
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            for model, parts in data["models"].items():
                out["models"][model] = dict(
                    (part, {"files": list(entry.get("files") or ()), "motion": entry.get("motion") or "",
                            "chain": list(entry.get("chain") or ()),
                            "attach": list(entry.get("attach") or ())})
                    for part, entry in parts.items())
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            out = {"models": {}}
        _table[path] = out
    return _table[path]


def named(path=None):
    """The weapon models with a name of their own in weapon_names.json (read once): not the Gogma colour folders."""
    path = path or core.table_path(core.WEAPON_NAMES)
    if path not in _named:
        out = set()
        try:
            with open(path, encoding="utf-8") as fh:
                for key, entry in json.load(fh)["models"].items():
                    if isinstance(entry, dict) and not entry.get("color_of"):
                        out.add(key)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
        _named[path] = out
    return _named[path]


def second_part(kind):
    """SHEATH, SHIELD, BLADE (the other of the Dual Blades) or QUIVER: the second part of a weapon type ("03"); None
    for a type with one part."""
    return SECOND_PARTS.get(kind)


def gogma(model):
    """Whether a model is a Gogma Artian weapon: the game paints it with one of nine colour folders."""
    return model in set(core.weapon_colors().values())


def _own(table, model, part):
    """The files a part's game prefab reads from the model's own folder."""
    head = "art/model/item/%s/" % model
    return [r for r in table["models"].get(model, {}).get(part, {}).get("files", ()) if r.startswith(head)]


def borrows_mesh(model, table=None):
    """Whether the game's prefab of a model shows another model's mesh (Paretic Gunlance shows 00/0000's): a mod put
    there would not show, and put at the lender it changes both."""
    table = table or load_table()
    head = "art/model/item/%s/" % model
    return any(r.endswith(".mesh") and not r.startswith(head)
               for entry in table["models"].get(model, {}).values() for r in entry["files"])


def targets(kind, table=None):
    """The weapons a row of this type ("03") can move to: those with a name and a prefab in the table that show
    their own mesh. Not the Gogma colour folders (no name of their own)."""
    table = table or load_table()
    names = named()
    return sorted(m for m in table["models"] if m[2:4] == kind and m in names and not borrows_mesh(m, table))


def usual_motion(kind, part, table=None):
    """The gimmick motion bank most weapons of a type use for a part ("" when most have none)."""
    table = table or load_table()
    usual = table.setdefault("usual", {})       # worked out once for each type and part
    if (kind, part) not in usual:
        counts = {}
        for model, parts in table["models"].items():
            if model[2:4] == kind and part in parts:
                counts[parts[part]["motion"]] = counts.get(parts[part]["motion"], 0) + 1
        usual[(kind, part)] = max(sorted(counts), key=lambda m: counts[m]) if counts else ""
    return usual[(kind, part)]


# where a part sits when the weapon is put away, as weapon_refs.json has it: position (0-2), rotation in degrees
# (3-5), scale (6), parent position (7-9), parent rotation (10-12), then the joints (13-15)
_AT_POSITION, _AT_ROTATION, _AT_SCALE, _AT_JOINTS = (0, 1, 2, 7, 8, 9), (3, 4, 5, 10, 11, 12), 6, 13
SIT_METRES, SIT_DEGREES, SIT_SCALE = 0.05, 5.0, 0.1         # less apart than this is not told


def sits_apart(a, b):
    """Whether two parts sit apart when put away: on another joint, or more than 5 cm, 5 degrees or a tenth in size
    apart. False when either is not known."""
    if len(a) < 16 or len(b) < 16:
        return False
    if a[_AT_JOINTS:] != b[_AT_JOINTS:]:
        return True
    if any(abs(a[i] - b[i]) > SIT_METRES for i in _AT_POSITION) or abs(a[_AT_SCALE] - b[_AT_SCALE]) > SIT_SCALE:
        return True
    turns = [abs(a[i] - b[i]) % 360 for i in _AT_ROTATION]
    return any(min(t, 360 - t) > SIT_DEGREES for t in turns)


_names = {}


def mesh_names(path):
    """The names written in a mesh file (bone names among them, and a few chance letters), read once for a file as
    it is; empty if it cannot be read. The file's layout is not parsed: only the names the game's chain files look
    for are asked of it."""
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
        if key not in _names:
            with open(path, "rb") as fh:
                data = fh.read()
            _names.clear() if len(_names) > 64 else None
            _names[key] = set(m.group().decode("ascii") for m in _NAME.finditer(data))
        return _names[key]
    except OSError:
        return set()


# ---------------------------------------------------------------- telling files apart

class WeaponFile(object):
    """One file path of the mod (the same path in several options is one file)."""

    def __init__(self, key, kind, model, rest):
        self.key = key              # lowercase relative path
        self.kind = kind            # KIND_MODEL (under art/model/item), KIND_PREFAB (under _Prefab/Weapon)
        self.model = model          # "it03/00/0022": the folder it sits in
        m = _PART.match(rest.rsplit("/", 1)[-1])
        self.part = m.group(1) if m else None       # "0", "1"; None: a file not named after a part (a texture)
        self.area = "weapon"        # for armor_move._settle
        self.where = {}             # root -> the relative path as written there
        self.lines = set()          # {(model, NO_BODY)}
        self.color = False          # in a colour folder of a Gogma Artian weapon (its row is the weapon's)
        self.ref = armor_move._written(key)

    @property
    def armor(self):                # armor_move._settle: a row's own file wins a name over one it borrowed
        return next(iter(self.lines))[0] if self.lines else self.model

    @property
    def ext(self):
        return self.ref.rsplit(".", 1)[-1]


def classify(key):
    """A WeaponFile for a lowercase relative path of a weapon model or prefab folder, or None: not the other items
    (it50...), the type's shared folder (99), the Insect Glaive's insects (it10/03)."""
    for pattern, kind in ((_MODEL, KIND_MODEL), (_PREFAB, KIND_PREFAB)):
        m = pattern.match(key)
        if m:
            t, xx, yyyy, rest = m.groups()
            if int(t) >= core.WEAPON_TYPES or xx == "99" or (t == "10" and xx == "03"):
                return None
            return WeaponFile(key, kind, "it%s/%s/%s" % (t, xx, yyyy), rest)
    return None


# ---------------------------------------------------------------- the rows of a mod

class Line(object):
    """One row: a weapon model and the mod's files that belong to it."""

    def __init__(self, model):
        self.model = model
        self.files = []             # keys, sorted
        self.parts = set()          # "0"/"1" the mod brings: those with a mesh or a prefab of its own
        self.own_prefab = set()     # the parts the mod has its own prefab for
        self.colors = 0             # colour folders of a Gogma Artian weapon the mod has (set aside when it moves)
        self.in_pak = False         # a pak of the mod changes this weapon too (those files cannot be moved)
        self.movable = True         # False: only in a pak
        self.off = False            # every file of it is in options that are turned off

    @property
    def key(self):
        return (self.model, NO_BODY)

    @property
    def kind(self):                 # the weapon type, "03"
        return self.model[2:4]


class Scan(object):
    def __init__(self, mod_path):
        self.mod_path = mod_path
        self.managed = core.is_managed(mod_path)
        self.roots = {}
        self.names = {}
        self.files = {}             # key -> WeaponFile
        self.lines = {}             # (model, NO_BODY) -> Line
        self._written = {}          # path as written in a file (lowercase) -> [keys]
        self.table = None
        self._leans = {}            # (model, part) -> the bones of the mod's mesh the game's chain file moves
        self.on = None              # the option folders turned on; None: a mod without options

    def bare(self, line, part):
        """Whether a row's part is a mesh without a material: the game's material of the row's weapon paints it. By
        the options turned on (another option of the mod may bring the material); by all of them for a row whose
        options are all off."""
        files = [self.files[k] for k in line.files]
        files = [f for f in files if f.kind == KIND_MODEL and f.part == part and not f.color]
        roots = None
        if self.on is not None and any(r in self.on for f in files for r in f.where):
            roots = self.on
        here = set(f.ext for f in files if roots is None or any(r in roots for r in f.where))
        return "mesh" in here and "mdf2" not in here

    def leans(self, line, part, table):
        """The hashes of the bones of a row's part that the game's own chain file of the row's weapon moves: the mod
        is made for that physics. Empty when the mod has a chain file of its own for the part."""
        key = (line.model, part)
        if key not in self._leans:
            out = set()
            files = [self.files[k] for k in line.files]
            files = [f for f in files if f.kind == KIND_MODEL and f.part == part and not f.color]
            moved = set(table["models"].get(line.model, {}).get(part, {}).get("chain", ()))
            if moved and not any(f.ext == CHAIN for f in files):
                for f in files:
                    if f.ext == "mesh" and "/streaming/" not in "/" + f.key:
                        for root, rel in f.where.items():
                            names = mesh_names(os.path.join(self.roots[root], rel))
                            out |= set(core.murmur3_32(n.encode("utf-16-le")) for n in names) & moved
            self._leans[key] = out
        return self._leans[key]

    def rows(self):
        return [self.lines[k] for k in sorted(self.lines)]

    def edits(self, op, data):
        """[(byte offset, new bytes)]: in a material, prefab or settings file that moves, the paths of the mod's
        files that move with the same row. Game files, other rows' files and files set aside stay as written."""
        f = op.f
        if not armor_move._EDITED.search(f.key):
            return []
        out = []
        for at, text in armor_move.texts(data):
            plain = text.lstrip("@")
            hits = [self.files[k] for k in self._written.get(plain.lower(), ())]
            hits = [g for g in hits if op.line in g.lines and not set_aside(g, op.new, self.table)]
            if not hits:
                continue
            after = _swap(plain, hits[0].model, op.new)
            if after != plain and len(after) == len(plain):
                out.append((at + 2 * (len(text) - len(plain)), after.encode("utf-16le")))
        return out


def _gather(mod_path, table):
    sc = Scan(mod_path)
    sc.table = table
    sc.roots, sc.names = armor_move.mod_roots(mod_path)
    for root, folder in sc.roots.items():
        for rel in armor_move._walk(folder):
            key = rel.lower()
            f = sc.files.get(key)
            if f is None:
                f = classify(key)
                if f is None:
                    continue
                sc.files[key] = f
            f.where[root] = rel
    for key, f in sc.files.items():
        sc._written.setdefault(f.ref, []).append(key)
    return sc


def can_move(mod_path, seen=None):
    """Whether "Move weapon" is offered for a mod: it has a file in a weapon's model or prefab folder (the colour
    folders of a Gogma Artian weapon alone are not a weapon). Only file paths are read (seen: see armor_move._walk)."""
    colors = core.weapon_colors()
    try:
        roots, _names = armor_move.mod_roots(mod_path)
        for folder in roots.values():
            for rel in armor_move._walk(folder, seen):
                f = classify(rel.lower())
                if f is not None and f.model not in colors:
                    return True
    except OSError:
        pass
    return False


def scan(mod_path, table=None):
    """The rows of a mod: one per weapon model it has files for. The colour folders of a Gogma Artian weapon belong
    to the weapon's row; without the weapon itself they are no row."""
    table = table or load_table()
    sc = _gather(mod_path, table)
    colors = core.weapon_colors()
    models = set(f.model for f in sc.files.values() if f.model not in colors)
    for key in sorted(sc.files):
        f = sc.files[key]
        model = f.model
        if model in colors:
            if colors[model] not in models:
                continue
            f.color = True
            model = colors[model]
        f.lines = {(model, NO_BODY)}
        sc.lines.setdefault((model, NO_BODY), Line(model)).files.append(key)
    paks = _pak_models(sc, colors)
    for model in paks:
        if (model, NO_BODY) not in sc.lines:
            sc.lines[(model, NO_BODY)] = Line(model)
            sc.lines[(model, NO_BODY)].movable = False
    on = None
    if sc.managed:
        enabled = set(core.load_state(mod_path)["enabled"])
        on = set(r for r in sc.roots if sc.names.get(r, r) in enabled or r in enabled)
    sc.on = on
    for line in sc.lines.values():
        files = [sc.files[k] for k in line.files]
        line.own_prefab = set(f.part for f in files if f.kind == KIND_PREFAB and f.part and f.ext == "pfb")
        line.parts = set(f.part for f in files if f.kind == KIND_MODEL and f.part and f.ext == "mesh"
                         and not f.color) | line.own_prefab
        line.colors = len(set(f.model for f in files if f.color))
        line.in_pak = line.model in paks
        line.off = bool(on is not None and line.files and not any(r in on for f in files for r in f.where))
    return sc


def _pak_models(sc, colors):
    """The weapon models the mod's paks change (every option's, on or off); a colour folder counts as its weapon."""
    out = set()
    for folder in sc.roots.values():
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for n in names:
            if n.lower().endswith(".pak") and os.path.isfile(os.path.join(folder, n)):
                for spot in core.pak_spots(os.path.join(folder, n)):
                    if core.is_weapon(spot) and re.match(r"^it\d{2}/\d{2}/\d{4}$", spot[0]) \
                            and not (spot[0].startswith("it10/03/") or spot[0][5:7] == "99"):
                        out.add(colors.get(spot[0], spot[0]))
    return out


# ---------------------------------------------------------------- what a move does

def _swap(path, model, new):
    """path (any case; a path in the mod or a path written inside a file) with the folder itNN/XX/YYYY (or
    WpNN/XX/YYYY) and the names itNNXX_YYYY of model replaced by new's. Same length."""
    t, xx, yyyy = model[2:4], model[5:7], model[8:]
    nxx, nyyyy = new[5:7], new[8:]
    head, sep, base = path.rpartition("/")
    head = re.sub(r"((?:^|/)(?:it|wp)%s/)%s/%s(?=/|$)" % (t, xx, yyyy),
                  lambda m: "%s%s/%s" % (m.group(1), nxx, nyyyy), head, count=1, flags=re.I)
    base = re.sub(r"(it%s)%s_%s" % (t, xx, yyyy), lambda m: "%s%s_%s" % (m.group(1), nxx, nyyyy), base, flags=re.I)
    return head + sep + base


def set_aside(f, new, table=None):
    """Whether a file of a row moving to new is set aside instead of moved: a colour folder's file, or a file of the
    second part when the new weapon has no second part."""
    table = table or load_table()
    if f.color:
        return True
    parts = table["models"].get(new)
    return bool(f.part == SECOND and parts and SECOND not in parts)


def only_aside(sc, line, new, table=None):
    """Whether a row has files of the second part alone (a sheath) and new has no second part: every file would be
    set aside, the mod would show nothing and would no longer be a weapon mod whose move can be put back."""
    table = table or sc.table or load_table()
    parts = set(f.part for f in (sc.files[k] for k in line.files) if f.part and not f.color)
    there = table["models"].get(new)
    return parts == {SECOND} and bool(there) and SECOND not in there


def row_targets(sc, line, table=None):
    """The weapons a row can move to: those of its type (targets) but its own and those only_aside names."""
    return [m for m in targets(line.kind, table) if m != line.model and not only_aside(sc, line, m, table)]


def target_info(sc, line, new, others=None, table=None):
    """What is known about moving a row to the weapon new:
      "used"          other enabled mods that change new
      "colors"        new is a Gogma Artian weapon: the game paints it with its own colour folders
      "no_second"     the row has a second part (sheath, shield) and new has none: it is set aside
      "second_stays"  the row has no second part and new has one: the game's own shows
      "no_physics"    a physics file of the row is of a kind new's prefab does not read from its folder
      "game_physics"  the row has no chain file and its bones are named for the game's chain file of its weapon,
                      and new's chain file does not move all of them (Yamato's Sword and Shield, 2026-12-21)
      "transforming"  new uses a gimmick motion of its own (a weapon that folds or opens)
      "motion"        the row's weapon uses a gimmick motion of its own and new uses another
      "game_material" the row has a mesh and no material (in the options turned on): the game's material of its
                      weapon paints it, and new's is another (Zoh Shia Longsword's mesh alone, 2026-12-21)
      "attach"        the row's weapon and new sit apart when put away (sits_apart): the game's setting of new
                      places the mod's model (Zoh Shia Longsword at Hope Blade sank into the back, 2026-12-21)
    The last six only for the parts the mod has no prefab of its own for (its prefab moves along and brings them)."""
    table = table or sc.table or load_table()
    models = table["models"]
    there = models.get(new, {})
    here = models.get(line.model, {})
    files = [sc.files[k] for k in line.files]
    info = {"used": sorted((others or {}).get((new, core.WEAPON), []), key=str.lower),
            "colors": gogma(new),
            "no_second": SECOND in line.parts and SECOND not in there,
            "second_stays": bool(line.parts) and SECOND not in line.parts and SECOND in there,
            "no_physics": False, "game_physics": False, "game_material": False, "attach": False, "transforming": False, "motion": False}
    for part in sorted(line.parts - line.own_prefab):
        if part not in there:
            continue
        read = set(r.rsplit(".", 1)[-1] for r in _own(table, new, part))
        if any(f.kind == KIND_MODEL and f.part == part and not f.color and f.ext in PHYSICS and f.ext not in read
               for f in files):
            info["no_physics"] = True
        if part in here and not sc.leans(line, part, table) <= set(there[part].get("chain", ())):
            info["game_physics"] = True
        if sc.bare(line, part):
            info["game_material"] = True
        if part in here and sits_apart(here[part].get("attach", ()), there[part].get("attach", ())):
            info["attach"] = True
        usual = usual_motion(line.kind, part, table)
        if there[part]["motion"] != usual:
            info["transforming"] = True
        if part in here and here[part]["motion"] not in (usual, there[part]["motion"]):
            info["motion"] = True
    return info


def plan(sc, choices):
    """choices {(model, NO_BODY): new model}. {root: [armor_move.Op]} for the roots with something to do. A file
    already at a new name is set aside, like the files set_aside names."""
    choices = dict((k, v) for k, v in choices.items() if v and v != k[0] and k in sc.lines and sc.lines[k].movable
                   and not only_aside(sc, sc.lines[k], v))
    out = {}
    if not choices:
        return out
    for root in sc.roots:
        moves, aside = [], []
        for key in sorted(sc.files):
            f = sc.files[key]
            rel = f.where.get(root)
            if rel is None or not f.lines:
                continue
            k = next(iter(f.lines))
            new = choices.get(k)
            if not new:
                continue
            if set_aside(f, new, sc.table):
                aside.append(armor_move.Op("stash", rel, None, f, k))
                continue
            where = _swap(rel, f.model, new)
            if where.lower() != rel.lower():
                moves.append(armor_move.Op("move", rel, where, f, k, new))
        mine = set(op.src.lower() for op in aside)
        ops = [op for op in armor_move._settle(sc, root, moves)
               if not (op.mode == "stash" and op.src.lower() in mine)] + aside
        if ops:
            out[root] = ops
    return out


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
