# -*- coding: utf-8 -*-
"""Core logic that does not depend on MO2: Fluffy layout detection, merging options,
overlap check and reading pak TOCs.

It uses neither mobase nor PyQt, so it can be tested with plain Python.
"""
import errno
import filecmp
import json
import os
import re
import shutil
import stat
import struct
import uuid
import zlib

# folder inside the mod folder that holds every option ("Fluffylike options"; short, as paths have a limit). MO2
# hides names ending in .mohidden: the game's virtual folder leaves it out
OPTIONS_DIR = "fo.mohidden"
# its earlier names (0.1.0, then the first hidden one); moved to OPTIONS_DIR when MO2 starts or the mod is used
OLD_OPTIONS_DIRS = ("mo2_options.mohidden", "mo2_options")
MOVING_DIR = "fo_move.mohidden"  # the storage folder for a moment while it goes into fo.mohidden/<tag> (nest_storage)
OPTIONS_DIRS = (OPTIONS_DIR,) + OLD_OPTIONS_DIRS + (MOVING_DIR,)
# Since 0.3.0 a mod's storage is fo.mohidden/<tag[:6]>\: its options 001, 002, ... (three digits), the folder of the
# archive's files outside every option "extras", and the state file. The tag folder keeps two mods from having the
# same paths (MO2 counts files under the same path in two mods as a conflict, even hidden ones), and MO2's view of
# all mods together shows one folder per mod. Before (0.2.0): fo.mohidden/<tag[:6]>-01 ..., <tag[:6]>-extras and
# the state file side by side; still read while a mod could not be moved yet.
EXTRAS_DIR = "_extras"           # 0.1.0 name of the folder for the archive's files outside every option
EXTRAS_SUFFIX = "-extras"        # 0.2.0 name: <tag[:6]>-extras
EXTRAS_NESTED = "extras"         # its name inside the tag folder
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp")
PAK_LAST = 102                   # highest patch number the game loads, found by testing (same for Nexus build 01240 and nightly 01473)
PAK_WARN_BEFORE = 7              # the warning starts this many paks before the limit


# ---------------------------------------------------------------- name sorting

def natural_key(s):
    """Sort like Explorer: digits compare as numbers (2 < 10), case-insensitive."""
    # isdecimal, not isdigit: '²' and '①' count as digits but int() cannot read them
    return [(0, int(t), "") if t.isdecimal() else (1, 0, t)
            for t in re.findall(r"\d+|\D+", s.lower())]


# ---------------------------------------------------------------- hashing

def murmur3_32(data, seed=0xFFFFFFFF):
    c1, c2 = 0xCC9E2D51, 0x1B873593
    h = seed & 0xFFFFFFFF
    n = len(data)
    rounded = n & ~3
    for (k,) in struct.iter_unpack("<I", data[:rounded]):
        k = (k * c1) & 0xFFFFFFFF
        k = ((k << 15) | (k >> 17)) & 0xFFFFFFFF
        k = (k * c2) & 0xFFFFFFFF
        h ^= k
        h = ((h << 13) | (h >> 19)) & 0xFFFFFFFF
        h = (h * 5 + 0xE6546B64) & 0xFFFFFFFF
    tail = data[rounded:]
    if tail:
        k = int.from_bytes(tail, "little")
        k = (k * c1) & 0xFFFFFFFF
        k = ((k << 15) | (k >> 17)) & 0xFFFFFFFF
        k = (k * c2) & 0xFFFFFFFF
        h ^= k
    h ^= n
    h ^= h >> 16
    h = (h * 0x85EBCA6B) & 0xFFFFFFFF
    h ^= h >> 13
    h = (h * 0xC2B2AE35) & 0xFFFFFFFF
    h ^= h >> 16
    return h


def path_hash(rel_path):
    """Lowercase hash of a game path (natives/STM/...). Equals the first value of a pak TOC entry."""
    return murmur3_32(rel_path.replace("\\", "/").lower().encode("utf-16-le"))


def pak_toc(path):
    """Set of lowercase hashes in a mod pak (KPKA with an unencrypted TOC). None if unreadable."""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
            if len(head) < 16 or head[:4] != b"KPKA":
                return None
            major, minor, feature, count, _fp = struct.unpack("<BBHII", head[4:])
            if major != 4 or feature != 0 or count > 2000000:
                return None
            data = f.read(48 * count)
        if len(data) != 48 * count:
            return None
        return frozenset(struct.unpack_from("<I", data, i * 48)[0] for i in range(count))
    except OSError:
        return None


# ---------------------------------------------------------------- modinfo.ini

LEGACY_ENCODINGS = {"ko": "cp949", "ja": "cp932", "zh_cn": "gbk", "zh_tw": "cp950"}
language_hook = None        # returns the language code in use (set by i18n), so its old Windows encoding goes first


def legacy_encodings(lang=None):
    """Old Windows encodings to try, most likely first: the one of the language in use, else of Windows itself,
    then the other Asian ones. The same bytes often decode in more than one of them, so the order decides."""
    first = LEGACY_ENCODINGS.get((lang or "").lower()) or LEGACY_ENCODINGS.get((lang or "").lower().split("_")[0])
    if not first:
        try:
            import locale
            first = locale.getencoding()
        except Exception:
            first = None
    out = []
    for enc in [first] + list(LEGACY_ENCODINGS.values()):
        if enc and enc.lower() not in [e.lower() for e in out]:
            out.append(enc)
    return out


def decode_text(raw):
    """Text of a file written by any mod author: UTF-16 by its BOM, else UTF-8, else the old Windows encodings
    (see legacy_encodings), and last latin-1, which reads anything (garbled at worst, never an error)."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    lang = None
    if language_hook is not None:
        try:
            lang = language_hook()
        except Exception:
            lang = None
    for enc in ["utf-8-sig"] + legacy_encodings(lang):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("latin-1")


def parse_modinfo(raw):
    """Parse modinfo.ini content into {lowercase key: value}. Accepts bytes or str."""
    if isinstance(raw, bytes):
        raw = decode_text(raw)
    info = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";", "[")) or "=" not in line:
            continue
        k, v = line.split("=", 1)
        info[k.strip().lower()] = v.strip()
    return info


def _read_modinfo(folder):
    """parse_modinfo of the modinfo.ini in folder; {} if there is none."""
    try:
        with open(os.path.join(folder, "modinfo.ini"), "rb") as f:
            return parse_modinfo(f.read())
    except OSError:
        return {}


def _truthy(v):
    return str(v).strip().lower() in ("true", "1", "yes")


_DATE_VERSION = re.compile(r"^d\d{4}\.\d{1,2}\.\d{1,2}(\.\d+)*$", re.I)


def is_date_version(text):
    """True for the version MO2 makes up from a date when it knows none (d2026.12.16 and the like)."""
    return bool(_DATE_VERSION.match(str(text or "").strip()))


def options_version(options):
    """The highest version written in the options' modinfo.ini (numbers by value, a leading v left out). Only options
    with files count, and only versions that start with a number; '' when there is none."""
    vers = [o.info.get("version", "").strip() for o in options if o.kind == "option"]
    vers = [v for v in vers if re.match(r"^v?\d", v, re.I)]
    if not vers:
        return ""
    return max(vers, key=lambda v: natural_key(re.sub(r"^v", "", v, flags=re.I)))


def header_title(name):
    """Keep only the text of a divider name such as '-1 -------Helm-------'."""
    t = re.sub(r"[-=_*~#]{2,}", " ", name).strip(" -")
    t = re.sub(r"^\d+\s+", "", t).strip()
    return t or name.strip()


# ---------------------------------------------------------------- options

class Option(object):
    """One option (= one folder that holds a modinfo.ini).

    kind: 'option' can be turned on and off / 'info' has an image but no files (cover, warning)
          / 'header' divider line with neither files nor image / 'skip' to be dropped
    """

    def __init__(self, folder, info, files, image_names):
        self.folder = folder                  # option folder name (key for sorting and saving)
        self.dir = folder                     # its folder inside mo2_options (a short storage name, see storage_names)
        self.place = 0                        # its place in the default order, also when the user moved options
        self.info = info
        self.image = None                     # real path of the image to show, if any
        self.pak_paths = {}                   # pak relative path -> real path (for reading the TOC)
        self.keys = None                      # set used for the overlap check
        files = [f.replace("\\", "/") for f in files]
        self.paks = sorted((f for f in files if "/" not in f and f.lower().endswith(".pak")),
                           key=natural_key)
        self.loose = sorted((f for f in files if f not in self.paks), key=natural_key)
        self.image_name = self._pick_image(image_names)
        if self.paks or self.loose:
            self.kind = "option"
        elif self.image_name:
            self.kind = "info"
        elif _truthy(info.get("dummymod", "")):
            self.kind = "skip"        # fake mod with neither image nor files (parent slot of a bundle). Not installed.
        else:
            self.kind = "header"

    def _pick_image(self, image_names):
        want = self.info.get("screenshot", "").strip().lower()
        if want:
            for n in image_names:
                if n.lower() == want:
                    return n
        names = sorted(image_names, key=natural_key)
        return names[0] if names else None

    @property
    def name(self):
        n = self.info.get("name", "").strip() or self.folder
        return header_title(n) if self.kind == "header" else n

    @property
    def description(self):
        return self.info.get("description", "").replace("\\n", "\n").strip()

    @property
    def is_cover(self):
        if self.kind != "info":
            return False
        return _truthy(self.info.get("dummymod", "")) or "cover" in (self.folder + self.name).lower()

    def compute_keys(self):
        keys = set()
        for f in self.loose:
            low = f.lower()
            if low.startswith("natives/"):
                keys.add(("h", path_hash(low)))
            else:
                keys.add(("p", low))
        for p in self.paks:
            toc = pak_toc(self.pak_paths[p]) if p in self.pak_paths else None
            if toc is None:
                keys.add(("pak", p.lower()))
            else:
                keys.update(("h", h) for h in toc)
        self.keys = frozenset(keys)
        return self.keys


def split_option_files(rel_files):
    """Split relative paths inside an option folder into (has modinfo, content files, top-level image names)."""
    has_info = False
    files, images = [], []
    for f in rel_files:
        f = f.replace("\\", "/")
        if "/" not in f:
            low = f.lower()
            if low == "modinfo.ini":
                has_info = True
                continue
            if low.endswith(IMAGE_EXTS):
                images.append(f)
                continue
        files.append(f)
    return has_info, files, images


def _outermost(dirs):
    """The folders not inside another of them ('' is the archive root and holds every other), sorted by name."""
    out = []
    for d in sorted(dirs, key=lambda x: (x.count("/"), natural_key(x))):
        if any(d == o or o == "" or d.startswith(o + "/") for o in out):
            continue
        out.append(d)
    return sorted(out, key=natural_key)


def find_option_dirs(paths):
    """Find the folders that hold a modinfo.ini in a list of archive file paths.

    Works through any number of wrapper folders and does not look inside a folder already found.
    Returns a list of folder paths ('' is the archive root), or an empty list.
    """
    dirs = set()
    for p in paths:
        p = p.replace("\\", "/").strip("/")
        head, _, tail = p.rpartition("/")
        if tail.lower() == "modinfo.ini":
            dirs.add(head)
    return _outermost(dirs)


PAK_FOLDER = "pak_mods"         # the game's folder for mod paks, as some archives hold it too


def find_content_roots(paths):
    """Find the places that correspond to the game folder in an archive without modinfo.ini.

    Such a place is a folder that directly holds a natives or reframework folder, or a pak file, itself or in its
    pak_mods folder (the installer takes those paks out of it).
    One place means a plain mod (installed as is); several mean one option per folder.
    """
    roots = set()
    for p in paths:
        parts = p.replace("\\", "/").strip("/").split("/")
        low = [x.lower() for x in parts]
        hit = None
        for i, x in enumerate(low[:-1]):
            if x in ("natives", "reframework"):
                hit = i
                break
        if hit is None and low[-1].endswith(".pak"):
            hit = len(parts) - 1
            if hit and low[hit - 1] == PAK_FOLDER:
                hit -= 1
        if hit is not None:
            roots.add("/".join(parts[:hit]))
    return _outermost(roots)


_BAD_NAME_CHARS = '<>:"/\\|?*'
_VERSION_ONLY = re.compile(r"^v?\d+([._-]\d+)*$", re.I)


def clean_mod_name(s):
    """Make a string usable as a mod folder name. Returns '' if nothing is left."""
    s = "".join(c for c in (s or "") if c not in _BAD_NAME_CHARS and ord(c) >= 32)
    return s.strip(" .")


def name_candidates(names):
    """Clean name candidates and drop empty ones and duplicates (case-insensitive), keeping order."""
    out, seen = [], set()
    for n in names:
        n = clean_mod_name(n)
        if n and n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out


def wrapper_names(dirs):
    """Names of the folders that wrap the content in an archive (outermost first). Used as mod name candidates.

    dirs: option folders or game folder places. Only the upper folders common to all of them count.
    Names that are only a version number (v1.2 and so on) are dropped.
    """
    common = None
    for d in dirs:
        parts = [x for x in d.replace("\\", "/").split("/") if x]
        if common is None:
            common = parts
        else:
            n = 0
            while n < len(common) and n < len(parts) and common[n].lower() == parts[n].lower():
                n += 1
            common = common[:n]
    return [x for x in (common or []) if not _VERSION_ONLY.match(x.strip())]


def _option_name(folder, info):
    return ((info.get("name") or "").strip() or folder).lower()


def option_order_key(folder, info):
    """Sort key for the options on one level: by the name shown (signs before numbers, numbers by value), then by
    folder. added_order_key puts them in list order with it."""
    return re.sub(r"\d+", lambda m: m.group().zfill(20), _option_name(folder, info)), natural_key(folder)


def sort_options(options):
    key = added_order_key({}, [(o.folder, o.info) for o in options])
    return sorted(options, key=lambda o: key(o.folder, o.info))


def _bundle(info):
    return (info.get("nameasbundle") or "").strip().lower()


def late_options(sources, infos):
    """Names of the options that come after the mod's own: those added from other files (sources: option_sources)
    without a bundle name of the mod's own options. infos: [(folder, info)] of all the mod's options."""
    own = set(_bundle(i) for f, i in infos if f not in sources) - {""}
    return set(f for f, i in infos if f in sources and _bundle(i) not in own)


def added_order_key(sources, infos):
    """key(folder, info) for list order, the order of the sub-menus of Fluffy Mod Manager in one list: the main mod
    or cover (other options have its name as their bundle name) first, an option with AddonFor right below the option
    it names, the rest by option_order_key.
    The options added from other files (sources: option_sources) come after the mod's own, so they win the files they
    share whatever their names are. An added option with a bundle name of the mod's own options is ordered with them,
    as its author meant.
    infos: [(folder, info)] of all the mod's options, the ones turned off included."""
    bundles = set(_bundle(i) for f, i in infos) - {""}
    last = late_options(sources, infos)
    late = dict((f, f in last) for f, i in infos)

    def level_key(row):
        folder, info = row
        name = _option_name(folder, info)
        main = name in bundles and _bundle(info) in ("", name)
        return (late[folder], not main) + option_order_key(folder, info)

    rows = sorted(infos, key=level_key)
    named = {}                              # what AddonFor can point at; the same file's options are looked at first
    for f, i in rows:
        for group in ((late[f], sources[f] if late[f] else None), (late[f], "")):
            named.setdefault(group + (_option_name(f, i),), f)
    above = {}
    for f, i in rows:
        want = (i.get("addonfor") or "").strip().lower()
        if want:
            above[f] = (named.get((late[f], sources[f] if late[f] else None, want))
                        or named.get((late[f], "", want)))
    below = {}
    for f, _ in rows:
        up, seen = above.get(f), set()
        while up is not None and up != f and up not in seen:
            seen.add(up)
            up = above.get(up)
        # an option that leads back to itself (AddonFor in a circle) stays on the top level
        below.setdefault(None if up == f else above.get(f), []).append(f)
    place = {}
    waiting = below.get(None, [])[::-1]
    while waiting:
        f = waiting.pop()
        place[f] = len(place)
        waiting += below.get(f, [])[::-1]
    return lambda folder, info: place[folder]


ORDER = "order"         # in the state file: the option names in the user's order; only when options were moved


def saved_order(state):
    """The user's order of the options (names) in a state, [] if none were moved."""
    names = state.get(ORDER)
    return [n for n in names if isinstance(n, str) and n] if isinstance(names, list) else []


def merge_order(saved, default, late):
    """The options (names) in the user's order. default: all of them in the default order. Names in saved that are no
    options are passed over. An option not in saved (new in an update, or added with the mod's bundle name) goes right
    below the one above it in the default order, one of late (late_options) to the bottom, so it wins as those do."""
    known = set(default)
    out = [n for n in dict.fromkeys(saved) if n in known]
    if not out:
        return list(default)
    have = set(out)
    last = None
    for n in default:
        if n not in have:
            if n in late:
                out.append(n)
            else:
                out.insert(0 if last is None else out.index(last) + 1, n)
        last = n
    return out


def moved_rows(count, picked, how, gone=()):
    """The rows 0..count-1 in their new order once the picked ones are moved together, or None if nothing moves. how:
    "up" or "down" by one, a row held at the end by another one staying; "top" or "bottom", all in one block. gone:
    deleted rows, which are not shown and so stepped over."""
    rows, picked = list(range(count)), set(picked)
    if how in ("top", "bottom"):
        block, rest = [i for i in rows if i in picked], [i for i in rows if i not in picked]
        out = block + rest if how == "top" else rest + block
    else:
        out = rows if how == "up" else rows[::-1]           # down is up in the list turned over
        for i in [i for i in out if i in picked]:
            at = out.index(i)
            above = next((k for k in range(at - 1, -1, -1) if out[k] not in gone), None)
            if above is not None and out[above] not in picked:
                out.insert(above, out.pop(at))
        out = out if how == "up" else out[::-1]
    return out if [i for i in out if i not in gone] != [i for i in range(count) if i not in gone] else None


def home_rows(places, picked):
    """The rows in their new order once the picked ones are back in their default places among the others, as those
    stand, or None if they are there already. places: Option.place of each row, None for a deleted one.
    A row goes where the fewest rows are on the wrong side of it, so rows the user moved far away do not pull it along."""
    def wrong(rows, j, me):
        return (sum(1 for k in rows[:j] if places[k] is not None and places[k] > me)
                + sum(1 for k in rows[j:] if places[k] is not None and places[k] < me))

    def total(rows):
        return sum(wrong(rows[:j] + rows[j + 1:], j, places[k]) for j, k in enumerate(rows) if k in picked)
    out = [k for k in range(len(places)) if k not in picked]
    for i in sorted(picked, key=lambda k: places[k]):
        out.insert(min(range(len(out) + 1), key=lambda j: wrong(out, j, places[i])), i)     # the first of equal ones
    return out if total(out) < total(list(range(len(places)))) else None


def pick_cover(options):
    """Option to use as the mod cover: a fake cover option, else the first option with an image (in the default order:
    moving options is for the files they share and does not change the image)."""
    options = sorted(options, key=lambda o: o.place)
    for o in options:
        if o.is_cover and o.image:
            return o
    for o in options:
        if o.image:
            return o
    return None


