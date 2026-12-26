"""Keep the Mac checkout current without credentials passing through anyone.

Changes are committed and pushed from elsewhere; the Mac copy that local Houdini runs
fast-forwards itself with the Mac's own git login. It never merges, never touches local
edits (it refuses instead) and never prompts. Studio installs are release archives, not
git checkouts, so they are skipped. Standard library only.
"""
import os
import subprocess
import sys
from pathlib import Path

# Reload order for a running Houdini: dependencies before dependents, transport last.
# Only an ordering hint: reload_order() also includes every other loaded package module,
# so a new module can never be left stale because nobody added it here (F70).
KNOWN_ORDER = (
    "errors", "extensions", "artist_context", "timing", "network_boxes", "geometry_stats", "controls", "inspection",
    "documentation", "sampling", "compact", "scene_save", "snippets", "shape_comparison",
    "comparison", "capture", "window_capture", "nodegraph_capture", "playblast", "edit_nodes", "replacement",
    "rig", "rig_delta", "iteration", "publishing", "mac_publishing", "asset_format", "assets", "endpoint_state",
    "asset_transfer", "asset_publishing", "parameter_values", "vex_check", "revisions", "callbacks",
    "interface_state", "cook_report", "probe", "control_check", "rig_state")
TRANSPORT = ("operations", "connection_indicator", "bridge", "relay", "remote",
             "pcoip_protocol", "pcoip_agent")


def reload_order():
    """Loaded package modules to reload: known order, then any others, then transport."""
    package = __name__.rsplit(".", 1)[0]
    loaded = {name[len(package) + 1:] for name in sys.modules
              if name.startswith(package + ".") and name.count(".") == package.count(".") + 1}
    loaded.discard("self_update")
    loaded.discard("server")  # the MCP process, never inside Houdini
    ordered = [name for name in KNOWN_ORDER if name in loaded]
    ordered += sorted(loaded - set(KNOWN_ORDER) - set(TRANSPORT))
    # Transport is always reloaded so the bridge restarts on current code.
    return tuple(ordered) + TRANSPORT


def reload_fresh(module):
    """importlib.reload, minus what the new code no longer defines: reload re-runs the module in its old
    namespace, so a function or class removed from the source would stay callable (2026-10-29: a menu read
    before an update half-ran a retired studio_menu callback; it now fails to import until Houdini restarts).
    The module's own functions and classes are dropped first; its data (run state, open dialogs, the mods'
    wraps, kept with globals().get) stays."""
    import importlib
    import inspect
    for name, value in list(vars(module).items()):
        if (inspect.isfunction(value) or inspect.isclass(value)) and getattr(value, '__module__', None) == module.__name__:
            delattr(module, name)
    return importlib.reload(module)


# Installed shelves iterate RELOAD_ORDER right after reloading this module.
RELOAD_ORDER = reload_order()

def _git(root, *args, timeout=20):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="echo")
    result = subprocess.run(["git", "-C", str(root)] + list(args), capture_output=True, text=True,
                            timeout=timeout, env=env)
    return result.returncode, result.stdout.strip(), result.stderr.strip()


def pull(root, timeout=20):
    """Fast-forward the checkout from its upstream. Returns a short report; never raises."""
    root = Path(root)
    if sys.platform != "darwin" or not (root / ".git").exists():
        return {"pulled": False, "reason": "not a Mac git checkout"}
    try:
        code, before, _ = _git(root, "rev-parse", "--short", "HEAD")
        code, changes, _ = _git(root, "status", "--porcelain", "--untracked-files=no")
        if changes:
            return {"pulled": False, "reason": "local changes; commit or discard them first", "head": before}
        code, _, error = _git(root, "pull", "--ff-only", "--quiet", timeout=timeout)
        if code:
            return {"pulled": False, "reason": (error.splitlines() or ["git pull failed"])[-1][:200], "head": before}
        _, after, _ = _git(root, "rev-parse", "--short", "HEAD")
        return {"pulled": after != before, "head": after, "previous": before}
    except (OSError, subprocess.SubprocessError) as error:
        return {"pulled": False, "reason": str(error)[:200]}


def message(report):
    if report.get("pulled"):
        return "Session Tools updated to " + report["head"]
    if report.get("reason") and report["reason"] != "not a Mac git checkout":
        return "Session Tools not updated: " + report["reason"]
    return ""
