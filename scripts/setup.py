"""Create the external MCP environment and print its Codex and Claude registration commands."""
import subprocess
import sys
import venv
from pathlib import Path

root = Path(__file__).resolve().parents[1]
environment = root / '.venv'
venv.EnvBuilder(with_pip=True).create(environment)
python = environment / ('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')
subprocess.run([str(python), '-m', 'pip', 'install', '-e', str(root)], check=True)
print('\nRegister in Codex:')
print(f'codex mcp add houdini_session -- "{python}" "{root / "scripts/run_server.py"}"')
print('\nRegister in the Claude desktop app (one server serves local and studio):')
print(f'"{python}" "{root / "scripts/register_claude_desktop.py"}"')
print('\nRegister in Claude Code:')
print(f'claude mcp add houdini_session -- "{python}" "{root / "scripts/run_server.py"}"')
print('\nThen run scripts/install_shelf.py inside Houdini 21. No Python packages need installing inside Houdini.')