def exclusive_groups(options):
    """Group the options of which only one should be picked (only groups of two or more, in list order).

    Options form a group when:
    - their files are exactly the same (if several are on, only the lowest in the list survives), or
    - their names differ only in numbers (Helm-01, Helm-02 ...) and they share at least one file.
      (e.g. the original look Helm-01 has 4 files, the other Helms have those 4 plus 55 hair fixes)
    """
    real = []
    for o in options:
        if o.kind != "option":
            continue
        keys = o.keys if o.keys is not None else o.compute_keys()
        if keys:
            real.append(o)
    parent = list(range(len(real)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    series = [_name_series(o.name) for o in real]
    for i in range(len(real)):
        for j in range(i + 1, len(real)):
            same_files = real[i].keys == real[j].keys
            same_series = series[i] is not None and series[i] == series[j] and not real[i].keys.isdisjoint(real[j].keys)
            if same_files or same_series:
                parent[find(j)] = find(i)
    groups = {}
    for i, o in enumerate(real):
        groups.setdefault(find(i), []).append(o)
    return [g for _root, g in sorted(groups.items()) if len(g) > 1]


def same_colour_others(groups, enabled, folder):
    """The enabled options of folder's colour group other than folder itself (to turn off for "one per colour")."""
    on = set(enabled)
    for g in groups:
        names = [o.folder for o in g]
        if folder in names:
            return [f for f in names if f != folder and f in on]
    return []


def _name_series(name):
    """The name with every run of digits replaced by '#'. None if it has no digits (not a numbered name)."""
    out = re.sub(r"\d+", "#", name.strip().lower())
    return out if "#" in out else None


def _words(s):
    return re.findall(r"[a-z0-9]+", s.lower())


def folder_extras(options):
    """What each option's folder name says beyond its display name, to show next to the name. {folder: text}

    Some authors keep the display name short (e.g. '-1- Helm-01') and describe the option only in the folder
    name ('Ver.R Numinous F-F -1- Helm-01-hood'). The part shared by all option folders is dropped first.
    If every word of the rest other than plain numbers is already in the display name, nothing is kept; if the
    rest starts with the display name, only what follows is kept ('hood'); otherwise the whole rest is kept.
    """
    opts = [o for o in options if o.kind == "option"]
    folders = [o.folder for o in opts]
    pre = os.path.commonprefix(folders) if len(folders) > 1 else ""
    cut = max(pre.rfind(" "), pre.rfind("_"))
    pre = pre[:cut + 1] if cut >= 0 else ""
    out = {}
    for o in opts:
        rest = o.folder[len(pre):].strip()
        name_words = _words(o.name)
        rest_words = _words(rest)
        if not rest_words:
            continue
        joined = " ".join(name_words)
        if all(w in joined for w in rest_words if not w.isdigit()):
            continue    # nothing new but numbers (e.g. 'Physics-body-01-heavy' for 'Physics-body-heavy')
        if rest_words[:len(name_words)] == name_words:
            # skip the characters that spell the display name, keep what follows
            need = sum(len(w) for w in name_words)
            pos = 0
            while need > 0 and pos < len(rest):
                if rest[pos].isalnum():
                    need -= 1
                pos += 1
            rest = rest[pos:].strip(" -_.")
        if rest:
            out[o.folder] = rest
    return out


# ---------------------------------------------------------------- installed mods

def _storage_base(mod_path):
    """fo.mohidden of the mod. One under an old name (mo2_options) is renamed first; if it cannot be (a program holds
    a file in it), the old one keeps being used."""
    new = os.path.join(mod_path, OPTIONS_DIR)
    if os.path.isdir(new):
        return new
    for name in OLD_OPTIONS_DIRS:
        old = os.path.join(mod_path, name)
        if os.path.isdir(old):
            try:
                os.rename(old, new)
            except OSError:
                return old
            break
    return new


def _is_tag(name):
    return len(name) == 6 and all(c in "0123456789abcdef" for c in name.lower())


def _state_names(folder):
    try:
        return sorted(n for n in os.listdir(folder) if n.lower().startswith("_state") and n.lower().endswith(".json")
                      and os.path.isfile(os.path.join(folder, n)))
    except OSError:
        return []


def _nested_root(base):
    """fo.mohidden/<tag> of a mod in the 0.3.0 layout, or None: a tag folder, when no state file sits in base itself
    (a mod being installed has its tag folder before its state file)."""
    if _state_names(base):
        return None
    try:
        tags = sorted(n for n in os.listdir(base) if _is_tag(n) and os.path.isdir(os.path.join(base, n)))
    except OSError:
        return None
    with_state = [t for t in tags if _state_names(os.path.join(base, t))]
    pick = (with_state or tags)[:1]
    return os.path.join(base, pick[0]) if pick else None


def is_nested(root):
    """Whether a storage folder (options_root) is the 0.3.0 one: fo.mohidden/<tag>."""
    return _is_tag(os.path.basename(root)) and os.path.basename(os.path.dirname(root)).lower() == OPTIONS_DIR


_OLD_OPTION = re.compile(r"^([0-9a-f]{6})-(\d+)$", re.I)


def _long_state(root):
    """The state file in a tag folder still named with 12 characters (_state_<tag>.json from 0.2.0), or None: in the
    0.3.0 layout it is named after the folder, _state_<tag[:6]>.json."""
    tag6 = os.path.basename(root).lower()
    states = _state_names(root)
    if not states or states[0].lower() == "_state_%s.json" % tag6:
        return None
    t = states[0][len("_state_"):-len(".json")].lower() if states[0].lower().startswith("_state_") else ""
    return states[0] if t.startswith(tag6) and len(t) > 6 else None


def _nested_name(folder, tag6):
    """The 0.3.0 name of a 0.2.0 storage folder of the mod with tag6: "abcdef-01" -> "001", its extras -> "extras";
    None for any other folder."""
    m = _OLD_OPTION.match(folder)
    if m and m.group(1).lower() == tag6.lower():
        return "%03d" % int(m.group(2))
    if folder.lower() in (EXTRAS_DIR, (tag6 + EXTRAS_SUFFIX).lower()):
        return EXTRAS_NESTED
    return None


def _finish_nest(root, names=None):
    """Rename the 0.2.0 folders left in a tag folder to their 0.3.0 names, the state file's names with them (the
    option table "dirs", the roots of the armor move records): written first, so a stop in between leaves an old
    folder that the next call finishes; a rename that fails is written back. True when nothing is left."""
    tag6 = os.path.basename(root).lower()
    if names is None:
        try:
            names = os.listdir(root)
        except OSError:
            return False
    plan = {}
    for n in names:
        new = _nested_name(n, tag6)
        if new is not None and os.path.isdir(os.path.join(root, n)) and not os.path.exists(os.path.join(root, new)):
            plan[n] = new
    states = _state_names(root)
    path = os.path.join(root, states[0]) if states else None
    state = None
    if path:
        try:
            with open(path, encoding="utf-8") as fh:
                state = json.load(fh)
        except (OSError, ValueError):
            return False
        if not isinstance(state, dict):
            state = None

    def renamed(fn):
        """Apply fn to every folder name the state file holds. Whether anything changed."""
        changed = False
        if isinstance(state.get("dirs"), dict):
            table = dict((fn(k), v) for k, v in state["dirs"].items())
            changed = table != state["dirs"]
            state["dirs"] = table
        # armor_move.STORES and armor_move.WEAPON
        for records in (state.get("armor_move"), state.get("hair_move"), state.get("weapon_move")):
            if not isinstance(records, list):
                continue
            for rec in records:
                if isinstance(rec, dict) and isinstance(rec.get("roots"), dict):
                    roots = dict((fn(k), v) for k, v in rec["roots"].items())
                    if roots != rec["roots"]:
                        rec["roots"] = roots
                        changed = True
        return changed

    def write():
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)

    def to_new(k):
        """A name of the table in the 0.3.0 form, unless its folder is on disk under the old name and stays."""
        if not isinstance(k, str):
            return k
        new = _nested_name(k, tag6)
        if new is None or (os.path.isdir(os.path.join(root, k)) and k not in plan):
            return k
        return new

    if state is not None and renamed(to_new):
        try:
            write()
        except OSError:
            return False
    failed = {}
    for old, new in sorted(plan.items()):
        try:
            os.rename(os.path.join(root, old), os.path.join(root, new))
        except OSError:
            failed[new] = old
    if failed and state is not None and renamed(lambda k: failed.get(k, k)):
        try:
            write()
        except OSError:
            pass
    long_name = _long_state(root)
    if long_name:
        try:
            os.rename(os.path.join(root, long_name), os.path.join(root, "_state_%s.json" % tag6))
        except OSError:
            return False
    return not failed


def nest_storage(mod_path):
    """Move a mod's storage to the 0.3.0 layout: the whole fo.mohidden into fo.mohidden/<tag> at once (through
    MOVING_DIR: one rename, then one more), then each folder renamed (_finish_nest). A step that cannot be done
    (a program holds a file) leaves a mod that still works, finished the next time. (storage folder now, whether it
    is all done.) A mod without a state file is left as it is."""
    moving = os.path.join(mod_path, MOVING_DIR)
    base = os.path.join(mod_path, OPTIONS_DIR)
    if os.path.isdir(moving) and not os.path.isdir(base):        # stopped right after the first rename
        tag = _tag_of_states(_state_names(moving))
        if tag:
            try:
                os.makedirs(base)
                os.rename(moving, os.path.join(base, tag[:6]))
            except OSError:
                return moving, False
    base = _storage_base(mod_path)
    nested = _nested_root(base) if os.path.basename(base).lower() == OPTIONS_DIR else None
    if nested:
        try:
            names = os.listdir(nested)
        except OSError:
            return nested, False
        tag6 = os.path.basename(nested)
        if not any(_nested_name(n, tag6) for n in names) and not _long_state(nested):
            return nested, True
        return nested, _finish_nest(nested, names)
    tag = _tag_of_states(_state_names(base))
    if not tag:
        return base, True
    try:
        os.rename(base, moving)
    except OSError:
        return base, False
    try:
        os.makedirs(os.path.join(mod_path, OPTIONS_DIR))
        os.rename(moving, os.path.join(mod_path, OPTIONS_DIR, tag[:6]))
    except OSError:
        try:
            if os.path.isdir(os.path.join(mod_path, OPTIONS_DIR)):
                os.rmdir(os.path.join(mod_path, OPTIONS_DIR))
            os.rename(moving, os.path.join(mod_path, OPTIONS_DIR))
            return os.path.join(mod_path, OPTIONS_DIR), False
        except OSError:
            return moving, False
    nested = os.path.join(mod_path, OPTIONS_DIR, tag[:6])
    return nested, _finish_nest(nested)


def _tag_of_states(names):
    for n in names:
        t = n[len("_state_"):-len(".json")] if n.lower().startswith("_state_") else ""
        if len(t) >= 6 and _is_tag(t[:6]):
            return t.lower()
    return None


_known_roots = {}       # mod folder -> its storage folder and the state file in it, once in the 0.3.0 layout


def options_root(mod_path):
    """The mod's storage folder: fo.mohidden/<tag> (0.3.0). A mod in an older layout is moved first (nest_storage);
    while it cannot be, its old folder keeps being used. A folder found in the 0.3.0 layout with its state file is
    kept in memory and used as long as that file is there: one look at a mod asks for it some five times, which took
    half the time of mod_paks."""
    known = _known_roots.get(mod_path)
    if known is not None:
        if os.path.isfile(known[1]):
            return known[0]
        del _known_roots[mod_path]
    root, done = nest_storage(mod_path)
    if done and is_nested(root):
        state = os.path.join(root, "_state_%s.json" % os.path.basename(root).lower())
        if os.path.isfile(state):
            _known_roots[mod_path] = root, state
    return root


def _needs_nest(mod_path):
    """Whether a mod's storage is not (all) in the 0.3.0 layout yet. File names only, nothing changed."""
    if os.path.isdir(os.path.join(mod_path, MOVING_DIR)):
        return True
    for name in OLD_OPTIONS_DIRS:
        if _state_names(os.path.join(mod_path, name)):
            return True
    base = os.path.join(mod_path, OPTIONS_DIR)
    if _state_names(base):
        return True
    nested = _nested_root(base)
    if not nested:
        return False
    tag6 = os.path.basename(nested)
    if _long_state(nested):
        return True
    try:
        return any(_nested_name(n, tag6) for n in os.listdir(nested) if os.path.isdir(os.path.join(nested, n)))
    except OSError:
        return False


def move_old_storage(mods_dir):
    """Move the storage of every mod in the mods folder to the 0.3.0 layout (nest_storage; 0.1.0 and 0.2.0 ones),
    once, when MO2 starts. (names of the mods moved all the way, names of those that could not be: they are tried
    again when used and at the next start)."""
    moved, failed = [], []
    try:
        mods = sorted(os.listdir(mods_dir), key=str.lower)
    except OSError:
        return moved, failed
    for m in mods:
        path = os.path.join(mods_dir, m)
        if not os.path.isdir(path) or not _needs_nest(path):
            continue
        _root, done = nest_storage(path)
        (moved if done else failed).append(m)
    return moved, failed


def extras_name(tag):
    return tag[:6] + EXTRAS_SUFFIX


def is_extras(folder):
    """Whether a folder in the storage folder is the extras folder (old or new name), not an option."""
    low = folder.lower()
    return low in (EXTRAS_DIR, EXTRAS_NESTED) or (low.endswith(EXTRAS_SUFFIX) and len(low) == 6 + len(EXTRAS_SUFFIX)
                                 and all(c in "0123456789abcdef" for c in low[:6]))


def _move_extras(root, tag):
    """Rename the old extras folder (_extras) in a storage folder to the mod's own name (tag: _state_tag of the mod).
    The folder in use."""
    old = os.path.join(root, EXTRAS_DIR)
    if not tag:
        return old
    new = os.path.join(root, extras_name(tag))
    if os.path.isdir(old) and not os.path.isdir(new):
        try:
            os.rename(old, new)
        except OSError:
            return old
    return new if os.path.isdir(new) or not os.path.isdir(old) else old


def extras_root(mod_path):
    """The folder holding a mod's files outside every option: <storage>/extras (0.3.0); in a mod not moved yet the
    0.2.0 name (an 0.1.0 _extras renamed to it first)."""
    root = options_root(mod_path)
    if is_nested(root):
        return os.path.join(root, EXTRAS_NESTED)
    return _move_extras(root, _state_tag(mod_path))


# --- armors the mods change. Armor mods (Mangie's and others) put the armor's files under folders named after its
# number ("013_001": series 013, variant 001), in the prefabs and in the models of the female (ch03, mh03) and the
# male (ch02, mh02) hunter. Mangie's Armor Replacement Editor (kept in the extras of her Essentials) names them.
ARMOR_PATHS = (re.compile(r"[\\/]_prefab[\\/]armor[\\/](?:female|male)[\\/](\d{3})[\\/](\d{3})[\\/]", re.I),
               re.compile(r"[\\/]character[\\/](?:ch|mh)0[23][\\/](\d{3})[\\/](\d{3})[\\/]", re.I))
ARMOR_EDITOR_FOLDER = "Armor_Replacement_Editor"
ARMOR_LIST = "armor_list.txt"


def armor_match(folder):
    """(armor "005_000", body "M"/"F") of an armor folder, or None. The body wearing it: the prefab folder
    Male/Female, the model folder ch02/mh02 (male) or ch03/mh03 (female). Any body can wear either design: the
    armor number's last part tells the design (000 male, 001 female, as armor_names.json gives it)."""
    for pattern in ARMOR_PATHS:
        m = pattern.search(folder + os.sep)
        if m:
            low = m.group(0).lower()
            body = "F" if ("female" in low or re.search(r"[\\/](?:ch|mh)03[\\/]", low)) else "M"
            return m.group(1) + "_" + m.group(2), body
    return None


def walk_files(top):
    """(folder, file names) of a folder and every folder in it, as os.walk gives them (links to folders not followed),
    without its question to the disk for each folder whether it is a link: the listing already tells. A quarter of
    the time for a mod with hundreds of option folders (2026-12-24)."""
    dirs, files = [], []
    try:
        with os.scandir(top) as entries:
            for e in entries:
                try:
                    is_dir = e.is_dir()
                except OSError:
                    is_dir = False
                if not is_dir:
                    files.append(e.name)
                elif not e.is_symlink():
                    dirs.append(e.path)
    except OSError:
        return
    yield top, files
    for d in dirs:
        yield from walk_files(d)


def _armor_files(mod_path):
    """The files in the armor folders at the top of a mod, as paths from the mod folder ("natives/..."), and the
    folders with files that are not armor folders."""
    files, other = [], []
    for dp, fn in walk_files(os.path.join(mod_path, "natives")):
        if not fn:
            continue
        if armor_match(dp):
            rel = os.path.relpath(dp, mod_path)
            files.extend(rel + "/" + n for n in fn)
        else:
            other.append(dp)
    return files, other


def armor_spots(mod_path):
    """{(armor, body)} the loose files at the top of a mod change (what the game gets from it). Paks are not read.
    The body is the one whose game prefab uses the file (armor_move.spots_of): a file under ch02 is often the female
    body's too, so the folder alone does not tell."""
    return armor_spots_of_files(_armor_files(mod_path)[0])


# --- weapons: their model folders art/model/item/itNN/XX/YYYY (NN the weapon type 00-13, XXYYYY the model number;
# other itNN are other items), or its prefab GameDesign/Equip/_Prefab/Weapon/WpNN/XX/YYYY (a mod pointing the weapon
# at a model of its own elsewhere). A spot is ("it03/00/0022", WEAPON), beside the armors' (armor, body).
WEAPON = "W"
WEAPON_TYPES = 14
WEAPON_PATHS = (re.compile(r"/art/model/item/it(\d{2})/(\d{2})/(\d{4})/", re.I),
                re.compile(r"/_prefab/weapon/wp(\d{2})/(\d{2})/(\d{4})/", re.I))


def weapon_match(folder):
    """("it03/00/0022", WEAPON) of a weapon model or prefab folder (or a folder in it), or None."""
    folder = folder.replace("\\", "/") + "/"
    for pattern in WEAPON_PATHS:
        m = pattern.search(folder)
        if m and int(m.group(1)) < WEAPON_TYPES:
            return "it%s/%s/%s" % m.groups(), WEAPON
    return None


def is_weapon(spot):
    return spot[1] == WEAPON


# The files of a weapon type, not of one weapon: its effects (Art/VFX/EffectEditor/Weapon/it03) and its sound
# (Sound/Wwise/Wp03_Cmn_m.sbnk). A mod with them changes every weapon of the type, and moving a weapon moves none.
EFFECTS, SOUND = "effects", "sound"
WEAPON_SHARED = ((re.compile(r"/art/vfx/effecteditor/weapon/it(\d{2})/", re.I), EFFECTS),
                 (re.compile(r"/sound/wwise/wp(\d{2})_cmn[^/]*$", re.I), SOUND))


def weapon_shared(files):
    """{("03", EFFECTS), ("02", SOUND)}: the weapon types whose shared effects or sound these files change (paths
    from the mod or the option folder). The player's own effects (Player/pl_cm: sword trails) name no type."""
    out = set()
    for f in files:
        f = "/" + f.replace("\\", "/")
        for pattern, what in WEAPON_SHARED:
            m = pattern.search(f)
            if m and int(m.group(1)) < WEAPON_TYPES:
                out.add((m.group(1), what))
    return out


def weapon_shared_of_mod(mod_path):
    """weapon_shared of the loose files at the top of a mod (of an option mod: of its enabled options). Paks are
    not read. Remembered for an option mod (remembered)."""
    def look():
        files = []
        for dp, fn in walk_files(os.path.join(mod_path, "natives")):
            files.extend(os.path.join(dp, n) for n in fn)
        return sorted(map(list, weapon_shared(os.path.relpath(f, mod_path) for f in files)))
    return {tuple(s) for s in remembered(mod_path, "shared", look)}


# --- hairstyles: the hunter's hair models art/model/character/ch01/CCC/0/NNN (CCC 000 male, 001 female; other CCC are
# non-player characters' hair) and their prefabs GameDesign/Equip/_Prefab/Hair/ch01_CCC_0NNN.pfb. A spot is
# ("001/0501", HAIR). ch01/CCC/1 and /2 are other parts of the head, not hair.
HAIR = "H"
HAIR_BODIES = {"000": "M", "001": "F"}
_HAIR_MODEL = re.compile(r"/character/ch01/(\d{3})/0/(\d{3})/", re.I)
_HAIR_PREFAB = re.compile(r"/_prefab/hair/ch01_(\d{3})_(\d{4})\.pfb(?:\.\d+)?$", re.I)
# a helm's hair adjust files (ch02/ch03 ... /3/hair/): they tell how hair sits under that helm
_HAIR_ADJUST = re.compile(r"/character/(?:ch|mh)0[23]/\d{3}/\d{3}/3/hair/", re.I)


def hair_match(folder):
    """("001/0501", HAIR) of a hair model folder (or a folder in it), or None."""
    m = _HAIR_MODEL.search(folder.replace("\\", "/") + "/")
    return ("%s/0%s" % m.groups(), HAIR) if m else None


def hair_of_path(path):
    """The hairstyle spot of a file path: its model folder or, for a prefab, its name; None if neither."""
    path = "/" + path.replace("\\", "/")
    m = _HAIR_PREFAB.search(path)
    if m:
        return "%s/%s" % m.groups(), HAIR
    return hair_match(os.path.dirname(path))


def is_hair(spot):
    return spot[1] == HAIR


def is_armor(spot):
    return spot[1] not in (WEAPON, HAIR)


# --- non-player characters' outfits: the body models art/model/character/ch04/0/04/00/72 (ch04_004_0072: the character
# 004, the outfit 0072). Only shown, for the characters in hair_names.json: they are no spots, so the overlap warning
# and the "Move" windows do not know them.
_OUTFIT_MODEL = re.compile(r"/character/ch04/(\d)/(\d{2})/(\d{2})/(\d{2})/", re.I)


# the physics of the cloak for the cold (0050): Gemma's and Nata's cloaks use Werner's, so they do not tell whose it is
_OUTFIT_CLOAK_PHYSICS = re.compile(r"/ch04/\d/\d{2}/00/50/[^/]*\.(?:chain2?|clsp|jcns)\.", re.I)


def outfits_of_files(files):
    """{"004/0072"}: the characters' outfits these file paths change."""
    files = ("/" + f.replace("\\", "/") for f in files)
    found = (_OUTFIT_MODEL.search(f) for f in files if not _OUTFIT_CLOAK_PHYSICS.search(f))
    return {"%s%s/%s%s" % m.groups() for m in found if m}


def outfits_of_mod(mod_path):
    """outfits_of_files of the loose files at the top of a mod and of its paks (as equip_spots reads them: by the
    hashes in equip_hashes.json, of an option mod its enabled options'). Remembered for an option mod."""
    def look():
        out = set()
        for dp, fn in walk_files(os.path.join(mod_path, "natives")):
            if _OUTFIT_MODEL.search(dp.replace("\\", "/") + "/"):
                out |= outfits_of_files(dp + "/" + n for n in fn)
        for path in _paks_in_use(mod_path):
            table = outfit_hash_table()
            out |= {table[h] for h in pak_toc(path) or () if h in table}
        return [[key, ""] for key in sorted(out)]
    return {key for key, _nothing in remembered(mod_path, "outfits", look)}


def outfit_labels(outfits, names):
    """['Alma "Scrivener's Coat"', "Nata"]: the shown names of these outfits, in the order of their numbers (names:
    equip_display_names). A model without a name (a part of the outfits) gives the character alone, and only when no
    outfit of the character is named. Characters the table does not have are left out."""
    out = []
    people = sorted({key[:3] for key in outfits})
    for person in people:
        named = [names["outfit/" + key] for key in sorted(outfits) if key[:3] == person and "outfit/" + key in names]
        if not named and "outfit/" + person in names:
            named = [names["outfit/" + person]]
        out.extend(named)
    return out


def has_hair(files):
    """Whether these file paths have a hairstyle (a hair model or prefab): a hair mod."""
    return any(hair_of_path(f) for f in files)


def _without_hair_adjust(files, spots, hair_mod=False):
    """The files to read armors from: with a hair model among the spots (or hair_mod: the mod has one in another
    option), not the helms' hair adjust files (a hair mod ships them for the helms its hair is fitted to; they are not
    an armor it changes). An armor file of the mod still makes its armor's row, and the hair adjust files of that helm
    go with it as before."""
    if not hair_mod and not any(is_hair(s) for s in spots):
        return files
    return [f for f in files if not _HAIR_ADJUST.search("/" + f.replace("\\", "/"))]


def equip_match(folder):
    return armor_match(folder) or weapon_match(folder)


def equip_spots(mod_path):
    """armor_spots and the weapons: what the warning and the preview tab look at. The mod's paks too, by the hashes
    of their files known from equip_hashes.json (pak_spots): of an option mod the paks of its enabled options
    (mod_paks), of any other mod the paks at its top (numbered names included: the game reads those itself).
    Remembered for an option mod (remembered)."""
    return {tuple(s) for s in remembered(mod_path, "spots", lambda: sorted(map(list, _look_equip_spots(mod_path))))}


def _look_equip_spots(mod_path):
    files, other = _armor_files(mod_path)
    out = set()
    for dp in other:
        spot = weapon_match(dp) or hair_match(dp)
        if spot:
            out.add(spot)
        elif dp.replace("\\", "/").lower().endswith("/_prefab/hair"):
            out |= {s for s in (hair_of_path(os.path.join(dp, n)) for n in os.listdir(dp)) if s}
    out |= armor_spots_of_files(_without_hair_adjust(files, out))
    for path in _paks_in_use(mod_path):
        out |= pak_spots(path)
    return out


def _paks_in_use(mod_path):
    """The paks equip_spots reads: of an option mod those of its enabled options, of any other those at its top. Of
    both also those in the mod's own pak_mods folder, which the game reads there (pak_mods_paks)."""
    own = [os.path.join(mod_path, PAK_FOLDER, n) for n in pak_mods_paks([mod_path])]
    if is_managed(mod_path):
        return [p for p, _k, _n in mod_paks(mod_path)] + own
    try:
        names = os.listdir(mod_path)
    except OSError:
        names = []
    return [os.path.join(mod_path, n) for n in names
            if n.lower().endswith(".pak") and os.path.isfile(os.path.join(mod_path, n))] + own


def table_folder():
    """Where the plugin's tables (the *_names.json, *_refs.json and equip_hashes.json files) are read from: the plugin
    folder. tables.py replaces this function, as newer ones can be downloaded."""
    return os.path.dirname(os.path.abspath(__file__))


def table_path(own):
    """The file to read in place of the plugin's own table."""
    return os.path.join(table_folder(), os.path.basename(own))


EQUIP_HASHES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "equip_hashes.json")  # dev\build_equip_hashes.py
_equip_hashes = {}


