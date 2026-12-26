# Writing Extensions for Houdini Session Tools

Houdini Session Tools keeps the core repository generic and standard-library-only inside Houdini 21. Studio-specific integrations (pipeline shot/asset browsers, render farm inspection, publisher dialogs, external DCC bridges, runtime pipeline mods, and custom Houdini menus) live in separate extension packages discovered at runtime by `houdini_session_tools.extensions`.

## Discovery Order

Extensions are discovered (and deduplicated) in this order:

1. **`HOUDINI_SESSION_EXTENSIONS` environment variable** — `os.pathsep`-separated directory paths or dotted Python module names. Set to `none`, `0`, `off`, or `false` to disable all extensions and run pure core.
2. **Local `.runtime/extensions.json`** (gitignored) — a JSON array of local extension repository/package paths (e.g. `["/path/to/my-studio-extension"]`), so private extensions load automatically in both the MCP server and Houdini's embedded Python without needing pip inside Houdini.
3. **Sibling `studio_extension/` directory** — if a `studio_extension/<pkg>/__init__.py` directory exists next to `houdini_session_tools/`, it is loaded automatically for local monorepo development.
4. **Python entry points** — any installed package declaring an entry point in the `houdini_session_tools.extensions` group:

```toml
[project.entry-points."houdini_session_tools.extensions"]
my_studio = "my_studio_extension"
```

## Extension Hooks

An extension package's `__init__.py` may define any subset of the following optional functions:

| Hook | Runs in | Purpose |
| --- | --- | --- |
| `register_mcp(mcp, runtime)` | MCP server | Register additional `@mcp.tool(...)` functions using `runtime.call`, `runtime.bridge_call`, `runtime.Connection`, `runtime.READ`, `runtime.WRITE`. |
| `register_operations(registry)` | Houdini | Register HOM operation handlers (`registry.register_many(handlers, capabilities=...)`) and `execute_python` code guards (`registry.register_code_guard(fn)`). |
| `register_agent_forwarders(registry)` | Bridge / remote agent | Register non-UI-thread prefix forwarders (`registry.register_prefix("ext_", dispatcher)`), off-thread read handlers (`registry.register_off_thread("my_status", fn)`), and still-capture policy methods (`registry.register_still_method(...)`). |
| `register_mods(registry)` | Houdini | Register a dotted package containing runtime pipeline mods (`registry.register_package("my_ext.mods")`). |
| `register_control_check(registry)` | Houdini | Declare pipeline-owned tab names for `check_controls` (`registry.set_pipeline_tabs(pipeline_tabs, converter_tabs)`). |
| `register_ui(hou, root)` | Houdini | Install custom menus or shelf items when `scripts/install_shelf.py` runs. |

## Minimal Example

```python
# my_studio_extension/__init__.py
def register_mcp(mcp, runtime):
    @mcp.tool(annotations=runtime.READ)
    def studio_ping(*, connection: runtime.Connection) -> dict:
        return runtime.call(connection, "studio_ping")

def register_operations(registry):
    def studio_ping(self):
        return {"ok": True, "hip": self.hou.hipFile.basename()}
    registry.register("studio_ping", studio_ping, capabilities=("my_studio",))
```

Run pure core at any time to verify zero extension leakage:

```sh
HOUDINI_SESSION_EXTENSIONS=none .venv/bin/python scripts/run_server.py
```
