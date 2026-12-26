"""Run this once in Houdini 21's Python Shell, from your local checkout. Installs the Studio Session
Tools menu (the studio tools, Start PCoIP Relay, Stop, Start Backup Relay, Update Session Tools) and
starts the connection. The name is historical: Update Session Tools runs this file, and since
2026-10-15 it removes the old Session Tools shelf instead of building it (artist decision)."""
from pathlib import Path
import hou

root = Path(__file__).resolve().parents[1]
if hou.applicationVersion()[0] != 21:
    raise RuntimeError('Open Houdini 21 to install Session Tools')

prefix = f'import sys\nroot = {str(root)!r}\nif root not in sys.path: sys.path.insert(0, root)\n'
start_script = prefix + '''import importlib
from houdini_session_tools import bridge, self_update
bridge.stop()
importlib.reload(self_update)
update = self_update.pull(root)  # fast-forward with the Mac's own git login; refuses on local edits
for name in self_update.reload_order():
    self_update.reload_fresh(importlib.import_module("houdini_session_tools." + name))
from houdini_session_tools import bridge
info = bridge.start(root)
hou.ui.setStatusMessage(" ".join(filter(None, ["Local connection ready: Houdini " + info["houdini"] + ".",
                                               self_update.message(update)])))
'''
exec(start_script)
from houdini_session_tools.bootstrap import install
install(root)
from houdini_session_tools import extensions
extensions.install_ui(hou, root)
from houdini_session_tools.mod_loader import install_startup, load_all
install_startup(hou.expandString('$HOUDINI_USER_PREF_DIR'), root)   # mods load at every UI start
load_all(hou)
from houdini_session_tools import window_geometry
window_geometry.install(hou)             # menus follow resolution changes (PCoIP login)
print('HOUDINI_21_SESSION_TOOLS_INSTALLED')