def equip_hash_table(path=None):
    """{path hash: (armor, body) or (model, WEAPON)} from equip_hashes.json (read once). A missing or broken table
    gives {}: the paks are then not read."""
    path = path or table_path(EQUIP_HASHES)
    if path not in _equip_hashes:
        out = {}
        try:
            with open(path, encoding="utf-8") as fh:
                for key, hashes in json.load(fh)["spots"].items():
                    spot = tuple(key.split("|", 1))
                    for h in hashes:
                        out[h] = spot
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            out = {}
        _equip_hashes[path] = out
    return _equip_hashes[path]


_outfit_hashes = {}


def outfit_hash_table(path=None):
    """{path hash: "000/0070"}: the characters' outfits in equip_hashes.json (read once); {} if it has none."""
    path = path or table_path(EQUIP_HASHES)
    if path not in _outfit_hashes:
        try:
            with open(path, encoding="utf-8") as fh:
                out = {h: key for key, hashes in json.load(fh)["outfits"].items() for h in hashes}
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            out = {}
        _outfit_hashes[path] = out
    return _outfit_hashes[path]


_known_equip = {}


def has_new_equipment(spots, names):
    """Whether one of these (equip_spots) is equipment the tables do not have yet: added to the game after they were
    made. names: equip_display_names. Only where the player's equipment is: the hunter's armor and hair, and the
    weapon folders with named weapons (so not kinsects). A model that has no name in the game but was in it already is in
    equip_hashes.json."""
    unnamed = [s for s in spots if s[0] not in names and (s[1] != HAIR or s[0][:3] in HAIR_BODIES)]
    if not unnamed:
        return False
    path = table_path(EQUIP_HASHES)
    if path not in _known_equip:
        _known_equip[path] = {key for key, _body in equip_hash_table(path).values()}
    folders = {k[:7] for k in names if k.startswith("it") and len(k) > 7}
    return any(s[0] not in _known_equip[path] and (s[1] != WEAPON or s[0][:7] in folders) for s in unnamed)


def pak_spots(pak_path, table=None):
    """The spots of the files in a mod pak whose paths are in the table (a pak keeps only their hashes). An unreadable
    pak gives none."""
    toc = pak_toc(pak_path)
    if not toc:
        return set()
    table = equip_hash_table() if table is None else table
    return {table[h] for h in toc if h in table}


def armors_in(mod_path):
    """The armors ("005_000") the loose files at the top of a mod change, on any body."""
    return {armor for armor, _body in armor_spots(mod_path)}


def armor_overlaps(mods):
    """mods {name: folder}: {(armor, body): [names of the mods that change it]} for the armors two or more of them
    change on the same body (another body has files of its own), and the weapons ((model, WEAPON)) the same way."""
    by_spot = {}
    for name, path in mods.items():
        for spot in equip_spots(path):
            by_spot.setdefault(spot, []).append(name)
    return {s: sorted(names, key=str.lower) for s, names in by_spot.items() if len(names) > 1}


def _files_in_game(mod_path):
    """What a mod gives the game: ({path hash: path} of its loose files, hashes in the paks sent to the game by the
    MO2 priority, hashes in its other paks (its own pak_mods, numbered names), whose place in the order is not known)."""
    loose = {}
    for dp, names in walk_files(os.path.join(mod_path, "natives")):
        rel = os.path.relpath(dp, mod_path).replace("\\", "/")
        for n in names:
            if not n.lower().endswith(".mohidden"):
                loose[path_hash(rel + "/" + n)] = rel + "/" + n
    ranked = [p for p, _k, _n in mod_paks(mod_path)]
    known = {os.path.normcase(p) for p in ranked}
    sure, unsure = set(), set()
    for p in ranked:
        sure |= pak_toc(p) or set()
    for p in _paks_in_use(mod_path):
        if os.path.normcase(p) not in known:
            unsure |= pak_toc(p) or set()
    return loose, sure, unsure


def overlap_winner(mod_path, other_path, spot, other_higher):
    """Whether the game uses the other mod's files of this gear (True) or this mod's (False), other_higher: the other
    has the higher MO2 priority. A loose file wins over a pak whatever the priority (REFramework does not look in the
    paks for a file that is there loose); else the higher priority wins. None when it cannot be said: the two have no
    file of the gear in common, each wins some, or a pak whose place is not known is in it."""
    loose, sure, unsure = _files_in_game(mod_path)
    loose2, sure2, unsure2 = _files_in_game(other_path)
    table = equip_hash_table()
    won = set()
    for h in (set(loose) | sure | unsure) & (set(loose2) | sure2 | unsure2):
        path = loose.get(h) or loose2.get(h)
        if table.get(h) != spot and not (path and spot in equip_spots_of_files([path])):
            continue
        if (h in loose) != (h in loose2):
            won.add(h in loose2)
        elif h not in loose and (h in unsure or h in unsure2):
            return None
        else:
            won.add(bool(other_higher))
    return won.pop() if len(won) == 1 else None


# --- overlaps the user turned off in the preview tab (on purpose): left out of the MO2 warning. Kept by armor, body
# and the mods together, so a third mod on the same armor is warned about again.
def armor_muted_key(spot, mods):
    return (spot[0], spot[1], tuple(sorted(mods, key=str.lower)))


def load_armor_muted(path):
    """The overlaps turned off ({armor_muted_key}); none if the file is missing or broken."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return {(a, b, tuple(m)) for a, b, m in data if isinstance(a, str) and isinstance(b, str)
                and isinstance(m, list) and all(isinstance(x, str) for x in m)}
    except (OSError, ValueError, TypeError):
        return set()


def save_armor_muted(path, keys):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(sorted([a, b, list(m)] for a, b, m in keys), fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def prune_armor_muted(keys, installed):
    """Forget the overlaps of mods no longer installed (installed: the names of the mods in MO2)."""
    have = {n.lower() for n in installed}
    return {k for k in keys if all(m.lower() in have for m in k[2])}


def armor_unmuted(found, muted):
    """The overlaps of armor_overlaps that were not turned off."""
    return {spot: mods for spot, mods in found.items() if armor_muted_key(spot, mods) not in muted}


def armor_spots_of_files(files):
    """{(armor, body)} of these file paths ("natives/..."; an option's files in the archive, before it is installed,
    or a mod's own). See armor_spots for the body."""
    from . import armor_move        # it imports this module
    return armor_move.spots_of(f[f.replace("\\", "/").lower().find("natives/"):] for f in files
                               if "natives/" in f.replace("\\", "/").lower())


def equip_spots_of_files(files, hair_mod=False):
    """armor_spots_of_files with the weapons and the hairstyles. hair_mod: the mod has a hairstyle in another of its
    options (the options window looks at one option at a time), so these hair adjust files are not armors either."""
    out = set()
    for f in files:
        spot = weapon_match(os.path.dirname("/" + f.replace("\\", "/"))) or hair_of_path(f)
        if spot:
            out.add(spot)
    return out | armor_spots_of_files(_without_hair_adjust(files, out, hair_mod))


MANGIE_TAG = "[mm]"                         # in the names of Mangie's options
ESSENTIALS_KEYWORD = "essential files"      # in the names of her Essentials' options


def is_essentials(mod_path):
    """Whether a mod is Mangie's Essentials (one of its enabled options is her essential files). Its files fix
    several armors for her outfits, so the preview tab does not list them as the armors the mod changes."""
    return any(MANGIE_TAG in n.lower() and ESSENTIALS_KEYWORD in n.lower()
               for n in load_state(mod_path).get("enabled") or [] if isinstance(n, str))


ARMOR_LINE_MOST = 5     # armors named in the armor line; the rest are counted


MANGIE_ORIGINAL = "mangie_armor_original"   # in a mod's state file: the armor before the Mangie mod tools changed it


def armor_originals(mod_path, spots):
    """{(armor, body): [the armors the mod's files were for before]} for those of spots that were changed: by
    "Move armor" (its records, armor_move.origins) or else by the Mangie mod tools (one armor kept for the mod: every
    armor of the mod that is not that one). Changed by both, the Mangie mod tools first: the one kept there is the
    first, so it is given for the moved armors when nothing else of the mod can be what it was kept for (every armor
    moved, all from one). A hairstyle ("001/0518", HAIR) moved by "Move hairstyle": the models it
    was ("001/0501"). A weapon ("it03/00/0022", WEAPON) moved by "Move weapon": the models it was. The one place the
    windows read it from."""
    from . import armor_move        # it imports this module
    moved = armor_move.origins(armor_move.history(mod_path))
    hairs = {}
    if any(spot[1] == HAIR for spot in spots):
        hairs = armor_move.origins(armor_move.history(mod_path, armor_move.HAIR))
    weapons = {}
    if any(spot[1] == WEAPON for spot in spots):
        weapons = armor_move.origins(armor_move.history(mod_path, armor_move.WEAPON))
    first = load_state(mod_path).get(MANGIE_ORIGINAL)
    first = first if isinstance(first, str) and first else None
    armors = [s for s in spots if is_armor(s)]
    if first and armors and all(s in moved for s in armors) and len(set(a for s in armors for a in moved[s])) == 1:
        moved = {}                  # the editor's armor in between is not the first one
    out = {}
    for spot in spots:
        if spot[1] == WEAPON:       # "Move weapon": a row is a model ("it03/00/0022", "")
            was = weapons.get((spot[0], ""))
            if was:
                out[spot] = list(was)
            continue
        if spot[1] == HAIR:         # "Move hairstyle": a row is a model with both bodies ("0518", "")
            was = hairs.get((spot[0][4:], ""))
            if was:
                out[spot] = ["%s/%s" % (spot[0][:3], num) for num in was]
            continue
        if spot in moved:
            out[spot] = list(moved[spot])
        elif first and spot[0] != first:
            out[spot] = [first]
    return out


def original_names(armors, names, body):
    """The names to show for the armors of armor_originals: "Chata (F-F)", the number when the table has no name."""
    return [with_body(names[a], body) if names.get(a) else a for a in armors]


def armor_line(spots, names, others, most=ARMOR_LINE_MOST, group=True, color_text="%d colors", before=None):
    """([(label "Conga (F-F)", [other mods that change it]) sorted by label, the first `most`], how many more).
    names from armor_display_names, others {(armor, body): [mods]}. group: the colour folders of a Gogma Artian
    weapon (weapon_colors) and its model as one: "Headsman's Hamus (Long Sword) · 9 colors" (color_text).
    before (armor_originals): an armor in it gets a third item, the names of the armors it was before; a hairstyle
    the numbers it was ("No. 30"). A hairstyle on both bodies is one item either way: "No. 18 (M·F)"."""
    colors = weapon_colors() if group else {}
    merged = {}         # the spot shown for a group (the weapon's model): [colour count, {other mods}]
    single = []
    hairs = {}          # a hairstyle's label: [{bodies}, {other mods}, [labels it was]] ("No. 18 (M·F)": the same number on both)
    for spot in spots:
        if spot[1] == HAIR:         # both bodies of a number at once, also in the hover text (group=False)
            label, body = hair_label(spot[0], names)
            entry = hairs.setdefault(label, [set(), set(), []])
            entry[0].add(body)
            entry[1].update(others.get(spot, []))
            for old in (before or {}).get(spot, ()):
                if hair_label(old, names)[0] not in entry[2]:
                    entry[2].append(hair_label(old, names)[0])
            continue
        base = colors.get(spot[0]) if spot[1] == WEAPON else None
        if base is None and spot[1] == WEAPON and any(colors.get(s[0]) == spot[0] for s in spots):
            base = spot[0]          # the model of a weapon whose colours are here too
        if base is None:
            item = (spot_label(spot, names), sorted(others.get(spot, []), key=str.lower))
            if before and before.get(spot):
                item += (original_names(before[spot], names, spot[1]),)
            single.append(item)
            continue
        entry = merged.setdefault(base, [0, set()])
        if spot[0] != base:
            entry[0] += 1
        entry[1].update(others.get(spot, []))
    for base, (count, mods) in merged.items():
        label = spot_label((base, WEAPON), names)
        if count:
            label += " \u00b7 " + color_text % count
        single.append((label, sorted(mods, key=str.lower)))
    for label, (bodies, mods, was) in hairs.items():
        bodies = "\u00b7".join(b for b in ("M", "F") if b in bodies)
        item = ("%s (%s)" % (label, bodies) if bodies else label, sorted(mods, key=str.lower))
        single.append(item + (was,) if was else item)
    items = sorted(single, key=lambda t: _natural(t[0].lower()) if hairs else t[0].lower())     # hair: No. 9, No. 10
    return items[:most], max(len(items) - most, 0)


def _natural(text):
    """A sort key that puts "No. 9" before "No. 10"."""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", text)]


def with_body(label, body):
    """"Conga (F)" on the female body: "Conga (F-F)" (body-design, as Ver.R names its mods); a model for both
    designs gets the body alone: "Bale (F)"."""
    if body not in ("M", "F"):
        return label
    m = re.match(r"^(.*) \(([MF])\)$", label)
    if m:
        return "%s (%s-%s)" % (m.group(1), body, m.group(2))
    return "%s (%s)" % (label, body)


def spot_label(spot, names):
    """The shown name of an armor ("Conga (F-F)"), a weapon ("Zoh Rafel (Long Sword)") or a hairstyle ("No. 30 (F)",
    hair_labels); a weapon the table does not name: its type and model number ("Long Sword 00/0040")."""
    key, body = spot
    if body == HAIR:
        label, hair_body = hair_label(key, names)
        return "%s (%s)" % (label, hair_body) if hair_body else label
    if body == WEAPON:
        if key in names:
            return names[key]
        return "%s %s" % (names.get(key[:4], key[:4]), key[5:])
    return with_body(names.get(key, key), body)


def read_armor_list(path):
    """{"005_000": "Leather (M)"} from an armor_list.txt; {} if it cannot be read."""
    out = {}
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as fh:
            for line in fh:
                parts = line.strip().split(None, 1)
                if len(parts) == 2 and re.match(r"^\d{3}_\d{3}$", parts[0]):
                    out[parts[0]] = parts[1]
    except OSError:
        pass
    return out


ARMOR_NAMES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "armor_names.json")   # dev\build_armor_names.py


def armor_display_names(lang, extra=None, path=None):
    """{"013_001": "Conga (F)"}: the names in armor_names.json (made from the game's data) in that language (English
    if it has none there), then extra (Mangie's list) for the numbers the table does not have."""
    out = dict(extra or {})
    try:
        with open(path or table_path(ARMOR_NAMES), encoding="utf-8") as fh:
            table = json.load(fh)
    except (OSError, ValueError):
        return out
    if not isinstance(table, dict):
        return out
    for armor, entry in table.items():
        if not isinstance(entry, dict):
            continue
        name = entry.get(lang) or entry.get("en")
        if not isinstance(name, str) or not name:
            continue
        sex = entry.get("sex")
        out[armor] = "%s (%s)" % (name, sex) if sex in ("M", "F") else name
    return out


