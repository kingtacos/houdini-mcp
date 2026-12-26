"""Offline checks for slow studio replies (2026-11-05): the agent's "_drop" (replies the Mac gave up on are taken
out of the send queue, not played when they finish later, and their repeats are ignored), and the Mac's
still-arriving tickets (a call waiting past SOFT_SECONDS returns a ticket; request_status answers from the reply kept
on the Mac, without asking the agent again). Run: python3 scripts/check_pcoip_drop.py"""
import collections
import queue
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools import pcoip, pcoip_agent      # noqa: E402

Agent = pcoip_agent.Agent if hasattr(pcoip_agent, 'Agent') else next(
    value for value in vars(pcoip_agent).values() if isinstance(value, type) and hasattr(value, '_drop'))


def agent():
    a = Agent.__new__(Agent)
    a.responses, a.sending_lock, a.sending = queue.Queue(), threading.Lock(), {}
    a.resend_after, a.dropped = set(), collections.OrderedDict()
    a.counts = collections.defaultdict(int)
    a.instance = 'test'
    return a


class Drop(unittest.TestCase):
    def test_queued_reply_is_removed_and_others_kept(self):
        a = agent()
        for request_id in ('stuck-capture', 'ping'):
            a.responses.put({'id': request_id, 'response': {'ok': True}})
        a.responses.put({'_frames': [b'replay']})
        a.resend_after.add('stuck-capture')
        a._drop(['stuck-capture'])
        left = [a.responses.get_nowait() for _ in range(a.responses.qsize())]
        self.assertEqual([v.get('id') for v in left], ['ping', None])
        self.assertNotIn('stuck-capture', a.resend_after)
        self.assertEqual(a.counts['dropped'], 1)

    def test_a_reply_finishing_after_the_drop_is_not_played_and_repeats_are_ignored(self):
        a = agent()
        a._drop(['late'])
        a._respond('late', {'ok': True})
        self.assertTrue(a.responses.empty())
        self.assertTrue(a._repeat('late', 'gap'))
        self.assertEqual(a.counts['repeats_ignored'], 1)

    def test_mid_reply_drop_aborts_streaming_after_first_piece(self):
        a = agent()
        a.stopped = threading.Event()
        a.binary_ids, a.dense_ids, a.packed_ids = {'big': True}, {'big': True}, {'big': False}
        a.sent_frames = collections.OrderedDict()
        a.sequence = 0
        pieces_played = []

        class SlowStreamPlayer:
            streaming = True

            def enqueue(self, pcm):
                pieces_played.append(len(pcm))
                if len(pieces_played) == 1:
                    a._drop(['big'])
                return len(pieces_played)

            def wait(self, ticket):
                pass

        a.player = SlowStreamPlayer()
        # Large reply spanning many PIECE_FRAMES pieces (> 120 KB incompressible)
        import base64, os
        blob = base64.b64encode(os.urandom(90000)).decode('ascii')
        a.responses.put({'id': 'big', 'response': {'ok': True, 'result': blob}})
        t = threading.Thread(target=a._send, daemon=True)
        t.start()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not pieces_played:
            time.sleep(0.01)
        time.sleep(0.05)
        a.stopped.set()
        t.join(timeout=2)
        self.assertEqual(len(pieces_played), 1, 'should abort after piece 1 once dropped')
        self.assertNotIn('big', a.sending)
        self.assertGreaterEqual(a.counts['dropped'], 1)


class SocketMuxTests(unittest.TestCase):
    def test_persistent_socket_reused_and_tracks_live_return_state(self):
        import os, socket, tempfile
        from houdini_session_tools.pcoip_protocol import encode_message
        sock_path = os.path.join(tempfile.mkdtemp(prefix='mux-'), 'bridge.sock')
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(sock_path)
        srv.listen(4)
        accepts = []
        stop = threading.Event()

        def serve():
            while not stop.is_set():
                srv.settimeout(0.1)
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                accepts.append(conn)
                conn.sendall(b'!caps dense\n!return off not-started\n')
                time.sleep(0.05)
                conn.sendall(b'!return on\n')
                conn.settimeout(0.1)
                buf = b''
                while not stop.is_set():
                    try:
                        data = conn.recv(4096)
                        if not data:
                            break
                        buf += data
                        while b'\n' in buf:
                            line, buf = buf.split(b'\n', 1)
                            from houdini_session_tools.pcoip_protocol import decode_message
                            cmd = decode_message(line.lstrip(b'*'))
                            reply = encode_message({'id': cmd['id'], 'agent': '2026-11-05.3',
                                                    'caps': ['binary'], 'response': {'ok': True, 'result': {'pong': True}}})
                            conn.sendall(reply + b'\n')
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                conn.close()

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        try:
            with patch.object(pcoip, 'SOCKET', sock_path):
                self.assertEqual(pcoip.link_state(), ('off', 'not-started'))
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline and pcoip.link_state() != ('on',):
                    time.sleep(0.02)
                self.assertEqual(pcoip.link_state(), ('on',))
                r1 = pcoip.exchange('bridge_ping', {}, timeout=2.0)
                r2 = pcoip.exchange('bridge_ping', {}, timeout=2.0)
                self.assertTrue(r1['response']['ok'] and r2['response']['ok'])
                self.assertEqual(len(accepts), 1, 'should reuse one persistent socket connection')
        finally:
            stop.set()
            srv.close()
            t.join(timeout=2)
            if pcoip._MUX is not None:
                pcoip._MUX.close()
            try:
                os.unlink(sock_path)
            except OSError:
                pass


class Tickets(unittest.TestCase):
    def exchange(self, delay, value):
        def fake(method, params, timeout, request_id=None, stats=None):
            time.sleep(delay)
            if stats is not None:
                stats['request_id'] = request_id or 'fast'
            return value
        return fake

    def reply(self):
        return {'response': {'ok': True, 'result': {'bytes': 20330}}}

    def test_a_fast_call_returns_its_result(self):
        with patch.object(pcoip, 'exchange', self.exchange(0, self.reply())):
            self.assertEqual(pcoip.call('capture_houdini', soft=1)['bytes'], 20330)

    def test_a_slow_call_returns_a_ticket_and_the_kept_reply_later(self):
        asked = []
        with patch.object(pcoip, 'exchange', self.exchange(0.3, self.reply())), \
                patch.object(pcoip, 'call', wraps=pcoip.call) as call:
            with self.assertRaises(pcoip.StillArriving) as ticket:
                pcoip.call('capture_houdini', soft=0.05)
            request_id = ticket.exception.request_id
            self.assertEqual(pcoip.request_status(request_id)['status'], 'arriving')
            pcoip.KEPT[request_id]['done'].wait(2)
            status = pcoip.request_status(request_id)
            asked = [c for c in call.call_args_list if c.args and c.args[0] == 'request_status']
        self.assertEqual((status['status'], status['method'], status['response']['result']['bytes']),
                         ('complete', 'capture_houdini', 20330))
        self.assertEqual(asked, [])                      # answered on the Mac: the agent is not asked again

    def test_no_answer_is_lost(self):
        with patch.object(pcoip, 'exchange', self.exchange(0.1, None)):
            with self.assertRaises(pcoip.StillArriving) as ticket:
                pcoip.call('capture_houdini', soft=0.01)
            pcoip.KEPT[ticket.exception.request_id]['done'].wait(2)
            self.assertEqual(pcoip.request_status(ticket.exception.request_id)['status'], 'lost')


if __name__ == '__main__':
    unittest.main(verbosity=1)
