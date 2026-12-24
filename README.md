# Fluffylike

A Mod Organizer 2 plugin for Monster Hunter Wilds. It installs Wilds mods in MO2, including mods made for Fluffy Mod Manager: pick options in an option window with images when you install, and change them any time later. Mod paks, REFramework and mod settings are handled for you, so your mods just work under MO2.

- Nexus Mods: https://www.nexusmods.com/monsterhunterwilds/mods/5639 (downloads, full description, bug reports)

## Features

- Installs any Wilds mod: Fluffy-style mods with an option window (images and descriptions), plain mods as they are
- Change the options of an installed mod at any time, from the Preview tab or the right-click menu
- Shows which armor, weapons and hairstyles a mod changes, with names from the game, and alerts you when two enabled mods change the same one
- Move a mod to another armor, weapon or hairstyle: the files are renumbered and the paths inside them fixed, and it can be undone
- Mods with .pak files work like any other mod: turn them on and off in MO2. No renaming them into patch numbers, nothing copied into the game folder
- Settings and presets of REFramework script mods work under MO2, kept in their own folder instead of MO2's Overwrite folder
- Installs and updates REFramework from the Tools menu, and sets up MO2 so it loads
- Warns you about common problems, such as numbered pak names or too many paks, and fixes what it can

## Requirements

- [Mod Organizer 2](https://github.com/Modorganizer2/modorganizer/releases) (tested on 2.5.2)
- [Wilds Mod Organizer 2 Support](https://www.nexusmods.com/monsterhunterwilds/mods/993)
- REFramework nightly 01421 or later (Fluffylike can install it for you)

## Installation

1. Close MO2.
2. Copy this `fluffylike_wilds` folder into the `plugins` folder inside your MO2 folder (where ModOrganizer.exe is), so that you have `(your MO2 folder)\plugins\fluffylike_wilds\__init__.py`. It is an MO2 plugin, not a mod.
3. Start MO2, then open **Tools** > **Fluffylike: REFramework and equipment list update** and press **Install** under REFramework.
4. Close and reopen MO2 once, so that REFramework loads with the game.

See the Nexus page for how to use it and for details.

## Languages

All 15 of the game's languages (`lang\*.json`). Languages other than English and Korean are machine translations: corrections are welcome. To add a language, copy `lang\en.json`, translate it and send it to me. I will add it.

The plugin follows MO2's language (or the system language). To change it:

1. In MO2, open Settings (the wrench button on the toolbar).
2. Go to the Plugins tab and pick Fluffylike.
3. Double-click the value of `language` (the plugin's text) or `equip_names_language` (armor and weapon names) and type a code from the table, or `auto`.
4. Windows opened after the change use it. The tab title and menu names change after MO2 restarts.

`equip_names_language` is `auto` by default: names follow the plugin's language. Set it to `en`, for example, to see the English armor names that most mod pages use. Arabic, Thai and Latin American Spanish are not MO2 languages, so `auto` never picks them: type their code.

| Code | Language |
|---|---|
| `en` | English |
| `ko` | Korean |
| `ja` | Japanese |
| `zh_CN` | Simplified Chinese |
| `zh_TW` | Traditional Chinese |
| `fr` | French |
| `it` | Italian |
| `de` | German |
| `es` | Spanish (Spain) |
| `es_419` | Spanish (Latin America) |
| `ru` | Russian |
| `pl` | Polish |
| `pt_BR` | Portuguese (Brazil) |
| `ar` | Arabic |
| `th` | Thai |

## Credits

- FluffyQuack, for Fluffy Mod Manager and its mod format
- praydog, for REFramework
- The Mod Organizer 2 team
- AbyssDragonModding, for Wilds Mod Organizer 2 Support

## License

All rights reserved. You may use the plugin and read the source, but do not re-upload it or share changed versions without permission. See [LICENSE](LICENSE).