WEAPON_NAMES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "weapon_names.json")  # dev\build_weapon_names.py


def weapon_display_names(lang, path=None):
    """{"it03/00/0022": "Zoh Rafel (Long Sword, Zoh Shia Tree)", "it03": "Long Sword"}: weapon_names.json in that
    language (English if it has none there); the types alone are for the weapons it does not name. The tree is the
    one the game's smithy lists the weapon under; a weapon in none (Artian, DLC) has the type alone."""
    try:
        with open(path or table_path(WEAPON_NAMES), encoding="utf-8") as fh:
            table = json.load(fh)
        types, models = table["types"], table["models"]
        series = table.get("series")
        if not isinstance(types, dict) or not isinstance(models, dict):
            return {}
        if not isinstance(series, dict):
            series = {}
    except (OSError, ValueError, TypeError, KeyError):
        return {}

    def pick(entry):
        name = entry.get(lang) or entry.get("en") if isinstance(entry, dict) else None
        return name if isinstance(name, str) and name else None
    out = {}
    for number, entry in types.items():
        name = pick(entry)
        if name:
            out["it" + number] = name
    for key, entry in models.items():
        name = pick(entry)
        if name:
            tree = pick(series.get(entry.get("series")))
            notes = [t for t in (out.get(key[:4]), tree) if t]
            out[key] = "%s (%s)" % (name, ", ".join(notes)) if notes else name
    return out


_weapon_colors = {}


def weapon_colors(path=None):
    """{colour folder "it03/10/0008": its Gogma Artian weapon's model "it03/00/0020"} from weapon_names.json (read
    once)."""
    path = path or table_path(WEAPON_NAMES)
    if path not in _weapon_colors:
        out = {}
        try:
            with open(path, encoding="utf-8") as fh:
                for key, entry in json.load(fh)["models"].items():
                    if isinstance(entry, dict) and isinstance(entry.get("color_of"), str):
                        out[key] = entry["color_of"]
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
        _weapon_colors[path] = out
    return _weapon_colors[path]


def equip_display_names(lang, extra=None, hair_texts=None):
    """armor_display_names, weapon_display_names and hair_labels (hair_texts, see there) together (their keys do not
    clash: "005_000", "it03/00/0022", "001/0501")."""
    out = armor_display_names(lang, extra)
    out.update(weapon_display_names(lang))
    out.update(hair_labels(hair_texts, lang=lang))
    return out


HAIR_NAMES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hair_names.json")    # dev\build_hair_names.py
# the editor's number, a non-player character's hair, a model not known, a DLC hairstyle's number and name
HAIR_TEXTS = ("No. %d", "NPC %s", "Model %s", '%s "%s"')
_HAIR_TEXTS_KEY = HAIR      # where hair_labels keeps the texts, for the models the table does not have


def hair_labels(texts=None, path=None, lang="en"):
    """{"001/0501": "No. 30"} for the hairstyles in hair_names.json: the number the character editor shows, with
    a DLC hairstyle's name in that language (English if it has none there): 'No. 46 "Hero's Topknot"'; a non-player
    character's hair "NPC 524" (with its variant: "NPC 900-3"), with the character's name when the table has it:
    'NPC 500-1 "Alma"' (also kept as "npc/500", for variants the table does not list); one the editor does not show
    "Model 0999". The characters' outfits (outfit_labels) too: "outfit/000": "Alma", "outfit/000/0070": with its name.
    texts: the texts of HAIR_TEXTS in the language shown (the first three alone still do). The body (M/F) is added by
    hair_label."""
    texts = tuple(texts or HAIR_TEXTS)
    out = {_HAIR_TEXTS_KEY: texts}
    try:
        with open(path or table_path(HAIR_NAMES), encoding="utf-8") as fh:
            table = json.load(fh)
        items = list(table["models"].items())
        dlc = table.get("dlc")
        dlc = dlc if isinstance(dlc, dict) else {}
        npc = table.get("npc")
        npc = npc if isinstance(npc, dict) else {}
        outfits = table.get("outfits")
        outfits = outfits if isinstance(outfits, dict) else {}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        items, dlc, npc, outfits = [], {}, {}, {}
    for number, entry in npc.items():
        name = entry.get(lang) or entry.get("en") if isinstance(entry, dict) else None
        if isinstance(name, str) and name:
            out["npc/" + number] = name
    joined = texts[3] if len(texts) > 3 else HAIR_TEXTS[3]
    for person, entry in outfits.items():
        who = out.get("npc/%s" % entry.get("npc")) if isinstance(entry, dict) else None
        if not who:
            continue
        out["outfit/" + person] = who
        own = entry.get("names")
        for number, name in (own if isinstance(own, dict) else {}).items():
            name = name.get(lang) or name.get("en") if isinstance(name, dict) else None
            if isinstance(name, str) and name:
                out["outfit/%s/%s" % (person, number)] = joined % (who, name)
    for key, number in items:
        if not isinstance(key, str) or not re.match(r"^\d{3}/\d{4}$", key):
            continue
        if isinstance(number, int) and key[:3] in HAIR_BODIES:
            out[key] = texts[0] % number
            entry = dlc.get(str(number))
            name = entry.get(lang) or entry.get("en") if isinstance(entry, dict) else None
            if isinstance(name, str) and name:
                out[key] = joined % (out[key], name)
        elif key[:3] not in HAIR_BODIES:
            out[key] = _npc_hair(key, out)
    return out


def _npc_hair(key, names):
    texts = names.get(_HAIR_TEXTS_KEY) or HAIR_TEXTS
    variant = int(key[4:])
    label = texts[1] % (key[:3] + ("-%d" % variant if variant else ""))
    name = names.get("npc/" + key[:3])
    return (texts[3] if len(texts) > 3 else HAIR_TEXTS[3]) % (label, name) if name else label


def hair_label(key, names):
    """(label, body "M"/"F" or "") of a hairstyle model: from hair_labels in names; a model the table does not have
    gets its number ("Model 0525"), a non-player character's "NPC 530"."""
    texts = names.get(_HAIR_TEXTS_KEY) or HAIR_TEXTS
    body = HAIR_BODIES.get(key[:3], "")
    label = names.get(key)
    if not isinstance(label, str):
        label = texts[2] % key[4:] if body else _npc_hair(key, names)
    return label, body


def armor_list_names(mod_paths):
    """Armor names from the armor list of the first of these mods that keeps Mangie's editor in its extras."""
    for mod_path in mod_paths:
        root = os.path.join(options_root(mod_path), "")
        if not os.path.isdir(root):
            continue
        path = os.path.join(extras_root(mod_path), ARMOR_EDITOR_FOLDER, ARMOR_LIST)
        if os.path.isfile(path):
            return read_armor_list(path)
    return {}


def is_managed(mod_path):
    return os.path.isdir(options_root(mod_path))


def has_fomod(paths):
    """Whether the archive carries a FOMOD installer (fomod/ModuleConfig.xml). MO2's FOMOD installer reads its
    descriptions, images and choice rules, so such archives are left to it, even when they also hold modinfo.ini."""
    return any(p.replace("\\", "/").lower().endswith("fomod/moduleconfig.xml") for p in paths)


def _filled_options(mod_path):
    """The option folders with a file in one of their folders (loose files). Remembered (remembered): finding the
    first file goes down some ten folders for each option."""
    root = options_root(mod_path)

    def look():
        return [[folder, ""] for folder in sorted(os.listdir(root)) if os.path.isdir(os.path.join(root, folder))
                and any(fn and dp != os.path.join(root, folder) for dp, fn in walk_files(os.path.join(root, folder)))]
    return {folder for folder, _ in remembered(mod_path, "filled", look)}


def _top_files(base, filled):
    """The files right in an option folder and, if it is filled (_filled_options), a stand-in for its loose files:
    enough for the option's name, image, paks and kind."""
    try:
        with os.scandir(base) as entries:
            rel = [e.name for e in entries if not e.is_dir()]
    except OSError:
        rel = []
    return rel + ["natives/..."] if filled else rel


def scan_installed(mod_path, top_only=False):
    """Options of an installed mod, in list order: the user's if options were moved (set_order), else added_order_key.
    Empty list if the mod is not managed.
    top_only: the folders in the option folders are not gone through (_top_files), so the loose files are not
    listed. For the preview tab and the menu."""
    root = options_root(mod_path)
    if not os.path.isdir(root):
        return []
    options = []
    table = option_names(mod_path)
    filled = _filled_options(mod_path) if top_only else ()
    for folder in os.listdir(root):
        base = os.path.join(root, folder)
        if not os.path.isdir(base) or is_extras(folder):
            continue
        if top_only:
            rel = _top_files(base, folder in filled)
        else:
            rel = [os.path.relpath(os.path.join(dp, f), base) for dp, fn in walk_files(base) for f in fn]
        has_info, files, images = split_option_files(rel)
        info = {}
        if has_info:
            try:
                with open(os.path.join(base, "modinfo.ini"), "rb") as f:
                    info = parse_modinfo(f.read())
            except OSError:
                pass
        o = Option(table.get(folder, folder), info, files, images)
        o.dir = folder
        if o.image_name:
            o.image = os.path.join(base, o.image_name)
        o.pak_paths = {p: os.path.join(base, p) for p in o.paks}
        options.append(o)
    sources = option_sources(mod_path)
    key = added_order_key(sources, [(o.folder, o.info) for o in options])
    options.sort(key=lambda o: key(o.folder, o.info))
    for i, o in enumerate(options):
        o.place = i
    saved = saved_order(load_state(mod_path))
    if saved:
        by = dict((o.folder, o) for o in options)
        options = [by[n] for n in merge_order(saved, [o.folder for o in options],
                                              late_options(sources, [(o.folder, o.info) for o in options]))]
    return options


def set_order(mod_path, names):
    """Keep the user's order of the options (names) in the state file; the default order (or no names) is not kept.
    Also used after a mod was installed again, with the saved_order of the version it replaced. The files are put in
    place anew by apply_options."""
    state = load_state(mod_path)
    if not names and ORDER not in state:
        return
    state.pop(ORDER, None)
    options = sorted(scan_installed(mod_path, top_only=True), key=lambda o: o.place)
    default = [o.folder for o in options]
    order = merge_order(names, default, late_options(option_sources(mod_path), [(o.folder, o.info) for o in options]))
    if order != default:
        state[ORDER] = order
    save_state(mod_path, state)


def installed_options(mod_path):
    """Options to compare with an archive when looking for the same mod: those of a managed mod, or one option read
    from the modinfo.ini at the top of the mod folder (a Fluffy layout mod installed by another installer or by MO2
    itself, so an update after switching to Fluffylike still finds it). Empty list if neither."""
    if is_managed(mod_path):
        return scan_installed(mod_path)
    try:
        with open(os.path.join(mod_path, "modinfo.ini"), "rb") as f:
            info = parse_modinfo(f.read())
        names = [n for n in os.listdir(mod_path) if n.lower() != "meta.ini"]
    except OSError:
        return []
    _has, files, images = split_option_files(names)
    o = Option(info.get("name", "").strip() or os.path.basename(mod_path), info, files, images)
    return [o] if o.kind == "option" else []


IDENTITY = "identity"       # in the state file: what installed_identity found, {"bundles": [...], "options": [[...]]}


def _kept_identity(state):
    """The identity kept in the state file, or None when there is none or it is not in shape (edited by hand)."""
    kept = state.get(IDENTITY)
    if not isinstance(kept, dict):
        return None
    bundles, keys = kept.get("bundles"), kept.get("options")
    if not (isinstance(bundles, list) and all(isinstance(b, str) for b in bundles) and isinstance(keys, list)
            and all(isinstance(k, list) and len(k) == 2 and all(isinstance(x, str) for x in k) for k in keys)):
        return None
    return set(bundles), [tuple(k) for k in keys]


def installed_identity(mod_path):
    """option_identity(installed_options(mod_path)), read without walking every file: for each option folder only
    its modinfo.ini and the names at its top (a subfolder counts as content). Finding the same mod at install time
    reads every installed mod, and walking all their files took seconds (5.6 s for 56 mods, 8473 files).
    Options added from other files (option_sources) are left out: with them, that file, or another whose option has
    the same name, was taken for a new version of the mod.
    Kept in the state file (IDENTITY): when Windows has not read the files for a while, reading each modinfo.ini took
    5 to 7 s for 75 mods. add_options and delete_options drop it; a modinfo.ini edited by hand is not noticed."""
    if not is_managed(mod_path):
        return option_identity(installed_options(mod_path))
    kept = _kept_identity(load_state(mod_path))
    if kept is not None:
        return kept
    root = options_root(mod_path)
    table = option_names(mod_path)
    added = option_sources(mod_path)
    options = []
    complete = True         # everything could be read: only then it is kept
    try:
        folders = os.listdir(root)
    except OSError:
        return set(), []
    for folder in folders:
        base = os.path.join(root, folder)
        if is_extras(folder) or table.get(folder, folder) in added or not os.path.isdir(base):
            continue
        try:
            top = os.listdir(base)
        except OSError:
            complete = False
            continue
        has_info, files, images = split_option_files(top)
        info = {}
        if has_info:
            try:
                with open(os.path.join(base, "modinfo.ini"), "rb") as f:
                    info = parse_modinfo(f.read())
            except OSError:
                complete = False
        options.append(Option(table.get(folder, folder), info, files, images))
    bundles, keys = option_identity(options)
    if complete:
        try:
            state = load_state(mod_path)
            if state["enabled"] or state.get("dirs"):       # neither: it could not be read, and is not written over
                state[IDENTITY] = {"bundles": sorted(bundles), "options": [list(k) for k in keys]}
                _write_state(mod_path, state)
        except OSError:             # cannot be written: read again next time
            pass
    return bundles, keys


def state_path(mod_path, create=False, tag=None):
    """Path of this mod's state file. None if there is none (with create, a new name is made).

    Each mod gets its own name, `_state_<random>.json`. If every mod used the same `_state.json`,
    MO2 would see files with the same path and mark the mods as conflicting.
    """
    root = options_root(mod_path)
    try:
        names = [n for n in os.listdir(root)
                 if n.lower().startswith("_state") and n.lower().endswith(".json")
                 and os.path.isfile(os.path.join(root, n))]
    except OSError:
        return None
    if names:
        return os.path.join(root, sorted(names)[0])
    if not create:
        return None
    # 0.3.0: named after the mod's tag folder; elsewhere after the tag given (its first 6 characters)
    tag = os.path.basename(root).lower() if is_nested(root) else (tag or new_state_tag())[:6]
    return os.path.join(root, "_state_%s.json" % tag)


def new_state_tag(taken=()):
    """Random tag of a mod, 6 characters: its storage folder fo.mohidden/<tag> and state file _state_<tag>.json
    (0.2.0 made 12, of which the folders used the first 6). taken: the tags other mods use (used_tags), never given
    again."""
    while True:
        tag = uuid.uuid4().hex[:6]
        if tag not in taken:
            return tag


def used_tags(mods_dir):
    """First 6 characters of the tags of the mods in the mods folder (from their state file names)."""
    out = set()
    try:
        mods = os.listdir(mods_dir)
    except OSError:
        return out
    for m in mods:
        names = []
        for d in OPTIONS_DIRS:
            try:
                here = os.listdir(os.path.join(mods_dir, m, d))
            except OSError:
                continue
            names += here
            out.update(n.lower() for n in here if _is_tag(n))        # 0.3.0: the tag folders
        for n in names:
            low = n.lower()
            if low.startswith("_state_") and low.endswith(".json") and len(low) >= len("_state_") + 6 + 5:
                out.add(low[len("_state_"):len("_state_") + 6])
    return out


def storage_names(folders, tag):
    """{option folder name: short folder name inside fo.mohidden/<tag[:6]>}: 001, 002, ... in option order.

    The option folder names of the archive, with the storage folder and the game path after them, often make paths
    longer than Windows handles. The tag folder above keeps two mods from having the same storage path (MO2 marks
    those as conflicts). The option names are kept in the state file ("dirs") and used everywhere else.
    """
    ordered = sorted(folders, key=natural_key)
    width = max(3, len(str(len(ordered))))
    return {f: "%0*d" % (width, i + 1) for i, f in enumerate(ordered)}


def option_names(mod_path):
    """{folder inside mo2_options: option name} from the state file. Empty for the old layout (the folders are the
    option names) and for a broken table: only plain folder names that are not the extras folder are used."""
    table = load_state(mod_path).get("dirs")
    if not isinstance(table, dict):
        return {}
    out = {}
    for k, v in table.items():
        if isinstance(k, str) and isinstance(v, str) and v and k and not is_extras(k) \
                and k == os.path.basename(k) and k not in (".", ".."):
            out[k] = v
    return out


