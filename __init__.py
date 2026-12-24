# -*- coding: utf-8 -*-
# Fluffylike Mod Organizer 2 Plugin for Wilds (MO2)
# Handles Monster Hunter Wilds mods in the Fluffy Mod Manager layout (modinfo.ini options) inside MO2.
from .common import trim_log
from .installer import FluffylikeInstaller
from .refw import FluffylikeRefTool
from .tables_ui import FluffylikeTablesTool
from .tool import FluffylikeDataTool, FluffylikeDiagnose, FluffylikeTool

try:
    from .devhook import FluffylikeDevHook        # test harness: left out of the release
except ImportError:
    FluffylikeDevHook = None


def createPlugins():
    trim_log()
    tool = FluffylikeTool()
    plugins = [FluffylikeInstaller(), tool, FluffylikeDataTool(), FluffylikeRefTool(tool), FluffylikeTablesTool(),
               FluffylikeDiagnose()]
    if FluffylikeDevHook is not None:
        plugins.append(FluffylikeDevHook(tool))
    try:
        from .mangie_mod_tools import FluffylikeMangieTool    # optional download: Mangie mod tools
        plugins.append(FluffylikeMangieTool())
    except ImportError:
        pass
    return plugins
