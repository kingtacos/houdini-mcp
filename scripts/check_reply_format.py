"""Offline checks for reply_format (compact replies, short target/timings) and its server hook.
Run: .venv/bin/python scripts/check_reply_format.py"""
import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mcp.types import CallToolResult, TextContent                 # noqa: E402
from houdini_session_tools import reply_format as rf, server      # noqa: E402

REPLY = {'result': {'output': '', 'result': {'a': [1, 2.5], 'name': 'café'}},
         'target': {'connection': 'studio', 'scene': 'shot_v011.hip'},
         'timings': {'queue_seconds': 0.03, 'execution_seconds': 0.01, 'roundtrip_seconds': 0.664871,
                     'transport_and_wait_seconds': 0.62}}


class ReplyFormat(unittest.TestCase):
    def test_shrink(self):
        out = rf.shrink(REPLY)
        self.assertEqual(out['target'], 'studio:shot_v011.hip')
        self.assertNotIn('timings', out)
        self.assertEqual(out['seconds'], 0.7)
        self.assertEqual(out['result'], REPLY['result']['result'])       # execute_python's wrap flattened
        self.assertNotIn('output', out)                                  # nothing printed: no output key
        printed = rf.shrink(dict(REPLY, result={'output': 'hi\n', 'result': 3}))
        self.assertEqual((printed['result'], printed['output']), (3, 'hi\n'))
        other = {'result': {'nodes': [], 'output': 'x', 'result': 1, 'extra': 2}}
        self.assertEqual(rf.shrink(other)['result'], other['result'])  # other shapes untouched
        self.assertIn('timings', REPLY)                                  # input not modified

    def test_slow_call_keeps_breakdown(self):
        slow = dict(REPLY, timings=dict(REPLY['timings'], roundtrip_seconds=12.3))
        self.assertEqual(rf.shrink(slow)['timings'], slow['timings'])

    def test_target_without_scene_and_unknown_shapes(self):
        self.assertEqual(rf.shrink({'target': {'connection': 'local'}})['target'], 'local')
        odd = {'target': {'connection': 'local', 'other': 1}}
        self.assertEqual(rf.shrink(odd), odd)
        self.assertEqual(rf.shrink([1, 2]), [1, 2])

    def test_compact_text(self):
        text = json.dumps(REPLY, indent=2)
        out = rf.compact_text(text)
        self.assertNotIn('\n', out)
        self.assertIn('café', out)
        self.assertLess(len(out), len(text) * 0.7)
        self.assertEqual(json.loads(out)['result'], REPLY['result']['result'])
        self.assertEqual(rf.compact_text('plain words'), 'plain words')

    def test_server_hook(self):
        async def fake(self, name, arguments):
            return [TextContent(type='text', text=json.dumps(REPLY, indent=2))]
        with patch.object(server.FastMCP, 'call_tool', fake):
            out = asyncio.run(server.mcp.call_tool('get_context', {'connection': 'studio'}))
        self.assertEqual(json.loads(out[0].text)['target'], 'studio:shot_v011.hip')
        error = CallToolResult(isError=True, content=[TextContent(type='text', text='{\n "ok": false\n}')])
        self.assertIs(rf.compact_result(error), error)                  # errors pass through


if __name__ == '__main__':
    unittest.main(verbosity=1)
