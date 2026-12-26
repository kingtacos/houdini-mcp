"""Pipeline mods, one per module; loaded by houdini_session_tools.mod_loader (see its docstring).

A mod defines NAME, DESCRIPTION and apply(hou) -> short detail, wraps pipeline functions only
through mod_loader.wrap(), and raises mod_loader.Skip when what it targets is not there.
Add a mod: a new module here, an offline check in scripts/check_mods.py, a README line.
"""
