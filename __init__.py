# -*- coding: utf-8 -*-
# Fluffylike Mod Organizer 2 Plugin for Wilds (MO2)
# Handles Monster Hunter Wilds mods in the Fluffy Mod Manager layout (modinfo.ini options) inside MO2.
from .common import new_session, trim_log
from .installer import FluffylikeInstaller
from .refw import FluffylikeRefTool
from .tool import FluffylikeDataTool, FluffylikeDiagnose, FluffylikeTool

try:
    from .devhook import FluffylikeDevHook        # test harness: left out of the release
except ImportError:
    FluffylikeDevHook = None


def createPlugins():
    trim_log()
    new_session()
    tool = FluffylikeTool()
    plugins = [FluffylikeInstaller(), tool, FluffylikeDataTool(), FluffylikeRefTool(tool),
               FluffylikeDiagnose()]
    if FluffylikeDevHook is not None:
        plugins.append(FluffylikeDevHook(tool))
    try:
        from .mangie_mod_tools import FluffylikeMangieTool    # optional download: Mangie mod tools
        plugins.append(FluffylikeMangieTool())
    except ImportError:
        pass
    return plugins
