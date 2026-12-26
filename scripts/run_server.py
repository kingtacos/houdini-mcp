"""Launch directly from the checkout so code changes need no reinstall."""
import sys
import os
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if "--studio" in sys.argv:
    os.environ["HOUDINI_CONNECTION"] = "studio"
from houdini_session_tools.server import main

main()
