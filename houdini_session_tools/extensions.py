"""Lightweight, standard-library-only extension loader for Houdini Session Tools.

Allows studio-specific pipeline integrations (MCP tools, HOM operations, non-UI-thread
agent forwarders, runtime mods, UI menus, and control-check rules) to live in a separate
private package while keeping the core repository generic and dependency-free inside Houdini.

Discovery order (deduplicated):
1. ``HOUDINI_SESSION_EXTENSIONS`` environment variable (os.pathsep-separated directory paths
   or dotted Python module names). Set to ``none`` / ``0`` / ``off`` to disable all extensions.
2. Optional local config ``.runtime/extensions.json`` (a JSON list of directory paths or
   dotted module names; gitignored so local private extensions work inside Houdini without pip).
3. In-repo sibling ``studio_extension/`` directory (if present alongside ``houdini_session_tools/``).
4. Installed Python entry points in the ``houdini_session_tools.extensions`` group.
"""
from __future__ import annotations

import importlib
import importlib.metadata
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRY_POINT_GROUP = "houdini_session_tools.extensions"

_loaded_modules = None
_agent_forwarders: dict[str, object] = {}
_off_thread_handlers: dict[str, object] = {}
_operation_handlers: dict[str, object] = {}
_extra_capabilities: set[str] = set()
_code_guards: list[object] = []
_mod_packages: list[str] = []
_still_methods: set[str] = set()
_pipeline_tabs: tuple[str, ...] = ()
_converter_tabs: tuple[str, ...] = ()
_hooks_applied: set[str] = set()


def _disabled() -> bool:
    raw = os.environ.get("HOUDINI_SESSION_EXTENSIONS", "").strip().lower()
    return raw in ("0", "none", "off", "false")


def _candidate_specs() -> list[tuple[str, Path | None]]:
    """Return list of (module_name, optional_sys_path_dir) candidates."""
    if _disabled():
        return []
    specs: list[tuple[str, Path | None]] = []
    seen: set[str] = set()

    def add(module_name: str, extra_dir: Path | None = None):
        if module_name and module_name not in seen:
            seen.add(module_name)
            specs.append((module_name, extra_dir))

    def add_entry(entry: str):
        entry = entry.strip()
        if not entry:
            return
        path = Path(entry).expanduser()
        if path.is_dir():
            if (path / "__init__.py").exists():
                add(path.name, path.parent)
            else:
                for child in sorted(path.iterdir()):
                    if child.is_dir() and (child / "__init__.py").exists():
                        add(child.name, path)
        else:
            add(entry)

    env_val = os.environ.get("HOUDINI_SESSION_EXTENSIONS", "").strip()
    if env_val:
        for entry in env_val.split(os.pathsep):
            add_entry(entry)

    # Optional gitignored local config (.runtime/extensions.json) for sibling/private extensions.
    local_cfg = ROOT / ".runtime" / "extensions.json"
    if local_cfg.is_file():
        try:
            configured = json.loads(local_cfg.read_text())
            if isinstance(configured, list):
                for entry in configured:
                    if isinstance(entry, str):
                        add_entry(entry)
        except Exception:
            pass

    # Local dev / monorepo checkout convenience: auto-discover studio_extension/ if present.
    local_ext = ROOT / "studio_extension"
    if local_ext.is_dir():
        for child in sorted(local_ext.iterdir()):
            if child.is_dir() and (child / "__init__.py").exists():
                add(child.name, local_ext)

    # Installed entry points (e.g. `pip install -e ../houdini-session-tools-studio`).
    try:
        eps = importlib.metadata.entry_points(group=ENTRY_POINT_GROUP)
        for ep in eps:
            add(ep.value.split(":", 1)[0])
    except Exception:
        pass

    return specs


def discover() -> list[object]:
    """Import and return all discovered extension modules (cached)."""
    global _loaded_modules
    if _loaded_modules is not None:
        return list(_loaded_modules)
    modules: list[object] = []
    for mod_name, extra_dir in _candidate_specs():
        if extra_dir is not None:
            dir_str = str(extra_dir.resolve())
            if dir_str not in sys.path:
                sys.path.insert(0, dir_str)
        try:
            modules.append(importlib.import_module(mod_name))
        except Exception as exc:
            print(f"[houdini_session_tools] Extension {mod_name!r} failed to load: {exc}", file=sys.stderr)
    _loaded_modules = modules
    return list(modules)


def reset_cache():
    """Reset discovery cache (mainly for tests)."""
    global _loaded_modules, _pipeline_tabs, _converter_tabs
    _loaded_modules = None
    _agent_forwarders.clear()
    _off_thread_handlers.clear()
    _operation_handlers.clear()
    _extra_capabilities.clear()
    _code_guards.clear()
    _mod_packages.clear()
    _still_methods.clear()
    _pipeline_tabs = ()
    _converter_tabs = ()
    _hooks_applied.clear()


