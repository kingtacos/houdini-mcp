# houdini-mcp — Repository Guidelines

Target **Houdini 21**. Keep all code that runs inside Houdini (`houdini_session_tools/` except `server.py`) **standard-library-only** (GUI widgets may use Houdini's bundled PySide6). Install the MCP SDK (`mcp`, `Pillow`) only in the external `.venv`.

## Public Core vs. Private Extensions

- This repository is **public**. Never add studio-specific pipeline code, show/asset names, internal paths, credentials, or private studio tooling here.
- Studio-specific integrations belong in a separate extension package using the hooks in `houdini_session_tools/extensions.py` (see [docs/EXTENSIONS.md](docs/EXTENSIONS.md)).
- Verify pure-core isolation after any change:
  ```sh
  .venv/bin/python scripts/check_extensions.py
  HOUDINI_SESSION_EXTENSIONS=none .venv/bin/python scripts/tool_docs.py --check
  ```
- Regenerate [docs/MCP_TOOLS.md](docs/MCP_TOOLS.md) with `HOUDINI_SESSION_EXTENSIONS=none .venv/bin/python scripts/tool_docs.py` whenever MCP tool signatures or docstrings change.
