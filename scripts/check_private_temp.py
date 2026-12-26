"""Offline checks for private_temp and the PCoIP agent's workdir guard. Starts no pw-record.
Run: .venv/bin/python scripts/check_private_temp.py"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools import pcoip_agent, private_temp as pt   # noqa: E402


class PrivateTemp(unittest.TestCase):
    def test_folder_is_owner_only_and_checked(self):
        with tempfile.TemporaryDirectory() as root, patch.object(pt, 'ROOT', Path(root) / '.runtime' / 'tmp'):
            rv = pt.folder('rv')
            self.assertEqual(rv, Path(root) / '.runtime' / 'tmp' / 'rv')
            self.assertEqual(rv.stat().st_mode & 0o777, 0o700)
            rv.chmod(0o777)                                                 # opened up by someone: refused
            with self.assertRaises(RuntimeError):
                pt.folder('rv')

    def test_local_runtime_only_when_private(self):
        with tempfile.TemporaryDirectory() as runtime, patch.dict(os.environ, {'XDG_RUNTIME_DIR': runtime}):
            os.chmod(runtime, 0o700)
            self.assertEqual(pt.local_runtime(), Path(runtime))
            os.chmod(runtime, 0o755)
            self.assertIsNone(pt.local_runtime())
        with patch.dict(os.environ, {'XDG_RUNTIME_DIR': '/nonexistent/run'}):
            self.assertIsNone(pt.local_runtime())

    def test_recorder_recreates_a_deleted_workdir(self):
        with tempfile.TemporaryDirectory() as root, patch.object(pcoip_agent.subprocess, 'Popen') as popen:
            workdir = Path(root) / 'pcoip-agent-x'
            recorder = pcoip_agent.PwRecorder(str(workdir))                 # creates it
            self.assertTrue(workdir.is_dir())
            os.rmdir(workdir)                                               # emptied under a live agent
            recorder._start()
            self.assertEqual(workdir.stat().st_mode & 0o777, 0o700)
            self.assertEqual(Path(popen.call_args.args[0][-1]).parent, workdir)


if __name__ == '__main__':
    unittest.main(verbosity=1)
