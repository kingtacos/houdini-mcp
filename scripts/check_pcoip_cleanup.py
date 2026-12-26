"""Offline checks for the PCoIP agent's bounded, self-cleaning workdir (2026-10-19: /run/user full).
No Houdini, PipeWire or /proc. Run: python3 scripts/check_pcoip_cleanup.py"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools import pcoip_agent as agent      # noqa: E402

LIVE = {4242: 100}                                           # pid -> start time of "running" processes


class Orphans(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.local = Path(self.tmp.name) / 'run'
        self.fallback = Path(self.tmp.name) / 'runtime'
        self.local.mkdir()
        self.fallback.mkdir()
        for patcher in (patch.object(agent.private_temp, 'local_runtime', return_value=self.local),
                        patch.object(agent.private_temp, 'folder', return_value=self.fallback),
                        patch.object(agent, '_process_start', side_effect=lambda pid: LIVE.get(pid))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def workdir(self, parent, name, owner=None, age=0):
        path = parent / name
        path.mkdir()
        (path / 'rx-1.wav').write_bytes(b'x' * 10)
        if owner is not None:
            (path / agent.OWNER_FILE).write_text(json.dumps(owner))
        old = time.time() - age
        os.utime(path, (old, old))
        return path

    def test_removes_workdirs_of_gone_agents_only(self):
        mine = self.workdir(self.local, 'pcoip-agent-mine', {'pid': 1, 'started': 1})
        alive = self.workdir(self.local, 'pcoip-agent-alive', {'pid': 4242, 'started': 100})
        dead = self.workdir(self.local, 'pcoip-agent-dead', {'pid': 9999, 'started': 5})
        reused = self.workdir(self.fallback, 'pcoip-agent-reused', {'pid': 4242, 'started': 7})   # pid reused
        old = self.workdir(self.local, 'pcoip-agent-old', age=600)          # no owner file, untouched
        fresh = self.workdir(self.local, 'pcoip-agent-fresh')               # no owner file, just made
        other = self.workdir(self.local, 'rv-pycache', age=600)             # not ours
        removed = agent.clean_orphans(keep=str(mine))
        self.assertEqual(sorted(removed), ['pcoip-agent-dead', 'pcoip-agent-old', 'pcoip-agent-reused'])
        for path in (mine, alive, fresh, other):
            self.assertTrue(path.exists(), path)
        for path in (dead, reused, old):
            self.assertFalse(path.exists(), path)

    def test_nearly_full_run_user_is_not_used(self):
        with patch.object(agent.shutil, 'disk_usage', return_value=SimpleNamespace(free=10 << 20)):
            self.assertEqual(agent.workdir_parent(), str(self.fallback))
        with patch.object(agent.shutil, 'disk_usage', return_value=SimpleNamespace(free=4 << 30)):
            self.assertEqual(agent.workdir_parent(), str(self.local))


class RecorderProblems(unittest.TestCase):
    def recorder(self, code=None, size=0):
        rec = agent.PwRecorder.__new__(agent.PwRecorder)
        path = tempfile.NamedTemporaryFile(delete=False).name
        self.addCleanup(os.remove, path)
        with open(path, 'wb') as handle:
            handle.truncate(size)
        rec.current = {'process': SimpleNamespace(poll=lambda: code), 'path': path, 'pos': None,
                       'started': 0}
        rec.next = None
        return rec

    def problem(self, rec):
        return agent.Agent._recorder_problem(SimpleNamespace(recorder=rec, workdir=tempfile.gettempdir()))

    def test_dead_recorder_is_reported(self):
        self.assertIn('pw-record exited (code 1', self.problem(self.recorder(code=1)))

    def test_oversized_recording_is_reported(self):
        self.assertIn('passed', self.problem(self.recorder(size=agent.MAX_RECORDING_BYTES + 1)))

    def test_healthy_recorder_is_left_alone(self):
        self.assertIsNone(self.problem(self.recorder(size=1000)))
        self.assertIsNone(self.problem(None))



class DeadSession(unittest.TestCase):
    """F93: a session whose server never opened the microphone pipe is found and reset once."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.pipe = root / 'run' / 'pcoip-pipe-source'
        self.pipe.parent.mkdir()
        self.fd = root / 'proc' / '4242' / 'fd'
        self.fd.mkdir(parents=True)
        (self.fd / '3').symlink_to('/dev/null')

    def test_dead_healthy_and_unknown(self):
        self.pipe.write_text('')
        self.assertTrue(agent.pipe_dead(4242, str(self.pipe), str(self.fd.parent.parent)))      # on disk, not held
        (self.fd / '9').symlink_to(str(self.pipe) + ' (deleted)')
        self.assertFalse(agent.pipe_dead(4242, str(self.pipe), str(self.fd.parent.parent)))     # the server holds it
        self.pipe.unlink()
        self.assertFalse(agent.pipe_dead(4242, str(self.pipe), str(self.fd.parent.parent)))     # opened and removed
        self.pipe.write_text('')
        self.assertFalse(agent.pipe_dead(9999, str(self.pipe), str(self.fd.parent.parent)))     # cannot tell

    def test_reset_restarts_audio_and_asks_for_a_reconnect(self):
        fake = SimpleNamespace(audio_resets=0, needs_reconnect=None, last_error=None)
        told = []
        done = SimpleNamespace(returncode=0, stderr='')
        with patch.object(agent.subprocess, 'run', return_value=done) as run, \
                patch.object(agent, '_tell_artist', side_effect=told.append):
            agent.Agent._reset_audio(fake, (4242, 7))
        self.assertEqual(run.call_args[0][0], agent.AUDIO_RESTART)
        self.assertEqual((fake.audio_resets, fake.needs_reconnect), (1, (4242, 7)))
        self.assertIn('reconnect PCoIP', told[0])
        self.assertIn('reconnect PCoIP', fake.last_error)

if __name__ == '__main__':
    unittest.main(verbosity=1)
