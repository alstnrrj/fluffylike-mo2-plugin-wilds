# -*- coding: utf-8 -*-
"""The equipment tables: the json files made from the game's data that name armor, weapons and hairstyles and know
their files. Some come with the plugin; newer ones, for equipment a game update added, can be downloaded
(tables_ui.py) and are kept in the plugin's data folder, one folder per date. The newer set is used, always as a
whole, as the tables go together. Uses neither mobase nor PyQt."""
import io
import json
import os
import re
import shutil
import zipfile
import zlib

from . import common, core

# {"date": "2026-12-24", "game": "1.043", "format": 1, "files": {name: crc32}} (dev\build_tables.py)
INFO = "tables_info.json"
FORMAT = 1                      # raised when the plugin needs the tables in another form: other formats are not used
# the tables, each with the keys it must have
NAMES = {"armor_names.json": (), "armor_refs.json": ("female_avp", "slots"), "equip_hashes.json": ("spots",),
         "hair_names.json": ("models", "prefabs"), "weapon_names.json": ("types", "models"),
         "weapon_refs.json": ("models",)}
MAX_SIZE = 64 * 1024 * 1024     # of one file in a download
_DATE = re.compile(r"^\d{4}-\d\d-\d\d(\.\d)?$")      # also the name of its folder; ".2": the second set of a day
_GAME = re.compile(r"^\d+(\.\d+)+$")
_installed = []                 # the sets downloaded since the start: MO2 has to be restarted
_folder = []                    # the folder in use, chosen once


def parse_info(data):
    """The info file's contents, or ValueError when it is not one."""
    info = json.loads(data.decode("utf-8-sig"))
    if not (isinstance(info, dict) and isinstance(info.get("date"), str) and _DATE.match(info["date"])
            and isinstance(info.get("format"), int) and isinstance(info.get("files"), dict)):
        raise ValueError("not an info file of the equipment tables")
    return info


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def _root():
    """Where downloaded sets are kept. None until MO2 has said where the data folder is."""
    return os.path.join(common.data_dir(), "tables") if common._data_dir else None


def _downloaded():
    """(date, folder) of the newest whole downloaded set this version can use, or None."""
    root = _root()
    try:
        dates = sorted((n for n in os.listdir(root) if _DATE.match(n)), reverse=True) if root else []
    except OSError:
        return None
    for date in dates:
        folder = os.path.join(root, date)
        try:
            info = parse_info(_read(os.path.join(folder, INFO)))
            if info["format"] == FORMAT and info["date"] == date and all(
                    zlib.crc32(_read(os.path.join(folder, n))) == info["files"].get(n) for n in NAMES):
                return date, folder
            common.log("tables:", date, "not used (damaged or of another version)")
        except (OSError, ValueError) as e:
            common.log("tables:", date, "not used:", e)
    return None


def bundled_date():
    try:
        return parse_info(_read(os.path.join(common.PLUGIN_DIR, INFO)))["date"]
    except (OSError, ValueError):
        return ""


def _newest():
    found = _downloaded()
    own = bundled_date()
    # of the same date, the downloaded one: it was installed again because the plugin's own is damaged
    return found if found and found[0] >= own else (own, common.PLUGIN_DIR)


def folder():
    """The folder of the tables in use. Chosen once: the tables are read at different times and must stay one set, so
    a download counts from the next start on."""
    if _folder:
        return _folder[0]
    date, path = _newest()
    if _root():         # before that the downloaded ones are not known yet
        _folder.append(path)
        common.log("tables: %s (%s)" % (date, "downloaded" if path != common.PLUGIN_DIR else "of the plugin"))
        _clean(path)
    return path


core.table_folder = folder


def _clean(used):
    """Remove the downloaded sets no longer used."""
    root = _root()
    try:
        names = os.listdir(root)
    except OSError:
        return
    for n in names:
        full = os.path.join(root, n)
        if _DATE.match(n[:-4] if n.endswith(".tmp") else n) and full != used:
            shutil.rmtree(full, ignore_errors=True)


def dates():
    """(date of the tables in use, date of those used from the next start on)."""
    used = folder()
    return (bundled_date() if used == common.PLUGIN_DIR else os.path.basename(used)), _newest()[0]


def label(info):
    """"2026-12-24 (Game Ver. 1.043)": a set's date and the game version it was made from (only shown; which set is
    newer goes by the date)."""
    game = info.get("game")
    return "%s (Game Ver. %s)" % (info["date"], game) if isinstance(game, str) and _GAME.match(game) else info["date"]


def used_label():
    try:
        return label(parse_info(_read(os.path.join(folder(), INFO))))
    except (OSError, ValueError):
        return ""


def restart_needed():
    return bool(_installed)


def install(data, info):
    """Put a downloaded zip of tables in the data folder. info: the info file read before, which the zip must match.
    Raises OSError or ValueError, with nothing changed, when it is not a whole set."""
    root = _root()
    if not root:
        raise OSError("no data folder")
    if info["format"] != FORMAT:
        raise ValueError("tables of format %s" % info["format"])
    files = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for name in [INFO] + list(NAMES):       # anything else in the zip is left out
                if z.getinfo(name).file_size > MAX_SIZE:
                    raise ValueError("%s is too large" % name)
                files[name] = z.read(name)
    except (zipfile.BadZipFile, KeyError, RuntimeError, NotImplementedError, zlib.error) as e:
        raise ValueError("bad zip of tables: %s" % e)
    if parse_info(files[INFO]) != info:
        raise ValueError("the zip is not the set of %s" % info["date"])
    for name, keys in NAMES.items():
        if zlib.crc32(files[name]) != info["files"].get(name):
            raise ValueError("%s is damaged" % name)
        table = json.loads(files[name].decode("utf-8"))
        if not isinstance(table, dict) or not table or any(not isinstance(table.get(k), dict) for k in keys):
            raise ValueError("%s is not the table expected" % name)
    target = os.path.join(root, info["date"])
    tmp = target + ".tmp"
    if os.path.isdir(tmp):
        shutil.rmtree(tmp)
    os.makedirs(tmp)
    for name, content in files.items():
        with open(os.path.join(tmp, name), "wb") as f:
            f.write(content)
    if os.path.isdir(target):
        shutil.rmtree(target)
    os.rename(tmp, target)
    _installed.append(info["date"])
