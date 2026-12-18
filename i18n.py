# -*- coding: utf-8 -*-
"""User-visible text in other languages.

Source strings are English and written in the code as tr("text"). The translations are JSON files in the lang
folder next to this file, one per language (lang/ko.json, lang/ja.json ...), mapping each English source to its
translation. lang/en.json holds the sources themselves and is the template for a new language: copy it, keep the
keys and translate the values. A string missing from a file, or left empty, shows in English.

The language follows the "language" setting of the Fluffylike plugin: "auto" follows the language MO2 runs in
(then the system language); any other value is the name of a file in the lang folder, such as ko or zh_CN.
"""
import json
import os

from PyQt6 import QtCore

from .common import MASTER_NAME, mo2_ini

SETTING_KEY = "language"
LANG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lang")
SOURCE = "en"           # language of the source strings in the code

_organizer = None
_lang = None
_tables = {}            # language code -> {source: translation}


def init(organizer):
    """Remember the organizer and re-detect the language when the setting changes."""
    global _organizer, _lang
    first = _organizer is None
    _organizer = organizer
    _lang = None
    from . import core
    core.language_hook = language        # modinfo.ini of the user's language is decoded first
    if first:
        try:
            organizer.onPluginSettingChanged(_on_setting_changed)
        except Exception:
            pass


def _on_setting_changed(plugin, key, _old, _new):
    global _lang
    if plugin == MASTER_NAME and key == SETTING_KEY:
        _lang = None


def available():
    """Language codes that have a file in the lang folder."""
    try:
        return sorted(f[:-5] for f in os.listdir(LANG_DIR) if f.lower().endswith(".json"))
    except OSError:
        return []


def _match(code):
    """The available language for a code such as 'ko', 'ko_KR' or 'zh-CN': the exact file, else the part before
    '_'. None if there is no file for it."""
    code = (code or "").strip().replace("-", "_")
    if not code:
        return None
    files = dict((c.lower(), c) for c in available())
    for c in (code.lower(), code.split("_")[0].lower()):
        if c in files:
            return files[c]
    return None


def _load(code):
    """{source: translation} of one language file. Empty translations are left out. {} if it cannot be read."""
    if code not in _tables:
        table = {}
        try:
            with open(os.path.join(LANG_DIR, code + ".json"), encoding="utf-8-sig") as f:
                data = json.load(f)
            if isinstance(data, dict):
                table = dict((k, v) for k, v in data.items() if isinstance(k, str) and isinstance(v, str) and v)
        except (OSError, ValueError):
            table = {}
        _tables[code] = table
    return _tables[code]


def _mo2_language():
    """Language code MO2 runs in, such as 'ko' or 'en_US'. Falls back to the system language."""
    try:
        ini = mo2_ini(_organizer)
        if ini:
            v = QtCore.QSettings(ini, QtCore.QSettings.Format.IniFormat).value("Settings/language")
            if v:
                return str(v)
    except Exception:
        pass
    return QtCore.QLocale.system().name()


def language():
    """Code of the language in use: a file name in the lang folder, or the source language."""
    global _lang
    if _lang is not None:
        return _lang
    choice = ""
    if _organizer is not None:
        try:
            choice = str(_organizer.pluginSetting(MASTER_NAME, SETTING_KEY) or "").strip()
        except Exception:
            choice = ""
    lang = None
    if choice and choice.lower() != "auto":
        lang = _match(choice)
    if lang is None:
        lang = _match(_mo2_language()) or SOURCE
    if _organizer is not None:
        _lang = lang
    return lang


def tr(text):
    return _load(language()).get(text, text)
