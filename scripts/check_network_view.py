"""Offline check of view_network (T54): a synthetic network drawn with Houdini's node shapes, focus
and region framing, refusals, and the MCP tool path. Run with the MCP venv:
    .venv/bin/python scripts/check_network_view.py
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools import network_view as nv          # noqa: E402

grey = [0.8, 0.8, 0.8]
data = {'path': '/obj/test', 'nodes': [
    {'name': 'IN', 'type': 'null', 'x': 0, 'y': 0, 'w': 1, 'h': 0.3, 'shape': 'null', 'category': 'Sop', 'color': grey,
     'flags': [], 'box': 'SOURCE', 'errors': False, 'comment': '', 'label': 'Null', 'timedep': True, 'inputs': 1},
    {'name': 'SWITCH', 'type': 'switchif', 'x': 0, 'y': -1, 'w': 1, 'h': 0.3, 'shape': 'diamond', 'category': 'Sop',
     'color': [0.7, 1, 0.6], 'flags': ['bypass'], 'box': 'SOURCE', 'errors': False, 'comment': ''},
    {'name': 'WRANGLE', 'type': 'attribwrangle', 'x': 0, 'y': -2, 'w': 1, 'h': 0.3, 'shape': '', 'category': 'Sop',
     'color': grey, 'flags': ['display', 'render'], 'box': None, 'errors': True, 'comment': 'reads FETCH'},
    {'name': 'FETCH', 'type': 'object_merge', 'x': 2.5, 'y': -1, 'w': 1, 'h': 0.3, 'shape': 'no_such_shape', 'category': 'Sop',
     'color': [0.3, 0.3, 0.4], 'flags': [], 'box': None, 'errors': False, 'comment': ''}],
    'wires': [{'from': 'IN', 'to': 'SWITCH', 'input': 0, 'inputs': 1, 'used': False}, {'from': 'SWITCH', 'to': 'dot1', 'input': 0, 'inputs': 1},
              {'from': 'dot1', 'to': 'WRANGLE', 'input': 0, 'inputs': 4}, {'from': 'FETCH', 'to': 'WRANGLE', 'input': 1, 'inputs': 4},
              {'from': 'MISSING', 'to': 'WRANGLE', 'input': 2, 'inputs': 4}],
    'dots': [{'name': 'dot1', 'x': 0.5, 'y': -1.4, 'box': None}],
    'boxes': [{'label': 'SOURCE', 'name': '__netbox1', 'x': -0.5, 'y': -1.3, 'w': 3, 'h': 2, 'color': [0.35, 0.45, 0.6]}],
    'notes': [{'text': 'a note', 'x': 4, 'y': -2, 'w': 2, 'h': 1}]}

assert nv.node_shape('no_such_shape') is nv.node_shape('no_such_shape')       # cached; falls back to rect
x_mid, _ = nv._connector(nv.node_shape('rect')['inputs'], 0, 1)
x_first, _ = nv._connector(nv.node_shape('rect')['inputs'], 0, 4)
x_last, _ = nv._connector(nv.node_shape('rect')['inputs'], 3, 4)
assert abs(x_mid - 0.5) < 0.06 and x_first < x_mid < x_last
# Houdini's own connector positions (measured on Houdini 21): two inputs on the rect shape at 0.2975 / 0.7026
two = [nv._connector(nv.node_shape('rect')['inputs'], i, 2)[0] for i in range(2)]
if nv.houdini_resources():
    assert abs(two[0] - 0.2975) < 0.003 and abs(two[1] - 0.7026) < 0.003, two
# wire routing: straight when lined up or spanning rows, rounded corners otherwise
assert nv._wire_path(0, 0, 0.1, -2, 'straight') == [(0, 0), (0.1, -2)]
routed = nv._wire_path(0, 0, 5, -0.5, 'straight')
assert len(routed) > 10 and routed[0] == (0, 0) and routed[-1] == (5, -0.5)
assert all(abs(y + 0.25) < 1e-9 for x, y in routed if 0.3 < x < 4.7)    # horizontal run halfway down
with tempfile.TemporaryDirectory() as folder:
    whole = nv.render(data, Path(folder, 'all.png'), width=900)
    assert whole['nodes'] == 4 and whole['width'] >= 400 and Path(whole['path']).stat().st_size > 2000, whole
    boxed = nv.render(data, Path(folder, 'box.png'), focus='SOURCE', width=600)
    assert boxed['region'][0] <= -0.5 and boxed['region'][2] >= 2.5
    framed = nv.render(data, Path(folder, 'region.png'), region=[0, -3, 4, 1], width=500)
    plain = nv.render(data, Path(folder, 'simple.png'), width=900, simple=True)
    assert plain['simple'] and plain['region'] == whole['region']
    assert framed['region'] == [0, -3, 4, 1]
    try:
        nv.render(data, Path(folder, 'x.png'), focus='NOPE')
        raise AssertionError('expected a refusal')
    except ValueError as error:
        assert 'focus matched' in str(error)
print('render: shapes (%s), focus/region framing, unknown focus refused' % whole['shapes_from'])

from houdini_session_tools import server                      # noqa: E402
server.bridge_call = lambda connection, method, **params: dict(data) if method == 'network_layout' else {}
result = server.view_network('/obj/test', focus=['WRANGLE', 'FETCH'], width=700, connection='studio')
assert result.content[1].type == 'image' and '"network": "/obj/test"' in result.content[0].text
for item in (Path(server.__file__).resolve().parents[1] / '.runtime' / 'networks' / 'studio').glob('obj_test-*.png'):
    item.unlink()
print('server: view_network draws the network and returns the image')
print('ok')