def load_state(mod_path):
    st = None
    path = state_path(mod_path)
    if path is not None:
        try:
            with open(path, encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = None
    if not isinstance(st, dict):
        st = {}
    for k in ("enabled", "applied"):         # a hand-edited file may hold anything: only lists of names are used
        v = st.get(k)
        st[k] = [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
    return st


def broken_state(mod_path):
    """(path, reason) when the mod has a state file that cannot be read (edited by hand, damaged), else None; also
    None for a mod without one. Nothing may be changed in such a mod: which files were deployed is not known, so they
    would stay in the game next to the new ones, and what could be repaired by hand would be written over."""
    path = state_path(mod_path)
    if path is None:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return None if isinstance(json.load(f), dict) else (path, "not a table")
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        return path, str(e)


def save_state(mod_path, state, tag=None):
    """Write the state file. tag names a new one (_state_<tag>.json); an existing one keeps its name.
    What was remembered of the mod's files (remembered) is left out: every change the plugin makes to them ends
    here, so they are looked at again."""
    _write_state(mod_path, {k: v for k, v in state.items() if k != LOOKED}, tag)


LOOKED = "looked"       # in the state file: what remembered() keeps
LOOK_RULES = 3          # one more each time the same files are to give another answer (armor_move.spots_of and the like)


_tables_stamp = []


def _tables():
    """A number for the plugin's tables (armor_refs.json and the like): they can be updated without a new version.
    Read once, as the tables are."""
    if not _tables_stamp:
        with os.scandir(table_folder()) as entries:
            found = sorted((e.name, e.stat().st_size, e.stat().st_mtime_ns) for e in entries
                           if e.name.lower().endswith(".json"))
        _tables_stamp.append(zlib.crc32(repr(found).encode("utf-8")))
    return _tables_stamp[0]


def _look_stamp(mod_path, state):
    """What the remembered answers hang on besides the files: the plugin's version, rules and tables, the option folders,
    the enabled options and the paks put at the top of the mod by hand."""
    from .common import VERSION
    folders = sorted(n for n in os.listdir(options_root(mod_path)) if not n.lower().startswith(("_state", PREVIEW_PREFIX)))
    return [".".join(map(str, VERSION)), LOOK_RULES, _tables(), zlib.crc32("|".join(folders).encode("utf-8", "replace")),
            zlib.crc32("|".join(state["enabled"]).encode("utf-8", "replace")),
            [[n, os.path.getmtime(os.path.join(mod_path, n))] for n in top_paks(mod_path)]]


def _look_ok(value):
    return isinstance(value, bool) or (isinstance(value, list) and all(
        isinstance(s, list) and len(s) == 2 and all(isinstance(x, str) for x in s) for s in value))


def remembered(mod_path, key, look):
    """look(), kept in the state file of an option mod so that its folders are not gone through each time (a bool, or
    a list of pairs of names). Files the user hides, deletes or adds by hand are not noticed until the options are
    applied again. Other mods have no state file and are looked at each time."""
    def usable(state):
        # neither: the state file could not be read. It must not be written over
        return bool(state["enabled"] or state.get("dirs"))
    try:
        state = load_state(mod_path) if is_managed(mod_path) else None
        if state is None or not usable(state):
            return look()
        kept = state.get(LOOKED)
        if isinstance(kept, dict) and _look_ok(kept.get(key)) and kept.get("stamp") == _look_stamp(mod_path, state):
            return kept[key]
    except OSError:
        return look()
    value = look()
    try:
        state = load_state(mod_path)
        if usable(state):
            stamp, kept = _look_stamp(mod_path, state), state.get(LOOKED)
            if not isinstance(kept, dict) or kept.get("stamp") != stamp:
                kept = {"stamp": stamp}
            kept[key] = value
            state[LOOKED] = kept
            _write_state(mod_path, state)
    except OSError:             # cannot be written: looked at again next time
        pass
    return value


def _write_state(mod_path, state, tag=None):
    path = state_path(mod_path, create=True, tag=tag)
    if path is None:
        raise OSError("options folder missing: %s" % options_root(mod_path))
    broken = broken_state(mod_path)
    if broken:
        raise OSError("not written over, it cannot be read: %s (%s)" % broken)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def enabled_options(mod_path, options):
    """Of options (scan_installed of the mod), those that are enabled, sorted by name."""
    on = set(load_state(mod_path)["enabled"])
    return [o for o in options if o.kind == "option" and o.folder in on]


def _prune_empty_dirs(mod_path, rel_dirs):
    protect = os.path.normcase(options_root(mod_path))
    for d in sorted(rel_dirs, key=lambda x: -x.count("/")):
        while d:
            full = os.path.join(mod_path, d)
            if os.path.normcase(full).startswith(protect):
                break
            try:
                os.rmdir(full)
            except OSError:
                break
            d = d.rpartition("/")[0]


def remove_empty_tree(path):
    """Remove a folder that holds nothing but empty folders. Returns whether it was removed. A folder with any file, or
    a link to another place (at the top or inside), is left as it is. Only os.rmdir is used, so no file can be lost."""
    def is_link(p):
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)

    if not os.path.isdir(path) or is_link(path):
        return False
    found = [path]
    for d in found:                     # grows while it is read: parents before what is in them
        for e in os.scandir(d):
            if is_link(e.path) or not e.is_dir():
                return False
            found.append(e.path)
    for d in reversed(found):
        os.rmdir(d)
    return True


def inside_mod(mod_path, rel):
    """Full path of a state-file entry, or None when it points outside the mod folder or into mo2_options
    (a broken or foreign state file must never make us remove other files)."""
    rel = str(rel).replace("\\", "/")
    if not rel or rel.split("/")[0].lower() in OPTIONS_DIRS:
        return None
    base = os.path.abspath(mod_path)
    full = os.path.abspath(os.path.join(base, rel))
    try:
        if os.path.normcase(os.path.commonpath([base, full])) != os.path.normcase(base) or full == base:
            return None
    except ValueError:              # another drive
        return None
    return full


def locked_files(mod_path):
    """Deployed option files that something (the running game) holds open, so they could not be removed."""
    out = []
    for rel in load_state(mod_path)["applied"]:
        full = inside_mod(mod_path, rel)
        if full is None or not os.path.isfile(full):
            continue
        try:
            with open(full, "r+b"):
                pass
        except PermissionError:
            out.append(rel)
        except OSError:
            pass
    return out


def apply_options(mod_path, enabled):
    """Merge the loose files of the enabled options, in list order (sort_options), into the top of the mod folder.

    Files deployed earlier are removed first. Files are created as hard links so no extra space is used,
    with copying as the fallback. Paks are left alone (they are mapped into pak_mods when the game starts).
    Returns {'files': deployed count, 'overridden': count hidden by a later option, 'copied': copied count,
             'skipped': files left alone because they were already there}

    A file already in the mod folder that this plugin did not deploy (the user's own file, or the meta.ini MO2
    keeps at the top) is never overwritten: removing the option later would delete it for good. The meta.ini at
    the top of an option is never deployed at all.

    The state always lists every file that is really there: an old file that could not be removed stays in it, and
    if deploying stops on an error, the files deployed so far are saved before the error goes on (otherwise they
    would stay in the game for good, since only listed files are ever removed).
    """
    options = scan_installed(mod_path)
    known = set(o.folder for o in options if o.kind == "option")
    enabled = [f for f in enabled if f in known]
    state = load_state(mod_path)
    ours = set(r.lower() for r in state["applied"])

    old_dirs = set()
    kept = []             # old files that could not be removed
    for rel in state["applied"]:
        full = inside_mod(mod_path, rel)
        if full is None:            # outside the mod folder: never removed, and dropped from the state
            continue
        try:
            os.remove(full)
        except FileNotFoundError:
            pass
        except OSError:
            kept.append(rel)
            continue
        old_dirs.add(rel.rpartition("/")[0])
    _prune_empty_dirs(mod_path, old_dirs)

    winners = {}          # lowercase relative path -> (relative path, real source path)
    overridden = 0
    on = set(enabled)
    for o in options:
        if o.kind != "option" or o.folder not in on:
            continue
        base = os.path.join(options_root(mod_path), o.dir)
        for rel in o.loose:
            if rel.split("/")[0].lower() in OPTIONS_DIRS or rel.lower() == "meta.ini":
                continue
            if rel.lower() in winners:
                overridden += 1
            winners[rel.lower()] = (rel, os.path.join(base, rel))

    copied = 0
    applied = []
    skipped = []
    plan = []
    for low, (rel, src) in sorted(winners.items()):
        if os.path.lexists(os.path.join(mod_path, rel)) and low not in ours:
            skipped.append(rel)
        else:
            plan.append((rel, src))

    def keep_listed(deployed):
        state["enabled"] = [o.folder for o in options if o.folder in on]
        done = set(r.lower() for r in deployed)
        state["applied"] = deployed + [r for r in kept if r.lower() not in done]
        save_state(mod_path, state)

    # List every file about to be deployed before deploying, so that being killed midway leaves no unlisted file
    # (a listed file that never got deployed does no harm: removing it later finds nothing)
    keep_listed([rel for rel, _src in plan])
    try:
        for rel, src in plan:
            dst = os.path.join(mod_path, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.lexists(dst):
                os.remove(dst)
            try:
                os.link(src, dst)
            except OSError:
                try:
                    shutil.copy2(src, dst)
                except BaseException:
                    # a copy cut short leaves half a file: remove it, or keep it listed if it cannot be removed
                    try:
                        os.remove(dst)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        applied.append(rel)
                    raise
                copied += 1
            applied.append(rel)
    finally:
        keep_listed(applied)
    return {"files": len(applied), "overridden": overridden, "copied": copied, "skipped": skipped}


# ---------------------------------------------------------------- gathering REFramework data

RE_DATA_REL = os.path.join("reframework", "data")


def _sig(path):
    st = os.stat(path)
    return [st.st_size, st.st_mtime_ns]


RE_DATA_LINK_EXTS = (".otf", ".ttf", ".ttc")   # fonts: big and never written by the game, so hard-linked, not copied


def sync_re_data(mod_paths, merged):
    """Gather the reframework\\data files of the active mods into one merged folder (by copying; fonts by hard link,
    see RE_DATA_LINK_EXTS, or by copying where a link cannot be made, as across drives).

    - If several mods have the same path, the later (higher priority) mod wins.
    - A file in merged that the game changed is left alone. Only unchanged files are refreshed when the mod's
      copy changes, and removed when the mod is turned off. Files the game created are never touched.
    - What was put there is written to '<merged>.json' next to merged (inside the data folder the game would see it).
    Returns {'files', 'copied', 'updated', 'removed', 'kept_changed'}
    """
    wanted = {}
    for mod in mod_paths:
        base = os.path.join(mod, RE_DATA_REL)
        if not os.path.isdir(base):
            continue
        for root, _dirs, files in os.walk(base):
            for name in files:
                full = os.path.join(root, name)
                rel = os.path.relpath(full, base)
                wanted[rel.lower()] = (rel, full)

    manifest_path = merged + ".json"
    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        if not isinstance(manifest, dict):
            manifest = {}
    except (OSError, ValueError):
        manifest = {}
    manifest = {k: v for k, v in manifest.items() if isinstance(v, dict)}   # an entry broken by hand is skipped

    os.makedirs(merged, exist_ok=True)
    rep = {"files": len(wanted), "copied": 0, "updated": 0, "removed": 0, "kept_changed": 0}

    def untouched(dst, entry):
        try:
            return _sig(dst) == entry.get("copy")
        except OSError:
            return False

    # files of mods that were turned off: removed unless the game changed them
    dirs = set()
    for low in [k for k in manifest if k not in wanted]:
        entry = manifest.pop(low)
        dst = os.path.join(merged, entry.get("rel", low))
        if untouched(dst, entry):
            try:
                os.remove(dst)
                rep["removed"] += 1
                dirs.add(os.path.dirname(entry.get("rel", low)).replace("\\", "/"))
            except OSError:
                pass
    _prune_empty_dirs(merged, dirs)

    for low, (rel, src) in sorted(wanted.items()):
        dst = os.path.join(merged, rel)
        entry = manifest.get(low)
        linkable = os.path.splitext(rel)[1].lower() in RE_DATA_LINK_EXTS
        try:
            src_sig = _sig(src)
            if os.path.lexists(dst):
                if entry is None:
                    # not in the list. A copy is made with the mod file's time, so a file the same as the mod's in
                    # size and time is one put here earlier whose list was lost: take it back on the list
                    if _sig(dst) == src_sig:
                        manifest[low] = {"rel": rel, "src": src_sig, "copy": src_sig}
                    continue                         # otherwise made by the game or the user: leave it
                if not untouched(dst, entry):
                    rep["kept_changed"] += 1         # changed by the game: leave it
                    continue
                if entry.get("src") == src_sig:
                    relink = linkable and entry.get("link") and not os.path.samefile(src, dst)
                    if not (linkable and "link" not in entry) and not relink:
                        continue                     # nothing changed
                    # a font copied before fonts were linked: link it once (the mark says it was tried); or a
                    # linked font whose mod file is a new one of the same size and time (the mod installed again)
                else:
                    rep["updated"] += 1
            else:
                rep["copied"] += 1
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            # through a temporary name: a copy cut halfway would stay under the real name, taken for a file the
            # game made, and never be copied again
            part = dst + ".fluffylike_tmp"
            linked = False
            try:
                if os.path.lexists(part):
                    os.remove(part)                  # left by a run cut short: in the way of the link
                if linkable:
                    try:
                        os.link(src, part)
                        linked = True
                    except OSError:
                        pass
                if not linked:
                    shutil.copy2(src, part)
                os.replace(part, dst)
            except OSError:
                try:
                    os.remove(part)
                except OSError:
                    pass
                raise
            manifest[low] = {"rel": rel, "src": src_sig, "copy": _sig(dst)}
            if linkable:
                manifest[low]["link"] = linked       # False: a copy, the link is not tried again
        except OSError:
            continue

    tmp = manifest_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    os.replace(tmp, manifest_path)
    return rep


def _move_whole(full, target):
    """Move one file so that target is either absent or complete."""
    try:
        os.rename(full, target)                     # same drive: one step
        return
    except OSError as e:
        if getattr(e, "winerror", None) != 17 and e.errno != errno.EXDEV:     # 17: not the same device
            raise
    tmp = target + ".fluffylike_tmp"
    try:
        shutil.copy2(full, tmp)
        os.replace(tmp, target)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    os.remove(full)


def move_tree_no_overwrite(src, dst):
    """Move the files of the src folder into dst. A file whose name already exists in dst stays where it is.
    Folders that become empty are removed.

    A file that cannot be moved (held by the game) is counted in 'failed' and the rest go on. Being killed midway
    never leaves a cut-short file in dst: across drives a file is copied under a temporary name and renamed when
    complete, and the source is removed last. A source left next to an identical copy (killed after the rename)
    is removed on the next run.

    Returns {'moved', 'left', 'failed'}
    """
    rep = {"moved": 0, "left": 0, "failed": 0}
    for root, _dirs, files in os.walk(src, topdown=False):
        for name in files:
            full = os.path.join(root, name)
            target = os.path.join(dst, os.path.relpath(full, src))
            try:
                if os.path.lexists(target):
                    if os.path.isfile(target) and filecmp.cmp(full, target, shallow=False):
                        os.remove(full)         # finished copy of an interrupted move
                        rep["moved"] += 1
                    else:
                        rep["left"] += 1
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                _move_whole(full, target)
                rep["moved"] += 1
            except OSError:
                rep["failed"] += 1
        try:
            os.rmdir(root)                # only removed when empty
        except OSError:
            pass
    return rep


# ---------------------------------------------------------------- preview

def _first_image(folder):
    try:
        names = sorted(os.listdir(folder), key=natural_key)
    except OSError:
        return None
    for n in names:
        if n.lower().endswith(IMAGE_EXTS) and os.path.isfile(os.path.join(folder, n)):
            return os.path.join(folder, n)
    return None


def _hidden_preview(folder):
    """An image named preview that MO2 hides (preview.webp.mohidden): put there for the preview tab only. Other hidden
    images are left alone, they may be hidden not to be seen."""
    wanted = tuple("preview" + ext + ".mohidden" for ext in IMAGE_EXTS)
    try:
        names = sorted(os.listdir(folder), key=natural_key)
    except OSError:
        return None
    return next((os.path.join(folder, n) for n in names
                 if n.lower() in wanted and os.path.isfile(os.path.join(folder, n))), None)


PREVIEW = "preview"             # in the state file: the name of the image the user chose for the preview tab
NO_PREVIEW = "none"             # that entry when the user chose to show no image
PREVIEW_PREFIX = "_preview_"    # that image, next to the state file: _preview_<tag>.<ext>
OLD_PREVIEW_DIR = "old_preview.mohidden"    # in a mod Fluffylike did not install: the folder of that image, _preview_<random>.<ext>
HIDDEN = ".mohidden"


def preview_image(mod_path):
    """The image the user chose for the preview tab (set_preview), or None."""
    if not is_managed(mod_path):
        folder = os.path.join(mod_path, OLD_PREVIEW_DIR)
        try:
            names = sorted(os.listdir(folder), key=natural_key)
        except OSError:
            return None
        return next((os.path.join(folder, n) for n in names if n.lower().startswith(PREVIEW_PREFIX)
                     and n.lower().endswith(IMAGE_EXTS) and os.path.isfile(os.path.join(folder, n))), None)
    name = load_state(mod_path).get(PREVIEW)
    if not isinstance(name, str) or name != os.path.basename(name) or not name.lower().startswith(PREVIEW_PREFIX):
        return None
    path = os.path.join(options_root(mod_path), name)
    return path if os.path.isfile(path) else None


def preview_hidden(mod_path):
    """Whether the user chose to show no image for this mod (set_preview with NO_PREVIEW)."""
    return load_state(mod_path).get(PREVIEW) == NO_PREVIEW


def can_set_preview(mod_path):
    """Whether the preview image can be changed: a mod with a state file that can be read, or one Fluffylike did not
    install (the image goes into a hidden folder of its own)."""
    if not is_managed(mod_path):
        return os.path.isdir(mod_path)
    if state_path(mod_path) is None:
        return False
    state = load_state(mod_path)
    return bool(state["enabled"] or state.get("dirs"))


def _remove_preview(root):
    """Remove the chosen image from the folder it is in."""
    for n in os.listdir(root):
        if n.lower().startswith(PREVIEW_PREFIX) and os.path.isfile(os.path.join(root, n)):
            full = os.path.join(root, n)
            try:
                os.remove(full)
            except PermissionError:         # read-only
                os.chmod(full, stat.S_IWRITE)
                os.remove(full)


def _drop_empty(folder):
    try:
        os.rmdir(folder)            # only removed when empty
    except OSError:
        pass


def set_preview(mod_path, src):
    """Use the image src in the preview tab: put next to the state file and listed there. An image of the mod itself
    is a hard link (no space; it stays when its option is deleted), any other a copy (it may be on another drive, and
    editing the original must not change it). src None: back to the mod's own image; NO_PREVIEW: no image, only noted
    in the state file. A mod Fluffylike did not install has no state file: its image goes into OLD_PREVIEW_DIR, not
    into fo.mohidden (is_managed), under a name no other mod has (MO2 shows the files of all mods together); NO_PREVIEW
    is not for it."""
    managed = is_managed(mod_path)
    if not can_set_preview(mod_path) or (src == NO_PREVIEW and not managed):
        raise ValueError("no state file: %s" % mod_path)
    root = options_root(mod_path) if managed else os.path.join(mod_path, OLD_PREVIEW_DIR)
    state = load_state(mod_path) if managed else None
    if src is None or src == NO_PREVIEW:
        if not managed:
            if os.path.isdir(root):
                _remove_preview(root)
                _drop_empty(root)
            return
        _remove_preview(root)
        state.pop(PREVIEW, None)
        if src:
            state[PREVIEW] = NO_PREVIEW
        _write_state(mod_path, state)
        return
    if managed:
        name = PREVIEW_PREFIX + _state_tag(mod_path)[:6] + os.path.splitext(src)[1].lower()
    else:
        shown = src[:-len(HIDDEN)] if src.lower().endswith(HIDDEN) else src     # an image of the mod that MO2 hides
        name = PREVIEW_PREFIX + new_state_tag() + os.path.splitext(shown)[1].lower()
        os.makedirs(root, exist_ok=True)
    part = os.path.join(root, "flk_new_preview.tmp")        # the old image goes only once the new one is there
    if os.path.exists(part):
        os.remove(part)
    own = os.path.normcase(os.path.abspath(src)).startswith(os.path.normcase(os.path.abspath(mod_path)) + os.sep)
    try:
        if own:
            _link(src, part)
        else:
            shutil.copyfile(src, part)
        _remove_preview(root)
        os.replace(part, os.path.join(root, name))
    except OSError:
        if os.path.exists(part):
            os.remove(part)
        if not managed:
            _drop_empty(root)
        raise
    if managed:
        state[PREVIEW] = name
        _write_state(mod_path, state)


def read_preview(mod_path):
    """(extension, content) of the chosen preview image, to put into the mod that replaces this one, NO_PREVIEW,
    or None."""
    if preview_hidden(mod_path):
        return NO_PREVIEW
    path = preview_image(mod_path)
    if path is None:
        return None
    with open(path, "rb") as f:
        return os.path.splitext(path)[1], f.read()


def restore_preview(mod_path, kept):
    """Put the image from read_preview into the (newly installed) mod."""
    if kept == NO_PREVIEW:
        set_preview(mod_path, NO_PREVIEW)
        return
    ext, data = kept
    tmp = os.path.join(options_root(mod_path), "flk_kept_preview" + ext)
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        set_preview(mod_path, tmp)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def same_content(a, b):
    """Whether two files hold the same."""
    try:
        return os.path.getsize(a) == os.path.getsize(b) and filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def _plain_images(mod_path):
    """[(path, hover text)] of the images in a mod Fluffylike did not install: those at its top, a hidden preview
    (_hidden_preview), then those in its folders. Not in natives and reframework: files of the game and of scripts."""
    top, below = [], []
    for n in sorted(_own_top(mod_path), key=natural_key):
        full = os.path.join(mod_path, n)
        if not os.path.isdir(full):
            if n.lower().endswith(IMAGE_EXTS):
                top.append(full)
        elif n.lower() not in ("natives", "reframework"):
            below += sorted((os.path.join(dp, f) for dp, fn in walk_files(full) for f in fn
                             if f.lower().endswith(IMAGE_EXTS)), key=natural_key)
    hidden = _hidden_preview(mod_path)
    return [(p, os.path.relpath(p, mod_path)) for p in top + ([hidden] if hidden else []) + below]


def mod_images(mod_path):
    """[(path, hover text)] of every image in the mod's storage folder, in option order, the images outside the
    options last. The same picture is listed once. The chosen image comes first if the mod has no other copy of it.
    A mod Fluffylike did not install: _plain_images."""
    if not is_managed(mod_path):
        return _one_each(_plain_images(mod_path), preview_image(mod_path))
    root = options_root(mod_path)
    found = []
    tops = [(o.dir, o.name, o.image) for o in scan_installed(mod_path, top_only=True)]
    seen = set(d for d, _n, _i in tops)
    tops += [(d, "", None) for d in sorted(os.listdir(root), key=natural_key)
             if d not in seen and os.path.isdir(os.path.join(root, d))]
    for d, name, shown in tops:
        base = os.path.join(root, d)
        images = [os.path.join(dp, f) for dp, fn in walk_files(base) for f in fn if f.lower().endswith(IMAGE_EXTS)]
        for p in sorted(images, key=lambda p: (p != shown, natural_key(os.path.relpath(p, base)))):
            rel = os.path.relpath(p, base)
            found.append((p, name if p == shown else "\n".join(x for x in (name, rel) if x)))
    return _one_each(found, preview_image(mod_path))


def _one_each(found, now):
    """The images of mod_images with each picture once; now, the chosen one, first if it is not among them."""
    out, sizes = [], {}
    for p, text in found:
        try:
            size = os.path.getsize(p)
        except OSError:
            continue
        if any(same_content(p, q) for q in sizes.get(size, ())):
            continue
        sizes.setdefault(size, []).append(p)
        out.append((p, text))
    if now and not any(same_content(now, p) for p, _t in out):
        out.insert(0, (now, ""))
    return out


def _image_below(mod_path):
    """The first image in a folder one level down in the mod."""
    try:
        subs = sorted(os.listdir(mod_path), key=natural_key)
    except OSError:
        subs = []
    for n in subs:
        if n.lower() in ("natives", "reframework", OLD_PREVIEW_DIR) + OPTIONS_DIRS:
            continue
        sub = os.path.join(mod_path, n)
        if os.path.isdir(sub):
            image = _first_image(sub)
            if image:
                return image
    return None


def mod_preview(mod_path):
    """Information for the preview pane next to the mod list.

    {'image': image path or None, 'own_image': the same without the user's choice (set_preview),
     'title', 'description', 'version', 'author', 'managed',
     'options': option count, 'enabled': enabled names}
    """
    out = {"image": None, "own_image": None, "title": "", "description": "", "version": "", "author": "",
           "managed": False, "options": 0, "enabled": []}
    if is_managed(mod_path):
        options = scan_installed(mod_path, top_only=True)
        real = [o for o in options if o.kind == "option"]
        on = enabled_options(mod_path, options)
        out["managed"] = True
        out["options"] = len(real)
        out["enabled"] = [o.name for o in on]
        cover = pick_cover(options)
        src = cover
        if cover is None or not cover.is_cover:
            # without a dedicated cover option, prefer the image of an enabled option
            src = next((o for o in sorted(on, key=lambda o: o.place) if o.image), cover)
        if src is None and len(real) == 1:
            src = real[0]
        if src is not None:
            out["image"] = src.image
            out["title"] = src.name
            out["description"] = src.description
            out["version"] = src.info.get("version", "").strip()
            out["author"] = src.info.get("author", "").strip()
        if out["image"] is None and len(real) == 1:      # a mod installed without options (first_option), as below
            out["image"] = _image_below(mod_path)
        out["own_image"] = out["image"]
        out["image"] = None if preview_hidden(mod_path) else preview_image(mod_path) or out["image"]
        return out
    # plain mod: look for a top-level modinfo.ini and image (else in a folder one level down)
    info = {}
    try:
        with open(os.path.join(mod_path, "modinfo.ini"), "rb") as f:
            info = parse_modinfo(f.read())
    except OSError:
        pass
    shot = info.get("screenshot", "").strip()
    if shot and os.path.isfile(os.path.join(mod_path, shot)):
        out["image"] = os.path.join(mod_path, shot)
    else:
        out["image"] = _first_image(mod_path) or _hidden_preview(mod_path)
        if out["image"] is None:
            out["image"] = _image_below(mod_path)
    out["title"] = info.get("name", "").strip()
    out["description"] = info.get("description", "").replace("\\n", "\n").strip()
    out["version"] = info.get("version", "").strip()
    out["author"] = info.get("author", "").strip()
    out["own_image"] = out["image"]
    out["image"] = preview_image(mod_path) or out["image"]
    return out


# ---------------------------------------------------------------- same mod lookup

def option_identity(options):
    """Clues for telling whether two option lists belong to the same mod:
    (bundle names, [(folder name, display name) per option]). All lowercase."""
    bundles = set()
    keys = []
    for o in options:
        b = (o.info.get("nameasbundle") or "").strip().lower()
        if b:
            bundles.add(b)
        if o.kind == "option":
            keys.append((o.folder.strip().lower(), (o.name or "").strip().lower()))
    return bundles, keys


def match_installed(new_names, new_bundles, new_keys, installed, new_nexus=0):
    """Pick the installed mod to treat as the same mod as the archive being installed. None if there is none.

    new_names: guessed mod names. new_nexus: Nexus id (0 if none).
    installed: [(mod name, bundle names, option clues, Nexus id)] (bundle names and option clues as option_identity gives).
    Name, Nexus id, bundle name and overlapping option names are weighed together. To be a candidate, the name must
    be the same, or more than half of the options must overlap, or the Nexus id must be the same with at least
    some (1/4) of the options overlapping. A matching bundle name or Nexus id alone is not enough, since it may be
    another mod by the same author or on the same page. When both sides have bundle names and none of them match,
    only the same name counts: one author's mods often share option names (e.g. '-2- Body-01').
    The highest score wins; with a tie for first, nothing is picked rather than the wrong one.
    """
    names = set(n.strip().lower() for n in new_names if n and n.strip())
    scored = []
    for mod_name, bundles, keys, nexus in installed:
        same_name = mod_name.strip().lower() in names
        same_bundle = bool(new_bundles & bundles)
        same_nexus = bool(new_nexus and new_nexus > 0 and nexus == new_nexus)
        if new_bundles and bundles and not same_bundle and not same_name:
            continue
        old = set()
        for folder, disp in keys:
            old.add(folder)
            if disp:
                old.add(disp)
        hit = sum(1 for folder, disp in new_keys if folder in old or (disp and disp in old))
        small = min(len(new_keys), len(keys))
        ratio = float(hit) / small if small else 0.0
        if not (same_name or ratio >= 0.5 or (same_nexus and ratio >= 0.25)):
            continue
        scored.append((3 * same_name + 3 * same_nexus + 2 * same_bundle + 4 * ratio, mod_name))
    if not scored:
        return None
    scored.sort(key=lambda t: -t[0])
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        return None
    return scored[0][1]


def match_enabled(previous, options):
    """Folder names of options that were enabled before. previous holds old folder names and/or display names.
    The folder name decides; the display name only finds an option whose folder was renamed in a new version, and
    only when no other option shows that name (two options named alike would both be turned on)."""
    keep = set(previous or [])
    real = [o for o in options if o.kind == "option"]
    count = {}
    for o in real:
        count[o.name] = count.get(o.name, 0) + 1
    return [o.folder for o in real if o.folder in keep or (o.name in keep and count[o.name] == 1)]


_ARCHIVE_EXT = re.compile(r"\.(zip|7z|rar)$", re.I)


def nexus_file_name(archive_file, nexus_id):
    """The Nexus file name at the front of a Nexus download's file name, '' if it does not look like one.

    MO2 saves Nexus downloads as '<file name> <Nexus id> <version> <date>T<time>Z <random>.<ext>' (the version may
    be missing), e.g. 'Ver.R Basic Textures (must install) 105 1.15 2026-08-04T11-01Z xYHmifPsk.zip'. The last
    '<Nexus id>' followed by the date is taken, so a number inside the file name does not cut it short.
    A file saved under the name Nexus itself gives, '<file name>-<Nexus id>-<version parts>-<unix time>'
    (e.g. 'End slowmo-864-1-4-1773561036.zip'), is read too.
    """
    try:
        nexus_id = int(nexus_id)
    except (TypeError, ValueError):
        return ""
    if not archive_file or nexus_id <= 0:
        return ""
    stem = _ARCHIVE_EXT.sub("", archive_file.strip())
    m = re.match(r"^(.*\S)\s+%d(?:\s+\S+)?\s+\d{4}-\d\d-\d\dT\d\d-\d\dZ(?:\s+\S+)?$" % nexus_id, stem) \
        or re.match(r"^(.*\S)-%d(?:-[^-\s]+)*-\d{9,11}$" % nexus_id, stem)
    return m.group(1).strip() if m else ""


# ---------------------------------------------------------------- adding an archive's options to an installed mod

_TRAIL_VERSION = re.compile(r"[\s_\-]*(?:\(\s*v?\d+(?:[._\-]\d+)*\s*\)|v?\d+(?:[._\-]\d+)*)$", re.I)


def archive_source(nexus_name, archive_file):
    """Name of the file options are added from: the Nexus file name, else the archive file name without its
    extension and the versions and dates at its end. It stays the same across versions (compared lowercase)."""
    if nexus_name and nexus_name.strip():
        return nexus_name.strip()
    stem = _ARCHIVE_EXT.sub("", os.path.basename(archive_file or "").strip()).strip()
    out = stem
    while True:
        cut = _TRAIL_VERSION.sub("", out).strip()
        if cut == out or not cut:
            break
        out = cut
    return out or stem


def mod_sources(mod_path):
    """Lowercase names of the files whose options were added to this mod."""
    table = load_state(mod_path).get("sources")
    if not isinstance(table, dict):
        return set()
    return set(v.strip().lower() for v in table.values() if isinstance(v, str) and v.strip())


def option_sources(mod_path):
    """{option name: name of the file it was added from} for the options added from another archive."""
    table = load_state(mod_path).get("sources")
    if not isinstance(table, dict):
        return {}
    return dict((k, v.strip()) for k, v in table.items()
                if isinstance(k, str) and k and isinstance(v, str) and v.strip())


def added_sources(mod_path):
    """[(file name, number of options added from it)], most options first, then by name."""
    counts = {}
    for v in option_sources(mod_path).values():
        counts[v] = counts.get(v, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))


def added_names(mod_path):
    """[(file name, [names of the options added from it])], files as added_sources orders them, names in natural
    order."""
    by = {}
    for name, src in option_sources(mod_path).items():
        by.setdefault(src, []).append(name)
    return [(src, sorted(by[src], key=natural_key)) for src, _n in added_sources(mod_path)]


def mod_bundles(mod_path):
    """Lowercase bundle names (nameasbundle) in the modinfo.ini of a managed mod's options. Reads only those files,
    and of a mod whose names are kept in the state file (IDENTITY) only those of the options added from other files,
    which are not kept: reading them all took 7 s for 80 mods (1970 files) after some days without an installation."""
    out = set()
    root = options_root(mod_path)
    try:
        names = os.listdir(root)
    except OSError:
        return out
    kept = _kept_identity(load_state(mod_path))
    if kept is not None:
        out |= kept[0]
        table = option_names(mod_path)
        added = option_sources(mod_path)
        names = [n for n in names if table.get(n, n) in added]
    for n in names:
        try:
            with open(os.path.join(root, n, "modinfo.ini"), "rb") as f:
                b = parse_modinfo(f.read()).get("nameasbundle", "").strip().lower()
        except OSError:
            continue
        if b:
            out.add(b)
    return out


def add_target(new_bundles, source, installed):
    """The installed mod to suggest adding this archive's options to (the check box starts on): the only mod the
    same file was added to before. None if there is none.

    installed: [(mod name, bundle names, source names)] of the managed mods (lowercase sets).
    The same bundle name alone does not turn the box on (add_same_bundle): authors give separate mods one bundle
    name, their own (Just Cleavage's hair and suit), also on one Nexus page (DOTEI's Ocean Maid and Ocean String)."""
    key = (source or "").strip().lower()
    hits = [m for m, _b, srcs in installed if key and key in srcs]
    return hits[0] if len(hits) == 1 else None


def add_same_bundle(new_bundles, installed):
    """The only installed mod with a bundle name of this archive (the add-on file of a Nexus page usually carries
    the main mod's), to show first when the check box is ticked by hand. Two such mods, or none: None."""
    hits = [m for m, bundles, _s in installed if new_bundles & bundles]
    return hits[0] if len(hits) == 1 else None


def add_guess(archive_name, mod_names):
    """The installed mod to show first when adding to an installed mod was not suggested: the one whose name is in
    the archive's name as whole words (add-on files usually start with the main mod's name). The longest such name;
    None if there is none or two of the same length."""
    text = (archive_name or "").lower()
    hits = []
    for name in mod_names:
        key = name.strip().lower()
        if key and re.search(r"(?<![0-9a-z])" + re.escape(key) + r"(?![0-9a-z])", text):
            hits.append(name)
    if not hits:
        return None
    longest = max(len(n.strip()) for n in hits)
    best = [n for n in hits if len(n.strip()) == longest]
    return best[0] if len(best) == 1 else None


def _state_tag(mod_path):
    path = state_path(mod_path)
    if path is None:
        return None
    n = os.path.basename(path)[len("_state_"):-len(".json")]
    return n if len(n) >= 6 else None


def asks_name_only(options):
    """Whether installing these archive options only asks for the name: a lone option without an image. With an
    image (or a cover, or more options) the option window is shown, so the image can be seen before installing."""
    return len(options) == 1 and options[0].kind == "option" and not (options[0].image or options[0].image_name)


def options_to_add(options):
    """Of an archive's options, those to add to an installed mod: all but its cover (the mod has its own)."""
    return [o for o in options if not o.is_cover]


def locked_added(mod_path, source):
    """Storage folders of the options added before from source that could not be removed now because something
    (the running game) holds a file in them. Each folder is renamed and renamed back to find out: opening a file
    does not tell, since a file opened only for reading still opens."""
    key = (source or "").strip().lower()
    sources = option_sources(mod_path)
    root = options_root(mod_path)
    out = []
    for o in scan_installed(mod_path):
        s = sources.get(o.folder)
        if not key or not isinstance(s, str) or s.strip().lower() != key:
            continue
        base = os.path.join(root, o.dir)
        probe = base + ".flk_check"
        try:
            os.rename(base, probe)
        except OSError:
            out.append(o.dir)
            continue
        os.rename(probe, base)
    return out


def _deletable(mod_path, names):
    """[(option name, storage folder)] of names that are options of the mod and turned off, or dividers."""
    want = set(names) - set(load_state(mod_path)["enabled"])
    return [(o.folder, o.dir) for o in scan_installed(mod_path)
            if o.kind in ("option", "header") and o.folder in want]


def emptied_headers(options, names):
    """Names of the dividers left without an option below them (up to the next divider) once the options called names
    are deleted. A divider that has none now (a title line) is not one of them. options: in list order."""
    gone, out = set(names), []
    header, rows = None, []
    for o in list(options) + [None]:
        if o is not None and o.kind == "option":
            rows.append(o.folder)
        elif o is None or o.kind == "header":
            if header is not None and rows and gone.issuperset(rows):
                out.append(header)
            header, rows = o.folder if o is not None else None, []
    return out


def options_size(mod_path, names):
    """Bytes the storage folders of these options take (turned-off options only, as delete_options deletes)."""
    root = options_root(mod_path)
    total = 0
    for _name, d in _deletable(mod_path, names):
        for dp, _dn, fn in os.walk(os.path.join(root, d)):
            for f in fn:
                try:
                    total += os.path.getsize(os.path.join(dp, f))
                except OSError:
                    pass
    return total


def _clear_readonly(func, path, _exc):
    """rmtree's error handler: a read-only file (or folder) cannot be removed on Windows; clear the mark and try
    once more. Anything else stays, as with ignore_errors."""
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def delete_options(mod_path, names):
    """Delete the storage folders of these options to free space. Returns (deleted names, locked names).

    Only options that are turned off, and dividers, are deleted: an enabled option's files are deployed at the top of
    the mod.
    Each folder is first renamed and renamed back (as locked_added) to find files the running game holds; if any
    is held, nothing is deleted. Their names are listed in the state ("deleted"; to get them back the mod is
    installed again) and their sources forgotten. The folder table ("dirs") keeps their rows, so add_options does
    not give their folder numbers again."""
    root = options_root(mod_path)
    targets = _deletable(mod_path, names)
    locked = []
    for name, d in targets:
        base = os.path.join(root, d)
        probe = base + ".flk_check"
        try:
            os.rename(base, probe)
        except OSError:
            locked.append(name)
            continue
        os.rename(probe, base)
    if locked:
        return [], locked
    done = []
    for name, d in targets:
        base = os.path.join(root, d)
        shutil.rmtree(base, onerror=_clear_readonly)
        if not os.path.exists(base):
            done.append(name)
    if not done:
        return [], []
    state = load_state(mod_path)
    if isinstance(state.get("sources"), dict):
        state["sources"] = dict((k, v) for k, v in state["sources"].items() if k not in done)
    old = state.get("deleted") if isinstance(state.get("deleted"), list) else []
    state["deleted"] = sorted(set(x for x in old if isinstance(x, str)) | set(done), key=natural_key)
    state.pop(IDENTITY, None)
    save_state(mod_path, state)
    installed_identity(mod_path)        # kept again
    return done, []


def deleted_options(mod_path):
    """Names in the state's "deleted" list (delete_options), leaving out any whose option is there again. Reads
    only folder names, not files (the preview tab shows this for every mod selected)."""
    st = load_state(mod_path)
    names = st.get("deleted")
    if not isinstance(names, list):
        return []
    root = options_root(mod_path)
    table = option_names(mod_path)
    try:
        present = set(table.get(n, n) for n in os.listdir(root) if os.path.isdir(os.path.join(root, n)))
    except OSError:
        present = set()
    return sorted(set(x for x in names if isinstance(x, str) and x and x not in present), key=natural_key)


def added_from(mod_path, source):
    """Names of the options added to the mod from that file (add_options; compared lowercase), in natural order."""
    srcs = load_state(mod_path).get("sources")
    if not isinstance(srcs, dict):
        return []
    key = source.strip().lower()
    return sorted((f for f, s in srcs.items() if isinstance(s, str) and s.strip().lower() == key), key=natural_key)


def deleted_from(mod_path, source):
    """deleted_options, named as in the file the options are added from: add_options names an option
    '<name> (<source>)' when the mod already had that name, so that ending is taken off. Deleted options forget
    their file, so the names of every deleted option are given."""
    end = " (%s)" % source.strip().lower()
    out = []
    for n in deleted_options(mod_path):
        out.append(n[:-len(end)] if n.lower().endswith(end) else n)
    return sorted(set(out), key=natural_key)


def carry_deleted(mod_path, old, again=False):
    """After a mod was installed again (updated): old is the "deleted" list of the version it replaced. Its names
    that are not options of the new version stay listed. With again, the new version's options of those names that
    are turned off are deleted (delete_options), so they are listed too. Returns the names deleted."""
    names = [x for x in old if isinstance(x, str) and x]
    present = set(o.folder for o in scan_installed(mod_path) if o.kind in ("option", "header"))
    state = load_state(mod_path)
    state["deleted"] = sorted(set(n for n in names if n not in present), key=natural_key)
    save_state(mod_path, state)
    if not again:
        return []
    done, _locked = delete_options(mod_path, [n for n in names if n in present])
    return done


def add_options(mod_path, new_options, source, chosen):
    """Put the options of another archive into an installed (managed) mod. Returns the option names to enable.

    new_options: [(option folder name, {relative path: real file to copy})]. source: archive_source of the archive.
    chosen: option folder names (as in the archive) to turn on.
    Options added earlier from the same source are replaced by these; every other option stays. A name already
    used by another option gets ' (<source>)' after it. The new options get storage folders after the highest
    number in use; they are copied first and the replaced folders deleted after, so a failed copy leaves the mod
    as it was. The state records the source of each added option ("sources"). Enabled options stay enabled,
    except the replaced ones (choose them again through chosen)."""
    root = options_root(mod_path)
    state = load_state(mod_path)
    tag = _state_tag(mod_path)
    if tag is None:
        tag = new_state_tag()
    dirs = option_names(mod_path)
    sources = state.get("sources") if isinstance(state.get("sources"), dict) else {}
    key = source.strip().lower()
    replaced = set(f for f, s in sources.items() if isinstance(s, str) and s.strip().lower() == key)
    existing = []
    for o in scan_installed(mod_path):
        existing.append((o.folder, o.dir))
    keep_names = set(f.lower() for f, _d in existing if f not in replaced)
    old_dirs = [d for f, d in existing if f in replaced]

    prefix = "" if is_nested(root) else tag[:6] + "-"
    top = 0
    # rows of deleted options stay in the table (their folders are gone): their numbers are not given again
    for n in set(os.listdir(root)) | set(dirs):
        if n.lower().startswith(prefix) and n[len(prefix):].isdigit():
            top = max(top, int(n[len(prefix):]))
    width = max(3 if is_nested(root) else 2, len(str(top + len(new_options))))

    plan = []           # (final name, storage folder, files)
    taken = set(keep_names)
    for i, (folder, files) in enumerate(new_options):
        final = folder
        if final.lower() in taken:
            final = "%s (%s)" % (folder, source.strip())
            n = 2
            while final.lower() in taken:
                final = "%s (%s) %d" % (folder, source.strip(), n)
                n += 1
        taken.add(final.lower())
        plan.append((final, "%s%0*d" % (prefix, width, top + i + 1), files, folder))

    made = []
    try:
        for _final, d, files, _f in plan:
            base = os.path.join(root, d)
            made.append(base)
            for rel, real in files.items():
                target = os.path.join(base, rel)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copyfile(real, target)
    except Exception:
        for base in made:
            shutil.rmtree(base, ignore_errors=True)
        raise

    for d in old_dirs:
        shutil.rmtree(os.path.join(root, d), ignore_errors=True)
    table = dict((d, f) for d, f in dirs.items() if f not in replaced)
    new_sources = dict((f, s) for f, s in sources.items() if f not in replaced and isinstance(s, str))
    for final, d, _files, _f in plan:
        table[d] = final
        new_sources[final] = source.strip()
    # a deleted option whose name is back: its old row (folder gone) is no longer a record of a deletion
    back = set(final for final, _d, _files, _f in plan)
    table = dict((d, f) for d, f in table.items() if f not in back or os.path.isdir(os.path.join(root, d)))
    if isinstance(state.get("deleted"), list):
        state["deleted"] = [x for x in state["deleted"] if x not in back]
    state["dirs"] = table
    state["sources"] = new_sources
    state.pop(IDENTITY, None)
    by_archive = dict((f, final) for final, _d, _files, f in plan)
    on = [f for f in state["enabled"] if f not in replaced] + [by_archive[c] for c in chosen if c in by_archive]
    state["enabled"] = sorted(set(on), key=natural_key)
    save_state(mod_path, state, tag=tag)
    return state["enabled"]


def _own_top(mod_path):
    """Names at the top of a mod Fluffylike did not install that are the mod's: not MO2's meta.ini, a storage folder,
    a folder of Fluffylike's records (fluffylike_..._move.mohidden) or that of the chosen preview image."""
    try:
        names = os.listdir(mod_path)
    except OSError:
        return []
    return [n for n in names if n.lower() not in ("meta.ini", MOVING_DIR.lower(), OLD_PREVIEW_DIR) and n.lower() not in OPTIONS_DIRS
            and not (n.lower().startswith("fluffylike_") and n.lower().endswith(".mohidden"))]


def can_add_to(mod_path):
    """Whether options can be added to an installed mod: any mod Fluffylike installed with options, and any other
    that has files (first_option). Not REFramework itself (dinput8.dll at its top): the REFramework window replaces
    that file in place, and options applied later would bring the old one back from the option folder."""
    if is_managed(mod_path):
        return True
    names = _own_top(mod_path)
    return bool(names) and not any(n.lower() == REF_DLL for n in names)


def _link(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def first_option(mod_path, name, tag):
    """Turn a mod without options into one with a single option, name, that is on and holds the mod's files, so
    options can be added to it. In the game nothing changes. tag: new_state_tag.

    The loose files stay where they are and become the option's deployed files; the option gets hard links to them.
    Paks, and an image or modinfo.ini at the top, move into the option, where those of an option mod are. If
    anything fails, the mod is put back as it was before the error goes on."""
    if is_managed(mod_path):
        raise ValueError("already has options: %s" % mod_path)
    rel = []
    for n in _own_top(mod_path):
        full = os.path.join(mod_path, n)
        if os.path.isfile(full):
            rel.append(n)
        for cur, _dirs, names in os.walk(full):
            rel.extend(os.path.relpath(os.path.join(cur, x), mod_path).replace(os.sep, "/") for x in names)
    _has, files, images = split_option_files(rel)
    o = Option(name, {}, files, images)
    if o.kind != "option":
        raise ValueError("no files: %s" % mod_path)
    for r in o.loose:
        with open(os.path.join(mod_path, r), "r+b"):     # PermissionError while a program holds it (see locked_files)
            pass
    storage = os.path.join(mod_path, OPTIONS_DIR)
    base = os.path.join(storage, tag[:6], "001")
    moved = []
    try:
        os.makedirs(base)
        for r in o.loose:
            _link(os.path.join(mod_path, r), os.path.join(base, r))
        for r in rel:
            if r not in o.loose:
                os.rename(os.path.join(mod_path, r), os.path.join(base, r))
                moved.append(r)
        save_state(mod_path, {"enabled": [name], "applied": list(o.loose), "dirs": {"001": name}}, tag=tag[:6])
    except BaseException:
        for r in moved:
            os.rename(os.path.join(base, r), os.path.join(mod_path, r))
        shutil.rmtree(storage, ignore_errors=True)
        raise


def undo_first_option(mod_path, name):
    """Take first_option back (adding the options after it failed): only the files of that option are left, at the
    top of the mod, and the storage folder is removed."""
    apply_options(mod_path, [name])
    root = options_root(mod_path)
    for o in scan_installed(mod_path):
        if o.folder != name:
            continue
        base = os.path.join(root, o.dir)
        for r in o.loose:
            if not os.path.lexists(os.path.join(mod_path, r)):       # never remove the only copy
                raise OSError("not put back: %s" % r)
        for n in os.listdir(base):
            if n not in o.loose and os.path.isfile(os.path.join(base, n)):
                os.rename(os.path.join(base, n), os.path.join(mod_path, n))
    shutil.rmtree(os.path.join(mod_path, OPTIONS_DIR), ignore_errors=True)


def stash_added(mod_path, dest):
    """Copy the options added from other archives (option_sources) out of the mod into dest, before the mod is
    replaced (MO2 removes the whole folder). Returns [(source, [(option name, {relative path: copied file})],
    names of those options that were enabled)], in the order of added_sources; [] if nothing was added.
    The copies of options changed by "Move armor", "Move hairstyle" or "Move weapon" are put back as they were
    before (armor_move.put_back_copies): the records and the files set aside go with the old folder. The mod
    itself is left as it is."""
    from . import armor_move        # it imports this module
    sources = option_sources(mod_path)
    if not sources:
        return []
    root = options_root(mod_path)
    enabled = set(load_state(mod_path)["enabled"])
    by_source = {}
    options = [o for o in scan_installed(mod_path) if o.folder in sources]
    copies = {}                 # storage folder name -> its copy
    for i, o in enumerate(options):
        base = os.path.join(root, o.dir)
        copies[o.dir] = os.path.join(dest, "%03d" % i)
        for cur, _dirs, names in os.walk(base):
            for n in names:
                real = os.path.join(cur, n)
                target = os.path.join(copies[o.dir], os.path.relpath(real, base))
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copyfile(real, target)
    armor_move.put_back_copies(mod_path, copies)
    for o in options:
        files = {}
        for cur, _dirs, names in os.walk(copies[o.dir]):
            for n in names:
                target = os.path.join(cur, n)
                files[os.path.relpath(target, copies[o.dir]).replace(os.sep, "/")] = target
        by_source.setdefault(sources[o.folder], []).append((o.folder, files))
    out = []
    for source, _count in added_sources(mod_path):
        options = by_source.get(source, [])
        if options:
            out.append((source, options, [n for n, _f in options if n in enabled]))
    return out


def restore_added(mod_path, stash):
    """Put the options from stash_added back into the (newly installed) mod with add_options. Returns the names of
    the restored options that were enabled before (under their final names), to enable with the rest."""
    on = []
    for source, options, chosen in stash:
        before = set(load_state(mod_path)["enabled"])
        after = add_options(mod_path, options, source, chosen)
        on.extend(n for n in after if n not in before)
    return on


# ---------------------------------------------------------------- pak mapping

_PATCH_NAME = re.compile(r"^re_chunk_000.*\.patch_\d+\.pak$", re.I)
_PATCH_NUMBER = re.compile(r"\.patch_(\d+)\.pak$", re.I)
# the names REFramework goes by (IntegrityCheckBypass::scan_patch_files_count) to number the mod paks after them
_SUB_PATCH = re.compile(r"^re_chunk_\d+\.pak\.sub_\d+\.pak\.patch_(\d+)\.pak$")
_pak_limit = [PAK_LAST - 15]        # until the game folder is read: official patch 15 (2026-12)
PAK_FLAG_LOCKED = 0x8       # 'TOC locked' flag in the pak header. On for the game's official paks, off for mod paks


def read_pak_limit(game_dir):
    """Work out how many mod paks the game loads (pak_limit): REFramework numbers them from the highest patch number in
    the game folder on, so each official patch takes one away. A mod pak put there by hand under such a name counts
    too, as REFramework does not tell them apart. Without such a name the limit stays as it was."""
    numbers = [int(m.group(1)) for m in map(_SUB_PATCH.match, os.listdir(game_dir)) if m]
    if numbers:
        _pak_limit[0] = max(PAK_LAST - max(numbers), 0)


def pak_limit():
    return _pak_limit[0]


def pak_warn():
    """The number of mod paks from which the user is warned."""
    return max(pak_limit() - PAK_WARN_BEFORE, 1)


def is_numbered_pak_name(name):
    """Whether this is a name the game used to read directly (re_chunk_000...patch_NNN.pak).

    REFramework from 2026-09 on no longer loads such names from the game folder; it only adds the paks in pak_mods.
    """
    return bool(_PATCH_NAME.match(name))


def is_mod_pak(path):
    """True only when the pak header shows an unlocked (mod-made) pak. False if unreadable or of an unknown form."""
    try:
        with open(path, "rb") as f:
            head = f.read(8)
    except OSError:
        return False
    if len(head) < 8 or head[:4] != b"KPKA":
        return False
    return not (int.from_bytes(head[6:8], "little") & PAK_FLAG_LOCKED)


def plain_pak_name(name, taken):
    """A plain name that keeps only the number of a numbered name (pak_017.pak), not clashing with taken
    (set of lowercase names)."""
    m = _PATCH_NUMBER.search(name)
    base = "pak_%s" % (m.group(1) if m else "x")
    new, n = base + ".pak", 2
    while new.lower() in taken:
        new = "%s_%d.pak" % (base, n)
        n += 1
    return new


def free_pak_name(name, taken):
    """The name of a pak, with a number at the end (a_2.pak) if it is in taken (set of lowercase names)."""
    new, n = name, 2
    while new.lower() in taken:
        new = "%s_%d%s" % (name[:-4], n, name[-4:])
        n += 1
    return new


MAX_PATH_CHARS = 259      # longest path Windows handles unless long paths were turned on (260 with the ending zero)


def longest_path(mods_dir, mod_name, rels):
    """(length, path) of the longest real path the files would get in the mod folder. rels use / or \\."""
    best = (0, "")
    for r in rels:
        p = os.path.join(mods_dir, mod_name, r.replace("/", "\\"))
        if len(p) > best[0]:
            best = (len(p), p)
    return best


def longest_option_path(mod_path, options):
    """(length, path) of the longest real path an option file has in the installed mod: where it is kept (under
    mo2_options) and where it is deployed. The mod may have been renamed in MO2 to a longer name since installation."""
    best = (0, "")
    root = options_root(mod_path)
    for o in options:
        if o.kind != "option":
            continue
        for rel in o.paks + o.loose:
            for p in (os.path.join(root, o.dir, rel), os.path.join(mod_path, rel)):
                p = p.replace("/", "\\")
                if len(p) > best[0]:
                    best = (len(p), p)
    return best


def _pak_dirs(mod_path):
    """Folders whose top-level paks are the mod's paks: [(folder, prefix shown before the name)].
    The mod folder itself, and for a managed mod every option folder (enabled or not). A folder without paks
    adds nothing, so the option folders are only listed, not read."""
    if not is_managed(mod_path):
        return [(mod_path, "")]
    root = options_root(mod_path)
    try:
        names = sorted(os.listdir(root), key=natural_key)
    except OSError:
        names = []
    table = option_names(mod_path)
    return [(os.path.join(root, f), table.get(f, f) + "\\") for f in names
            if not is_extras(f) and os.path.isdir(os.path.join(root, f))] + [(mod_path, "")]


def _numbered_mod_pak(folder, name):
    """Whether the file of that name in the folder is a mod pak under a numbered name (re_chunk_000...patch_NNN.pak)."""
    full = os.path.join(folder, name)
    return is_numbered_pak_name(name) and os.path.isfile(full) and is_mod_pak(full)


def numbered_paks(mod_path):
    """Numbered mod paks of the mod (re_chunk_000...patch_NNN.pak), by name. For a managed mod they are shown
    as 'option folder\\name'."""
    return look_paks(mod_path)[1]


def game_folder_mod_paks(game_dir):
    """Mod paks put straight into the game folder under numbered names (re_chunk_000...patch_NNN.pak), by name.

    The game's own paks have the same kind of names; they are told apart by the locked flag in the pak header.
    The latest REFramework does not load such mod paks, and MO2 cannot turn them on or off.
    """
    try:
        names = sorted(os.listdir(game_dir), key=natural_key)
    except OSError:
        return []
    return [n for n in names if _numbered_mod_pak(game_dir, n)]


def strip_numbered_paks(mod_path):
    """Rename the numbered mod paks (top of the mod folder, or of each option folder) to plain names.
    Returns [(old name, new name)]"""
    done = []
    for folder, prefix in _pak_dirs(mod_path):
        try:
            names = sorted(os.listdir(folder), key=natural_key)
        except OSError:
            continue
        taken = set(n.lower() for n in names)
        for old in names:
            full = os.path.join(folder, old)
            if not _numbered_mod_pak(folder, old):
                continue
            new = plain_pak_name(old, taken)
            os.rename(full, os.path.join(folder, new))
            taken.add(new.lower())
            done.append((prefix + old, prefix + new))
    return done


def top_paks(mod_path):
    """The paks at the top of a mod folder, numbered names left out (as mod_paks). In a managed mod: put there by hand."""
    try:
        names = os.listdir(mod_path)
    except OSError:
        return []
    return sorted((n for n in names if n.lower().endswith(".pak") and not is_numbered_pak_name(n)
                   and os.path.isfile(os.path.join(mod_path, n))), key=natural_key)


def _inner_paks(folder):
    """The paks directly in a pak_mods folder of a mod, numbered names left out (as pak_mods_paks)."""
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    return sorted((n for n in names if n.lower().endswith(".pak") and not is_numbered_pak_name(n)
                   and os.path.isfile(os.path.join(folder, n))), key=natural_key)


def lift_pak_mods(mod_path):
    """Move the paks in the pak_mods folders of an installed mod (at its top and in its options, the turned off ones
    too) out of them, as the installer does since 0.3.4 (_lift_pak_mods). In there the game reads them by their own
    names, after the numbered ones: they win over other mods whatever the MO2 priority. The enabled options stay.
    Returns ([(old name, new name)], [(name, why it could not be moved)])."""
    done, failed, waiting, stored = [], [], set(), []

    def move(folder, name, prefix):
        parent = os.path.dirname(folder)
        try:
            new = free_pak_name(name, set(n.lower() for n in os.listdir(parent)))
            os.rename(os.path.join(folder, name), os.path.join(parent, new))
        except OSError as e:
            failed.append((prefix + PAK_FOLDER + "\\" + name, str(e)))
            return False
        done.append((prefix + PAK_FOLDER + "\\" + name, prefix + new))
        return True

    state = load_state(mod_path) if is_managed(mod_path) else None
    for folder, prefix in _pak_dirs(mod_path):
        if folder == mod_path:
            continue
        inner = os.path.join(folder, PAK_FOLDER)
        for n in _inner_paks(inner):
            if not move(inner, n, prefix):
                waiting.add(n.lower())
        _remove_if_empty(inner)
        try:
            stored += [os.path.join(folder, n) for n in os.listdir(folder) if n.lower().endswith(".pak")]
        except OSError:
            pass
    inner = os.path.join(mod_path, PAK_FOLDER)
    applied = {r.lower(): r for r in state["applied"]} if state else {}
    gone = set()
    for n in _inner_paks(inner):
        rel, full = (PAK_FOLDER + "/" + n).lower(), os.path.join(inner, n)
        if rel in applied and n.lower() in waiting:
            continue                    # its option still has it in pak_mods: the next time
        if rel in applied and any(_same_pak(full, p) for p in stored):
            try:                        # only the deployed copy of an option's pak
                os.remove(full)
            except OSError as e:
                failed.append((PAK_FOLDER + "\\" + n, str(e)))
                continue
            gone.add(rel)
        elif move(inner, n, ""):
            gone.add(rel)
    _remove_if_empty(inner)
    if state and (done or gone):
        state["applied"] = [r for r in state["applied"] if r.lower() not in gone]
        save_state(mod_path, state)
    return done, failed


def _remove_if_empty(folder):
    try:
        os.rmdir(folder)
    except OSError:
        pass


def _same_pak(a, b):
    """Whether two files are one (a hard link) or, where links could not be made, a copy."""
    try:
        return os.path.samefile(a, b) or filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def look_paks(mod_path, inside=None):
    """(mod_paks, numbered_paks) of one mod, from one look into its folders. If an inside list is given, the names of
    the paks in its pak_mods folders are added to it (what lift_pak_mods moves), each once though it is deployed too.

    This runs for every enabled mod each time the warnings are worked out. So each option folder is listed once, only
    its top level, and the modinfo.ini files are read only when two or more enabled options have paks (they set the order).
    """
    paks, numbered = [], []
    last = 0
    if is_managed(mod_path):
        root = options_root(mod_path)
        state = load_state(mod_path)
        on = set(state["enabled"])
        table = option_names(mod_path)
        try:
            with os.scandir(root) as entries:
                folders = sorted((e.name for e in entries if not is_extras(e.name) and e.is_dir()), key=natural_key)
        except OSError:
            folders = []
        have = {}                           # enabled option folder -> its paks
        for f in folders:
            base = os.path.join(root, f)
            try:
                with os.scandir(base) as entries:
                    entries = list(entries)
                names = sorted((e.name for e in entries if e.name.lower().endswith(".pak") and e.is_file()),
                               key=natural_key)
            except OSError:
                continue
            if inside is not None and any(e.name.lower() == PAK_FOLDER for e in entries):
                inside += _inner_paks(os.path.join(base, PAK_FOLDER))
            numbered += [table.get(f, f) + "\\" + n for n in names if _numbered_mod_pak(base, n)]
            names = [n for n in names if not is_numbered_pak_name(n)]
            if names and table.get(f, f) in on:
                have[f] = names
        order = list(have)
        if len(order) > 1:
            sources = option_sources(mod_path)
            # the options without paks and the ones turned off count too: they can be the main mod (added_order_key)
            infos = dict((f, _read_modinfo(os.path.join(root, f))) for f in folders)
            named = [(table.get(f, f), i) for f, i in infos.items()]
            key = added_order_key(sources, named)
            order.sort(key=lambda f: key(table.get(f, f), infos[f]))
            if saved_order(state):
                default = sorted((n for n, _i in named), key=lambda n: key(n, None))
                at = merge_order(saved_order(state), default, late_options(sources, named))
                order.sort(key=lambda f: at.index(table.get(f, f)))
        for k, f in enumerate(order, 1):
            paks += [(os.path.join(root, f, n), k, n) for n in have[f]]
        last = len(order) + 1
    try:
        names = sorted(os.listdir(mod_path), key=natural_key)
    except OSError:
        names = []
    numbered += [n for n in names if _numbered_mod_pak(mod_path, n)]
    if inside is not None and any(n.lower() == PAK_FOLDER for n in names):
        deployed = set(r.lower() for r in state["applied"]) if is_managed(mod_path) else ()
        have = set(n.lower() for n in inside)
        inside += [n for n in _inner_paks(os.path.join(mod_path, PAK_FOLDER))
                   if not (n.lower() in have and (PAK_FOLDER + "/" + n).lower() in deployed)]
    return paks + [(os.path.join(mod_path, n), last, n) for n in top_paks(mod_path)], numbered


def mod_paks(mod_path):
    """Paks of one mod to send to pak_mods: [(real path, option order, original name)].

    A managed mod gives the paks of its enabled options, then those at its top (put there by hand: they win); any
    other mod gives its top-level paks. The option order counts only the options with paks.
    Names the game reads directly (re_chunk_000...patch_NNN.pak) are skipped, at the top of a plain mod and in
    options alike (they are renamed at install or by the warning's fix).
    """
    return look_paks(mod_path)[0]


def shown_paks(mod_path, named):
    """(paks, stored) for the Preview tab: the paks of a mod that go to the game when it is enabled, as [(option name,
    pak name)] in the order they load, and the folder (from the mod's) the options' paks are kept in: the option's
    own, or the one the options share if several have paks (each pak name then starts with the number of its
    own); '' without any. The option name is '' without named and
    for a pak outside the options. The paks in the mod's own pak_mods (pak_mods_paks) come last."""
    root = options_root(mod_path) if is_managed(mod_path) else None
    paks, names, folders = [], {}, set()
    for src, _k, name in mod_paks(mod_path):
        folder = os.path.dirname(src)
        kept = folder != mod_path
        if kept:
            folders.add(folder)
        if kept and named and folder not in names:
            rel = os.path.relpath(folder, root)
            names[folder] = _read_modinfo(folder).get("name", "").strip() or option_names(mod_path).get(rel, rel)
        paks.append((names.get(folder, ""), name, folder if kept else ""))
    place = os.path.commonpath(folders) if folders else ""
    paks = [(option, os.path.join(os.path.relpath(folder, place), name) if folder and len(folders) > 1 else name)
            for option, name, folder in paks]
    have = set(pak_mods_paks([mod_path]))
    if have:
        paks += [("", n) for n in sorted(os.listdir(os.path.join(mod_path, PAK_FOLDER)), key=natural_key)
                 if n.lower() in have]
    return paks, os.path.relpath(place, mod_path) if place else ""


def exe_icon(path):
    """The largest icon of a Windows program as the bytes of a one-image .ico file (Qt reads it), or None. Read from
    the program's resources (group icon 14 lists the sizes, icon 3 holds each image); nothing is written. Used to show
    the user's own game icon for a mod without an image (never shipped with the plugin)."""
    try:
        with open(path, "rb") as f:
            def rd(at, n):
                f.seek(at)
                b = f.read(n)
                if len(b) != n:
                    raise ValueError("short read")
                return b
            if rd(0, 2) != b"MZ":
                return None
            pe = struct.unpack("<I", rd(0x3C, 4))[0]
            if rd(pe, 4) != b"PE\0\0":
                return None
            nsec, = struct.unpack("<H", rd(pe + 6, 2))
            optsz, = struct.unpack("<H", rd(pe + 20, 2))
            opt = pe + 24
            magic, = struct.unpack("<H", rd(opt, 2))
            rsrc_rva, _size = struct.unpack("<II", rd(opt + (112 if magic == 0x20B else 96) + 16, 8))
            if not rsrc_rva:
                return None
            secs = []
            for i in range(nsec):
                sec = rd(opt + optsz + i * 40, 40)
                va, vsz = struct.unpack("<II", sec[12:20])
                rawsz, raw = struct.unpack("<II", sec[16:24])
                secs.append((va, max(vsz, rawsz), raw))

            def at(rva):
                for va, sz, raw in secs:
                    if va <= rva < va + sz:
                        return rva - va + raw
                raise ValueError("rva outside sections")
            base = at(rsrc_rva)

            def entries(d):
                n1, n2 = struct.unpack("<HH", rd(base + d + 12, 4))
                return [struct.unpack("<II", rd(base + d + 16 + i * 8, 8)) for i in range(n1 + n2)]

            def leaf(o):
                while o & 0x80000000:
                    sub = entries(o & 0x7FFFFFFF)
                    if not sub:
                        return None
                    o = sub[0][1]
                rva, size = struct.unpack("<II", rd(base + o, 8))
                return rd(at(rva), size)
            top = dict(entries(0))
            if 14 not in top or 3 not in top:
                return None
            groups = entries(top[14] & 0x7FFFFFFF)
            if not groups:
                return None
            group = leaf(groups[0][1])
            images = dict((name, o) for name, o in entries(top[3] & 0x7FFFFFFF))
            best = None
            for i in range(struct.unpack("<H", group[4:6])[0]):
                w, h, colours, _r, planes, bpp, size, ident = struct.unpack("<BBBBHHIH", group[6 + i * 14:20 + i * 14])
                key = ((w or 256) * (h or 256), bpp)
                if ident in images and (best is None or key > best[0]):
                    best = (key, (w, h, colours, planes, bpp, ident))
            if best is None:
                return None
            w, h, colours, planes, bpp, ident = best[1]
            data = leaf(images[ident])
            if not data:
                return None
            return struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", w, h, colours, 0, planes, bpp,
                                                              len(data), 22) + data
    except (OSError, ValueError, struct.error, KeyError, IndexError):
        return None


def pak_mods_paks(mod_paths):
    """Lowercase names of the paks the mods hold as pak_mods\\name.pak (put there by other installers). They are
    not mapped, but the game reads them since MO2 shows the mod folders over the game folder, so the pak count
    warning counts them: each name once (MO2 shows one file of a name), only the top of pak_mods, no numbered
    names (as mod_paks)."""
    names = set()
    for mod_path in mod_paths:
        base = os.path.join(mod_path, "pak_mods")
        try:
            entries = os.listdir(base)
        except OSError:
            continue
        for n in entries:
            if n.lower().endswith(".pak") and not is_numbered_pak_name(n) and os.path.isfile(os.path.join(base, n)):
                names.add(n.lower())
    return sorted(names)


def pak_target_name(mod_index, opt_index, pak_index, name):
    """Name shown inside pak_mods: mod, option (000 for a mod without options) and pak within the option, in fixed
    widths. REFramework reads that folder unsorted, in the order Windows lists it (as text), so the numbers must
    sort as text. The extension must be lowercase to be read."""
    stem = name[:-4] if name.lower().endswith(".pak") else name
    return "%03d_%03d_%02d_%s.pak" % (mod_index, opt_index, pak_index, stem)


def plan_pak_mappings(mod_paths, failed=None, numbered=None):
    """Active mod folders ordered from lowest priority -> [(real path, name inside pak_mods)].

    A later (higher priority) mod gets a later name, so it is read later and wins.
    If reading one mod fails, only that mod is left out (so one mod does not drop them all).
    If a failed list is given, the left-out mods are added to it as (folder, error text).
    If a numbered list is given, the mods with numbered paks are added to it as (folder, numbered_paks).
    """
    out = []
    idx = 0
    for mp in mod_paths:
        try:
            paks, odd = look_paks(mp)
        except Exception as e:
            if failed is not None:
                failed.append((mp, "%s: %s" % (type(e).__name__, e)))
            continue
        if odd and numbered is not None:
            numbered.append((mp, odd))
        if not paks:
            continue
        idx += 1
        within = {}
        for src, k, name in paks:
            within[k] = within.get(k, 0) + 1
            out.append((src, pak_target_name(idx, k, within[k], name)))
    return out


# ---------------------------------------------------------------- REFramework forced load
# MO2 starts REFramework (dinput8.dll in a mod) only when the game's executable has a "force load library" entry in
# the profile's settings.ini. MO2 reads that file when it opens the profile and keeps it in memory: an entry written
# while the profile is open is not used until MO2 opens the profile again (tested 2026-12-17: neither a refresh nor
# running the game picked it up; MO2 re-read it only after the game exited).
REF_DLL = "dinput8.dll"


def qt_ini_key(s):
    """Escape one part of a key the way QSettings writes it in an ini file."""
    out = []
    for ch in s:
        if ch == "/":
            out.append("\\")
        elif ch.isascii() and (ch.isalnum() or ch in "_-."):
            out.append(ch)
        elif ord(ch) <= 0xFF:
            out.append("%%%02X" % ord(ch))
        else:
            out.append("%%U%04X" % ord(ch))
    return "".join(out)


def qt_ini_value(raw):
    """Read a QSettings ini value as a string (quotes, backslash escapes and @ByteArray(...) undone)."""
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    buf = bytearray()
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            n = s[i + 1]
            if n == "x":
                j = i + 2
                while j < len(s) and s[j] in "0123456789abcdefABCDEF":
                    j += 1
                buf.extend(bytes([int(s[i + 2:j], 16) & 0xFF])) if j > i + 2 else None
                i = j
                continue
            buf.extend({"n": b"\n", "t": b"\t", "r": b"\r", "0": b"\0"}.get(n, n.encode("utf-8")))
            i += 2
            continue
        buf.extend(c.encode("utf-8"))
        i += 1
    s = buf.decode("utf-8", "replace")
    if s.startswith("@ByteArray(") and s.endswith(")"):
        s = s[len("@ByteArray("):-1]
    return s


def read_ini_sections(text):
    """{lowercase section: {key: raw value}} of an ini text (keys kept as written)."""
    out = {}
    cur = None
    for line in text.splitlines():
        t = line.strip()
        if t.startswith("[") and t.endswith("]"):
            cur = out.setdefault(t[1:-1].lower(), {})
        elif cur is not None and "=" in t and not t.startswith(";"):
            k, _sep, v = t.partition("=")
            cur[k.strip()] = v
    return out


def mo2_instance(base_dir, ini_text):
    """What Fluffylike reads from ModOrganizer.ini: {'game': managed game name, 'profile': folder of the last selected
    profile (None if none), 'profiles', 'mods', 'overwrite': folders, 'titles': titles of the executable entries by
    lowercase exe name}. Every entry is listed: a user can make several for the same exe."""
    sec = read_ini_sections(ini_text)
    gen, st = sec.get("general", {}), sec.get("settings", {})
    base = qt_ini_value(st.get("base_directory", "")) or base_dir

    def place(key, default):
        v = qt_ini_value(st.get(key, "")) or "%BASE_DIR%/" + default
        return os.path.normpath(v.replace("%BASE_DIR%", base))

    profile = qt_ini_value(gen.get("selected_profile", ""))
    profiles = place("profiles_directory", "profiles")
    titles = {}
    exe = sec.get("customexecutables", {})
    for k, v in exe.items():
        if k.endswith("\\binary"):
            n = k[:-len("binary")]
            title = qt_ini_value(exe.get(n + "title", ""))
            name = os.path.basename(qt_ini_value(v).replace("\\", "/")).lower()
            if title and name:
                titles.setdefault(name, [])
                if title not in titles[name]:
                    titles[name].append(title)
    return {"game": qt_ini_value(gen.get("gameName", "")),
            "profile": os.path.join(profiles, profile) if profile else None,
            "profiles": profiles, "mods": place("mods_directory", "mods"),
            "overwrite": place("overwrite_directory", "overwrite"), "titles": titles}


def find_mo2_ini(base_dir, folders):
    """ModOrganizer.ini of the instance whose base folder is base_dir, looked for in folders. It is in the instance
    folder, which is the base folder unless the base folder was set elsewhere. None if no instance has it."""
    want = os.path.normcase(os.path.normpath(base_dir))
    for d in folders:
        ini = os.path.join(d, "ModOrganizer.ini")
        try:
            with open(ini, encoding="utf-8", errors="replace") as f:
                st = read_ini_sections(f.read()).get("settings", {})
        except OSError:
            continue
        base = qt_ini_value(st.get("base_directory", "")) or d
        if os.path.normcase(os.path.normpath(base)) == want:
            return ini
    return None


# ---------------------------------------------------------------- settings shared by every profile

RE_DATA_DIR = "fluffylike_re_data"     # in the instance's base folder: reframework\data gathered from the mods
NATIVES_DIR = "fluffylike_natives"     # in the instance's base folder: files made under natives while the game ran
REF_SETTINGS_FILES = ("re2_fw_config.txt", "ref_ui.ini", "ref_dropdown_status.ini")
REF_DIR = "fluffylike_ref"             # in the instance's base folder: REFramework's own settings (menu key and so on)
REF_PREVIOUS_DIR = "previous"         # in REF_DIR: the kept file a newer one from overwrite replaced (one copy)
REF_LOGS_DIR = "logs"                 # in REF_DIR: REFramework's logs and crash dump
# Logs REFramework writes at the top of the game folder. Mapped from REF_LOGS_DIR (tested 2026-12-19: written there,
# and the log -> log.prev rename at start works there too)
REF_LOG_FILES = ("re2_framework_log.txt", "re2_framework_log.prev.txt", "reframework_faulty_files.txt",
                 "reframework_accessed_files.txt", "reframework_loose_files.txt")
REF_DUMP_FILE = "reframework_crash.dmp"   # written only on a crash, not tested mapped: moved after the run instead
REF_EMPTY_DIRS = ("autorun", "fonts", "plugins")   # REFramework makes these under reframework\ in overwrite


def gather_natives(overwrite_dir, kept_dir):
    """Move the files under overwrite\\natives (made by script mods while the game ran) into kept_dir, and remove the
    folders left empty. A file in overwrite replaces the kept one when it is newer; an older one is left there, or
    removed when it is the same. A file that cannot be moved (in use) stays in overwrite and the rest goes on.
    Returns {'moved': [path under natives], 'left': [...], 'failed': [...]}."""
    rep = {"moved": [], "left": [], "failed": []}
    top = os.path.join(overwrite_dir, "natives")
    for root, _dirs, files in os.walk(top, topdown=False):
        for n in files:
            src = os.path.join(root, n)
            rel = os.path.relpath(src, top)
            dst = os.path.join(kept_dir, rel)
            tmp = dst + ".fluffylike_tmp"
            try:
                if os.path.isfile(dst) and os.path.getmtime(src) <= os.path.getmtime(dst):
                    if not filecmp.cmp(src, dst, shallow=False):
                        rep["left"].append(rel)
                        continue
                else:
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(src, tmp)
                    os.replace(tmp, dst)
                os.remove(src)
                rep["moved"].append(rel)
            except OSError:
                if os.path.isfile(tmp):
                    os.remove(tmp)
                rep["failed"].append(rel)
        try:
            os.rmdir(root)              # only an empty folder goes
        except OSError:
            pass
    return rep


def gather_ref_logs(overwrite_dir, ref_dir):
    """Move REFramework's logs and crash dump out of overwrite into ref_dir\\logs, and remove the empty folders
    REFramework leaves there (a folder with anything in it is kept). A file in overwrite replaces the kept one when
    it is newer, or the kept one is the empty file made for the mapping. A file that cannot be moved (the kept one
    held open by another program) stays in overwrite and the rest goes on. Returns {'moved': [file], 'left': [file],
    'failed': [file], 'dirs': [folder removed]}."""
    rep = {"moved": [], "left": [], "failed": [], "dirs": []}
    logs = os.path.join(ref_dir, REF_LOGS_DIR)
    for n in REF_LOG_FILES + (REF_DUMP_FILE,):
        src = os.path.join(overwrite_dir, n)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(logs, n)
        if (os.path.isfile(dst) and os.path.getsize(dst) > 0
                and os.path.getmtime(src) <= os.path.getmtime(dst)):
            rep["left"].append(n)
            continue
        os.makedirs(logs, exist_ok=True)
        tmp = dst + ".fluffylike_tmp"
        try:
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
        except OSError:
            if os.path.isfile(tmp):
                os.remove(tmp)
            rep["failed"].append(n)
            continue
        os.remove(src)
        rep["moved"].append(n)
    rf = os.path.join(overwrite_dir, "reframework")
    for d in REF_EMPTY_DIRS + ("",):
        path = os.path.join(rf, d) if d else rf
        try:
            os.rmdir(path)              # only an empty folder goes
            rep["dirs"].append(os.path.join("reframework", d) if d else "reframework")
        except OSError:
            pass
    return rep


def ref_log_placeholders(ref_dir):
    """The log files in ref_dir\\logs, made empty where missing (a mapping needs a file that exists)."""
    logs = os.path.join(ref_dir, REF_LOGS_DIR)
    os.makedirs(logs, exist_ok=True)
    out = []
    for n in REF_LOG_FILES:
        path = os.path.join(logs, n)
        if not os.path.isfile(path):
            open(path, "wb").close()
        out.append(path)
    return out


def gather_ref_settings(overwrite_dir, ref_dir):
    """Move REFramework's own settings out of overwrite into ref_dir (<base>\\fluffylike_ref), where they are kept
    even when overwrite is emptied. REFramework writes there only a file not mapped yet (first run, or one left from
    before), so a file in overwrite replaces the kept one only when it is newer; an older leftover is left as is.
    Newer is not better: after a run without the mapping REFramework writes its defaults there. So the kept file it
    replaces, when its content differs, is saved first under REF_PREVIOUS_DIR (one copy, replaced the next time).
    Returns {'moved': [file], 'left': [file], 'previous': [file saved under REF_PREVIOUS_DIR]}."""
    rep = {"moved": [], "left": [], "previous": []}
    for n in REF_SETTINGS_FILES:
        src = os.path.join(overwrite_dir, n)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(ref_dir, n)
        if os.path.exists(dst) and os.path.getmtime(src) <= os.path.getmtime(dst):
            rep["left"].append(n)
            continue
        os.makedirs(ref_dir, exist_ok=True)
        if os.path.isfile(dst) and not filecmp.cmp(src, dst, shallow=False):
            prev = os.path.join(ref_dir, REF_PREVIOUS_DIR)
            os.makedirs(prev, exist_ok=True)
            shutil.copy2(dst, os.path.join(prev, n))
            rep["previous"].append(n)
        tmp = dst + ".fluffylike_tmp"
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
        os.remove(src)
        rep["moved"].append(n)
    return rep


def enabled_mods(profile_dir):
    """Names of the mods turned on in a profile's modlist.txt."""
    try:
        with open(os.path.join(profile_dir, "modlist.txt"), encoding="utf-8-sig") as f:
            return [line[1:].strip() for line in f if line.startswith("+")]
    except OSError:
        return []


def has_forced_load(settings_text, title):
    """Whether settings.ini already has any force-load entry (on or off) for the executable with this title."""
    pre = qt_ini_key(title).lower() + "\\"
    sec = read_ini_sections(settings_text).get("forced_libraries", {})
    return any(k.lower().startswith(pre) for k in sec)


def add_forced_load(settings_text, title, process):
    """settings.ini text with one enabled force-load entry (process -> dinput8.dll) for the executable title."""
    k = qt_ini_key(title)
    lines = ["%s\\enabled=true" % k, "%s\\1\\enabled=true" % k, "%s\\1\\library=%s" % (k, REF_DLL),
             "%s\\1\\process=%s" % (k, process), "%s\\size=1" % k]
    nl = "\r\n" if "\r\n" in settings_text else "\n"
    rows = settings_text.splitlines()
    head = next((i for i, r in enumerate(rows) if r.strip().lower() == "[forced_libraries]"), None)
    if head is None:
        while rows and not rows[-1].strip():
            rows.pop()
        rows += ([""] if rows else []) + ["[forced_libraries]"] + lines
    else:
        end = head + 1
        while end < len(rows) and not rows[end].strip().startswith("["):
            end += 1
        while end > head + 1 and not rows[end - 1].strip():
            end -= 1
        rows[end:end] = lines
    return nl.join(rows) + nl


# ---------------------------------------------------------------- REFramework nightly builds
# Every nightly is a GitHub release tagged "nightly-<number>-<commit>". dinput8.dll holds the 40-character commit it
# was built from, so the installed build can be told from the file itself (seen in 01240 and 01473).
REF_REPO = "praydog/REFramework-nightly"
REF_RELEASES_URL = "https://github.com/%s/releases" % REF_REPO
REF_ASSET = "REFramework.zip"          # one dll for every supported game since the monolithic build
_TAG = re.compile(r"^nightly-(\d+)-([0-9a-f]{40})$", re.I)
_HASH = re.compile(rb"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])")
_META_NIGHTLY = re.compile(r"nightly\s*0*(\d+)", re.I)


def parse_nightly_tag(tag):
    """(number like '01473', commit) of a nightly release tag, or None."""
    m = _TAG.match((tag or "").strip())
    return (m.group(1), m.group(2).lower()) if m else None


def dll_commits(data):
    """Lowercase 40-character commit hashes written inside a dll."""
    return set(h.decode("ascii") for h in _HASH.findall(data))


def nightly_from_version(text):
    """Nightly number from a mod version text like 'Nightly01240', or None."""
    m = _META_NIGHTLY.search(text or "")
    return m.group(1).zfill(5) if m else None


def nightly_label(number):
    return "Nightly %s" % number


def dll_from_zip(data):
    """Bytes of dinput8.dll in a REFramework zip (the one closest to the top), or None."""
    import io
    import zipfile
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if n.replace("\\", "/").rsplit("/", 1)[-1].lower() == REF_DLL]
        if not names:
            return None
        names.sort(key=lambda n: n.replace("\\", "/").count("/"))
        return z.read(names[0])
