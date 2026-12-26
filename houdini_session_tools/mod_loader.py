"""Pipeline mods: change studio pipeline behaviour at runtime without editing pipeline files.

Each module in houdini_session_tools/mods/ is one mod: NAME, DESCRIPTION and apply(hou),
which wraps pipeline functions with wrap() below (and may define remove(hou) for other hooks,
such as scene event callbacks) and raises Skip when the pipeline code it
targets is missing or has changed shape (a pipeline update), so a stale mod switches itself
off instead of breaking the pipeline. Nothing on disk outside this checkout changes; the
wrappers live only in the running Houdini.

Loading: a marked block in $HOUDINI_USER_PREF_DIR/python3.11libs/uiready.py (Houdini runs every
uiready.py on its path, so the studio's own are untouched) calls load_all() when the UI is
ready; the installer (and so Update Session Tools) calls it too. load_all() is
idempotent: re-applying a mod replaces its earlier wrapper. Mods listed in
.runtime/mods.json {"disabled": [...]} are left off. The outcome of the last load is kept in
memory for status().
"""
import importlib
import json
import pkgutil
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARK = '__session_tools_mod__'
UIREADY_BEGIN = '# BEGIN HOUDINI SESSION TOOLS MODS'
UIREADY_END = '# END HOUDINI SESSION TOOLS MODS'
_state = globals().get('_state', {'mods': {}})


class Skip(Exception):
    """The mod's target is not in this pipeline (or changed); leave it off."""


def wrap(owner, attribute, make_wrapper, mod_name):
    """Replace owner.attribute with make_wrapper(original). Re-wrapping by the same mod starts
    from the pipeline's original, so reloading a mod never stacks wrappers."""
    current = getattr(owner, attribute, None)
    if current is None:
        raise Skip('%s.%s not found' % (getattr(owner, '__name__', owner), attribute))
    original = current
    while getattr(original, MARK, None) is not None:
        original = original.__wrapped__
    wrapper = make_wrapper(original)
    wrapper.__wrapped__ = original
    setattr(wrapper, MARK, mod_name)
    setattr(owner, attribute, wrapper)
    record = _state.setdefault('wraps', {}).setdefault(mod_name, [])
    if not any(o is owner and a == attribute for o, a in record):
        record.append((owner, attribute))
    return wrapper


def unwrap(owner, attribute):
    """Put the pipeline's original back (used by remove())."""
    current = getattr(owner, attribute, None)
    original = current
    while getattr(original, MARK, None) is not None:
        original = original.__wrapped__
    if original is not current:
        setattr(owner, attribute, original)


def disabled(root=ROOT):
    path = Path(root) / '.runtime' / 'mods.json'
    try:
        return set(json.loads(path.read_text()).get('disabled', []))
    except (OSError, ValueError):
        return set()


def _mod_modules():
    """Return {mod_name: full_module_path} across core mods and registered extension mod packages."""
    from . import extensions, mods
    found = {}
    packages = [('houdini_session_tools.mods', mods)]
    for pkg_name in extensions.mod_packages():
        try:
            packages.append((pkg_name, importlib.import_module(pkg_name)))
        except Exception:
            continue
    for pkg_name, pkg in packages:
        for info in pkgutil.iter_modules(getattr(pkg, '__path__', [])):
            if not info.name.startswith('_'):
                found[info.name] = pkg_name + '.' + info.name
    return found


def available():
    return sorted(_mod_modules())


def load_all(hou_module=None, root=ROOT):
    """Apply every enabled mod; never raises (a failing mod is reported, not fatal)."""
    if hou_module is None:
        import hou as hou_module
    off = disabled(root)
    results = {}
    for name, full_name in sorted(_mod_modules().items()):
        # Start from the pipeline's originals: a new version of a mod may wrap different targets.
        for owner, attribute in _state.get('wraps', {}).pop(full_name, []):
            unwrap(owner, attribute)
        if name in off:
            results[name] = {'state': 'disabled'}
            continue
        try:
            module = importlib.reload(importlib.import_module(full_name))
            detail = module.apply(hou_module)
            results[name] = {'state': 'on', 'description': module.DESCRIPTION, 'detail': detail}
        except Skip as reason:
            results[name] = {'state': 'skipped', 'reason': str(reason)}
        except Exception as error:
            results[name] = {'state': 'failed', 'error': '%s: %s' % (type(error).__name__, error),
                             'traceback': traceback.format_exc(limit=4)}
    _state['mods'] = results
    return results


def status():
    return {'mods': _state['mods'], 'available': available(), 'disabled': sorted(disabled())}


def install_startup(prefs, root=ROOT):
    """Add (or refresh) one marked block in the artist's uiready.py; keeps everything else."""
    hook = Path(prefs) / 'python3.11libs' / 'uiready.py'
    source = hook.read_text() if hook.exists() else ''
    if UIREADY_BEGIN in source:
        first = source.index(UIREADY_BEGIN)
        last = source.index(UIREADY_END, first) + len(UIREADY_END)
        source = source[:first].rstrip('\n') + source[last:]
    block = f'''{UIREADY_BEGIN}
try:
    import sys
    if {str(root)!r} not in sys.path:
        sys.path.insert(0, {str(root)!r})
    from houdini_session_tools.mod_loader import load_all
    load_all()
except Exception as error:
    print("Session Tools mods not loaded:", error)
try:
    from houdini_session_tools import window_geometry
    window_geometry.install()
except Exception as error:
    print("Session Tools window geometry watch not started:", error)
{UIREADY_END}
'''
    text = (source.rstrip() + '\n\n' if source.strip() else '') + block
    if text != (hook.read_text() if hook.exists() else None):
        hook.parent.mkdir(parents=True, exist_ok=True)
        temporary = hook.with_suffix('.py.session_tools_new')
        temporary.write_text(text)
        temporary.replace(hook)
    return str(hook)


def set_enabled(names_on=(), names_off=(), root=ROOT, hou_module=None):
    """Turn mods on/off by module name (kept in .runtime/mods.json), then reload all mods.
    A mod turned off gets the pipeline's original functions back straight away."""
    names = set(available())
    unknown = sorted((set(names_on) | set(names_off)) - names)
    if unknown:
        raise ValueError('Unknown mods: %s (available: %s)' % (', '.join(unknown), ', '.join(sorted(names))))
    off = (disabled(root) | set(names_off)) - set(names_on)
    path = Path(root) / '.runtime' / 'mods.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'disabled': sorted(off)}, indent=2))
    if hou_module is None:
        import hou as hou_module
    for name in names_off:
        for owner, attribute in _state.get('wraps', {}).pop('houdini_session_tools.mods.' + name, []):
            unwrap(owner, attribute)
        module = importlib.import_module('houdini_session_tools.mods.' + name)
        if hasattr(module, 'remove'):          # callbacks and other hooks besides wraps
            module.remove(hou_module)
    load_all(hou_module, root)
    return status()
