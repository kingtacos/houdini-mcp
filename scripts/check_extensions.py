"""Offline checks for the core extension loader (both pure-core and synthetic extension modes)."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable

PURE_CORE_SCRIPT = """
from houdini_session_tools import (
    extensions, server, operations, bridge, pcoip_agent, remote, control_check, mod_loader, capture_policy
)

tools = set(server.mcp._tool_manager._tools.keys())
assert len(tools) >= 40, f"Expected >= 40 core tools, got {len(tools)}"

ops_handlers, extra_caps = extensions.operation_handlers()
assert ops_handlers == {}, f"Expected no extension ops, got {list(ops_handlers)}"
assert extra_caps == set(), f"Expected no extra caps, got {extra_caps}"
assert extensions.agent_forwarders() == {}, "Expected no agent forwarders"
assert extensions.off_thread_handler("sample_status") is None
assert extensions.control_check_tabs() == ((), ()), f"Expected empty tabs, got {extensions.control_check_tabs()}"
assert mod_loader.available() == [], f"Expected no mods in pure core, got {mod_loader.available()}"
assert not capture_policy.is_still("sample_capture")
extensions.check_code_guards("sample_forbidden_call()")
print(f"PASS pure core: {len(tools)} MCP tools, 0 extensions loaded")
"""

SYNTHETIC_EXT_INIT = """
def register_mcp(mcp, runtime):
    @mcp.tool(annotations=runtime.READ)
    def sample_ext_ping(*, connection: runtime.Connection) -> dict:
        return runtime.call(connection, "sample_ext_ping")

def register_operations(registry):
    def sample_ext_ping(self):
        return {"ok": True}
    def guard(code):
        if "sample_forbidden_call" in code:
            raise PermissionError("blocked by extension")
    registry.register("sample_ext_ping", sample_ext_ping, capabilities=("sample_ext",))
    registry.register_code_guard(guard)

def register_agent_forwarders(registry):
    registry.register_prefix("sample_", lambda *a, **kw: {"ok": True})
    registry.register_off_thread("sample_status", lambda *a, **kw: {"ok": True})
    registry.register_still_method("sample_capture")

def register_control_check(registry):
    registry.set_pipeline_tabs(("controls", "pipeline_a"), ("pipeline_a",))
"""

SYNTHETIC_EXT_CHECK = """
from houdini_session_tools import extensions, server, capture_policy

tools = set(server.mcp._tool_manager._tools.keys())
assert "sample_ext_ping" in tools, "Synthetic extension MCP tool did not register"

ops_handlers, extra_caps = extensions.operation_handlers()
assert "sample_ext_ping" in ops_handlers
assert "sample_ext" in extra_caps
assert extensions.forwarder_for("sample_cmd") is not None
assert extensions.off_thread_handler("sample_status") is not None
pipeline_tabs, converter_tabs = extensions.control_check_tabs()
assert "controls" in pipeline_tabs and "pipeline_a" in pipeline_tabs
assert "pipeline_a" in converter_tabs
assert capture_policy.is_still("sample_capture")

try:
    extensions.check_code_guards("sample_forbidden_call()")
    raise AssertionError("Expected code guard to raise PermissionError")
except PermissionError:
    pass

print(f"PASS synthetic extension: {len(tools)} MCP tools, all hooks verified")
"""


def run_snippet(label: str, code: str, env_overrides: dict[str, str]):
    env = dict(os.environ)
    env.update(env_overrides)
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.run([PYTHON, "-c", code], env=env, capture_output=True, text=True)
    if proc.returncode != 0:
        print(f"FAIL {label}:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}", file=sys.stderr)
        sys.exit(proc.returncode)
    print(proc.stdout.strip())


def main():
    run_snippet("pure core", PURE_CORE_SCRIPT, {"HOUDINI_SESSION_EXTENSIONS": "none"})
    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp) / "sample_ext"
        pkg.mkdir()
        (pkg / "__init__.py").write_text(SYNTHETIC_EXT_INIT)
        run_snippet("synthetic extension", SYNTHETIC_EXT_CHECK, {"HOUDINI_SESSION_EXTENSIONS": str(pkg)})


if __name__ == "__main__":
    main()
