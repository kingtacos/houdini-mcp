# houdini-mcp

An MCP server and standard-library-only session bridge for working in a live **Houdini 21** session.

Inspect networks, nodes, parameters, geometry, and VEX snippets; compile-check VEX before applying; batch guarded edits into single undo steps; probe geometry statistics and cook costs; render network diagrams and viewport/COP captures; and connect to remote workstations over PCoIP or a self-hosted Cloudflare Worker relay.

## Architecture

- **Inside Houdini 21 (`houdini_session_tools/`)**: Pure Python standard library (plus Houdini's bundled PySide6 for optional UI widgets). No third-party pip packages required in Houdini's Python.
- **MCP Server (`scripts/run_server.py`)**: Runs outside Houdini in a small `.venv` (`mcp`, `Pillow`) and talks to the live Houdini bridge over localhost, a PCoIP stream transport, or an optional Cloudflare Worker relay (`relay/`).
- **Extension Seam (`houdini_session_tools/extensions.py`)**: Studio-specific pipeline integrations (shot/asset management, render farm inspection, publisher dialogs, external DCC bridges, runtime mods, and custom menus) plug in cleanly via entry points, `.runtime/extensions.json`, or `HOUDINI_SESSION_EXTENSIONS` without modifying core. See [docs/EXTENSIONS.md](docs/EXTENSIONS.md).

## Quick Start

1. **Create the MCP virtualenv** (Python 3.10+ outside Houdini):
   ```sh
   python3 scripts/setup.py
   ```
2. **Start the bridge inside Houdini 21** (open **Windows → Python Shell**):
   ```python
   import runpy
   runpy.run_path('/absolute/path/to/houdini-mcp/scripts/install_shelf.py')
   ```
   A small green indicator dot appears in the upper-left corner of each Network Editor when the bridge is active.
3. **Register the MCP server** with your MCP client:
   - **Claude Code:**
     ```sh
     claude mcp add houdini_session -- /absolute/path/.venv/bin/python /absolute/path/scripts/run_server.py
     ```
   - **Claude Desktop:**
     ```sh
     .venv/bin/python scripts/register_claude_desktop.py
     ```
   - **Codex:**
     ```sh
     codex mcp add houdini_session -- /absolute/path/.venv/bin/python /absolute/path/scripts/run_server.py
     ```

Every Houdini MCP tool accepts `connection="local"` or `connection="studio"` (remote workstation).

## Core Tools

See [docs/MCP_TOOLS.md](docs/MCP_TOOLS.md) for the complete generated tool and parameter reference. Highlights:

| Category | Tools |
| --- | --- |
| **Inspection** | `get_context`, `inspect_network`, `inspect_nodes`, `inspect_geometry`, `inspect_snippets`, `search_snippets`, `inspect_focus`, `get_diagnostics`, `probe`, `cook_cost`, `check_controls`, `rig_state` |
| **Guarded Editing** | `edit` (batched typed ops + literal `replace`, isolated VEX compile check, optional `probe` / `measure_cook` / `revert`), `check_vex`, `undo_edit`, `execute_python` (with `dry_run` and `session_undo`), `save_scene` |
| **Visualization** | `view_network`, `capture_houdini`, `view_cop`, `capture_playblast`, `capture_playblast_comparison`, `compare_frames` |
| **Docs & Assets** | `search_docs`, `read_docs`, `export_network`, `snapshot_network`, `author_subnet_asset`, `inspect_asset_definition`, `export_asset_package`, `load_asset_package`, `copy_asset_package`, `prepare_asset_publish`, `publish_asset_package` |
| **Connection** | `get_local_connection_status`, `start_local_connection`, `request_status`, `pipeline_mods` |

## Remote Transports (Optional)

- **PCoIP transport (`pcoip*.py`, `scripts/pcoip_bootstrap.py`)**: Streams requests and packed replies directly over a PCoIP session with no external network hop.
- **Cloudflare Worker relay (`relay/`, `scripts/deploy_relay.py`)**: Self-hosted Durable Object mailbox for connecting across networks when PCoIP is unavailable.

## Extensions & Studio Pipelines

To attach private studio pipeline tools without forking core, create an extension package implementing the hooks in [docs/EXTENSIONS.md](docs/EXTENSIONS.md). Set `HOUDINI_SESSION_EXTENSIONS=none` to disable all extensions.

## License

MIT — see [LICENSE](LICENSE).
