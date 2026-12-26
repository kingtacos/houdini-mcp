"""Offline check of the studio capture policy (T52): studio screenshots over PCoIP only, never
the relay; no studio clips; the image travels as bytes and lands in .runtime/captures/studio.
Run with the MCP venv (server import): .venv/bin/python scripts/check_capture_policy.py
"""
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools import capture_policy as policy                # noqa: E402
from houdini_session_tools.operations import Operations                   # noqa: E402
from houdini_session_tools.packed import Packed                           # noqa: E402


def refused(call, text):
    try:
        call()
    except PermissionError as error:
        assert text in str(error), error
        return
    raise AssertionError('expected a refusal: ' + text)


local = SimpleNamespace()
relay = SimpleNamespace(is_studio=True, route=None, reply_mode='limited')
pcoip_line = SimpleNamespace(is_studio=True, route='pcoip', reply_mode='limited')
pcoip = SimpleNamespace(is_studio=True, route='pcoip', reply_mode='packed')
policy.check(local, 'capture_houdini'); policy.check(local, 'capture_playblast_chunk')
policy.check(pcoip, 'capture_houdini'); policy.check(pcoip, 'capture_nodegraph')
refused(lambda: policy.check(relay, 'capture_houdini'), 'PCoIP route only')
refused(lambda: policy.check(pcoip_line, 'capture_nodegraph'), 'PCoIP route only')
refused(lambda: policy.check(pcoip, 'capture_playblast_chunk'), 'clips')
assert policy.allowed(pcoip) and not policy.allowed(relay) and policy.allowed(local)
print('policy: local anything; studio stills only on PCoIP with packed replies; no studio clips')

ops = Operations(SimpleNamespace(), tempfile.mkdtemp())
ops.is_studio = True
refused(lambda: ops.dispatch('capture_houdini', {}), 'PCoIP route only')
ops.route, ops.reply_mode = 'pcoip', 'packed'
refused(lambda: ops.dispatch('capture_playblast_chunk', {}), 'clips')
print('operations: dispatch applies the same policy before anything runs')

with tempfile.TemporaryDirectory() as folder:
    image = Path(folder, 'viewport.jpg'); image.write_bytes(b'\xff\xd8jpeg-bytes')
    out = policy.attach_image(pcoip, {'path': str(image), 'format': 'jpeg', 'width': 10})
    assert out['image'] == Packed.from_value(b'\xff\xd8jpeg-bytes') and not image.exists() and out['bytes'] == 12
    image.write_bytes(b'x')
    assert policy.attach_image(local, {'path': str(image)}) == {'path': str(image)} and image.exists()
print('image: studio results carry the bytes and the workstation file is removed; local keeps its path')

from houdini_session_tools import client, pcoip as transport             # noqa: E402
transport.transport = lambda: 'relay'
refused(lambda: client.call_connection('studio', 'capture_houdini'), 'PCoIP route only')
refused(lambda: client.call_connection('studio', 'capture_playblast_chunk'), 'clips')
print('client: refuses studio screenshots on the relay and studio clips anywhere, before sending')

from houdini_session_tools import server                                 # noqa: E402
calls = []
server.bridge_call = lambda connection, method, **params: calls.append((connection, method)) or {
    'image': Packed.from_value(b'\xff\xd8jpeg'), 'format': 'jpeg', 'width': 640, 'height': 360}
data = server._capture('studio', 'capture_houdini', max_width=640)
saved = Path(data['path'])
assert calls == [('studio', 'capture_houdini')] and saved.read_bytes() == b'\xff\xd8jpeg' and saved.suffix == '.jpg'
assert 'captures/studio' in str(saved) and 'image' not in data
saved.unlink()
result = server.capture_houdini(max_width=640, connection='studio')
assert result.content[1].type == 'image'
for item in Path(saved.parent).glob('houdini-*'):
    item.unlink()
print('server: the studio image is saved under .runtime/captures/studio and shown inline')
print('ok')