class OperationsRegistry:
    def register(self, name: str, handler, *, capabilities: tuple[str, ...] = ()):
        _operation_handlers[name] = handler
        _extra_capabilities.update(capabilities)

    def register_many(self, mapping: dict, *, capabilities: tuple[str, ...] = ()):
        _operation_handlers.update(mapping)
        _extra_capabilities.update(capabilities)

    def register_code_guard(self, guard):
        """Register a callable(code: str) that raises ValueError to refuse disallowed execute_python code."""
        if guard not in _code_guards:
            _code_guards.append(guard)


class AgentForwarderRegistry:
    def register_prefix(self, prefix: str, dispatcher):
        _agent_forwarders[prefix] = dispatcher

    def register_off_thread(self, method: str, handler):
        """Register a read-only handler answered directly on the bridge/agent thread without touching Houdini's UI."""
        _off_thread_handlers[method] = handler

    def register_still_method(self, method: str):
        """Register a still-capture method governed by the remote capture policy."""
        _still_methods.add(method)


class ModRegistry:
    def register_package(self, package_name: str):
        if package_name not in _mod_packages:
            _mod_packages.append(package_name)


class ControlCheckRegistry:
    def set_pipeline_tabs(self, pipeline_tabs: tuple[str, ...], converter_tabs: tuple[str, ...] = ()):
        global _pipeline_tabs, _converter_tabs
        _pipeline_tabs = tuple(dict.fromkeys((*_pipeline_tabs, *(t.lower() for t in pipeline_tabs))))
        _converter_tabs = tuple(dict.fromkeys((*_converter_tabs, *(t.lower() for t in converter_tabs))))


def apply_mcp(mcp, runtime):
    """Run register_mcp(mcp, runtime) on every discovered extension."""
    if "mcp" in _hooks_applied:
        return
    _hooks_applied.add("mcp")
    for mod in discover():
        fn = getattr(mod, "register_mcp", None)
        if callable(fn):
            fn(mcp, runtime)


def operation_handlers() -> tuple[dict[str, object], set[str]]:
    """Return (handlers, extra_capabilities) from all discovered extensions."""
    if "operations" not in _hooks_applied:
        _hooks_applied.add("operations")
        reg = OperationsRegistry()
        for mod in discover():
            fn = getattr(mod, "register_operations", None)
            if callable(fn):
                fn(reg)
    return _operation_handlers, _extra_capabilities


def check_code_guards(code: str):
    """Run all extension-registered execute_python code guards."""
    operation_handlers()
    for guard in _code_guards:
        guard(code)


def agent_forwarders() -> dict[str, object]:
    """Return {method_prefix: dispatcher} registered for non-UI-thread forwarding."""
    if "agent_forwarders" not in _hooks_applied:
        _hooks_applied.add("agent_forwarders")
        reg = AgentForwarderRegistry()
        for mod in discover():
            fn = getattr(mod, "register_agent_forwarders", None)
            if callable(fn):
                fn(reg)
    return _agent_forwarders


def off_thread_handler(method: str):
    """Return an extension off-UI-thread handler for `method`, or None."""
    agent_forwarders()
    return _off_thread_handlers.get(method)


def forwarder_for(method: str):
    """Return an extension prefix dispatcher for `method`, or None."""
    if not isinstance(method, str):
        return None
    for prefix, dispatcher in agent_forwarders().items():
        if method.startswith(prefix):
            return dispatcher
    return None


def still_methods() -> set[str]:
    """Return extra still-capture method names registered by extensions."""
    agent_forwarders()
    return set(_still_methods)


def mod_packages() -> list[str]:
    """Return extra dotted package names containing runtime mods."""
    if "mods" not in _hooks_applied:
        _hooks_applied.add("mods")
        reg = ModRegistry()
        for mod in discover():
            fn = getattr(mod, "register_mods", None)
            if callable(fn):
                fn(reg)
    return list(_mod_packages)


def control_check_tabs() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return (pipeline_tabs, converter_tabs) registered by extensions (empty in pure core)."""
    if "control_check" not in _hooks_applied:
        _hooks_applied.add("control_check")
        reg = ControlCheckRegistry()
        for mod in discover():
            fn = getattr(mod, "register_control_check", None)
            if callable(fn):
                fn(reg)
    return _pipeline_tabs, _converter_tabs


def install_ui(hou, root):
    """Invoke register_ui(hou, root) on every discovered extension."""
    results = {}
    for mod in discover():
        fn = getattr(mod, "register_ui", None)
        if callable(fn):
            results[mod.__name__] = fn(hou, root)
    return results
