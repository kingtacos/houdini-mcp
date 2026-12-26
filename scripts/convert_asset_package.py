"""Mac-only compatibility experiment. Run using installed Houdini hython.

Usage: hython convert_asset_package.py PACKAGE MANIFEST_SHA NEW_PACKAGE
No source overwrite, executable patch, upload, or studio request.
"""
import json
import sys
from pathlib import Path
import hou
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools.assets import convert_package
from houdini_session_tools.operations import Operations

if __name__ == '__main__':
    if sys.platform != 'darwin':
        raise RuntimeError('Run compatibility experiments on the Mac')
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    print(json.dumps(convert_package(Operations(hou, Path(__file__).resolve().parents[1]),
                                     sys.argv[1], sys.argv[2], sys.argv[3]), indent=2))
