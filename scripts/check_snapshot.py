"""Focused offline check of snapshot_network (T48): text format, paging, revision,
locked assets, and the MCP tool's local file and cache. Stand-in nodes; the
parameter rows and node revisions are stubbed (inspect_parameters and revisions
have their own checks). Run with the checkout's venv Python (the tool needs the
MCP SDK):

    .venv/bin/python scripts/check_snapshot.py
"""
import sys
import tempfile
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools import inspection, snapshot  # noqa: E402


class Conn:
    def __init__(self, index, source, output=0):
        self.index, self.source, self.output = index, source, output

    def inputIndex(self):
        return self.index

    def inputItem(self):
        return self.source

    def outputIndex(self):
        return self.output


class Parm:
    def __init__(self, keys=0):
        self.keys = keys

    def keyframes(self):
        return [object()] * self.keys


class Node:
    def __init__(self, path, kind, children=(), inputs=(), comment='', rows=(), locked=False,
                 display=False, boxes=(), notes=(), revision='r0'):
        self._path, self.kind, self._children = path, kind, list(children)
        self._inputs, self._comment, self.rows, self.locked = list(inputs), comment, list(rows), locked
        self.display, self.boxes, self.notes, self.rev = display, list(boxes), list(notes), revision

    def path(self):
        return self._path

    def isNetwork(self):
        return bool(self._children) or self.locked

    def isLockedHDA(self):
        return self.locked

    def type(self):
        library = '/opt/hfs21.0/houdini/otls/OPlibSop.hda' if self.kind == 'attribwrangle' else '/studio/otls/acme.hda'
        return types.SimpleNamespace(definition=lambda: types.SimpleNamespace(libraryFilePath=lambda: library))

    def children(self):
        return self._children

    def comment(self):
        return self._comment

    def inputConnections(self):
        return self._inputs

    def parm(self, name):
        return Parm(keys=3 if name == 'tx' else 0)

    def networkBoxes(self):
        return self.boxes

    def stickyNotes(self):
        return self.notes


class Box:
    def name(self):
        return 'stage_a'

    def comment(self):
        return 'Stage A'

    def position(self):
        return (0, 0)

    def size(self):
        return (1, 1)

    def color(self):
        return types.SimpleNamespace(rgb=lambda: (1, 1, 1))

    def items(self):
        return [types.SimpleNamespace(path=lambda: '/obj/net/geo/wrangle')]


class Note:
    def name(self):
        return 'note1'

    def text(self):
        return 'read me\nsecond line'


class Ops:
    def __init__(self, root):
        self.root = root
        self.hou = types.SimpleNamespace(hipFile=types.SimpleNamespace(basename=lambda: 'shot_v004.hip'),
                                         getenv=lambda name: '/opt/hfs21.0' if name == 'HFS' else None)

    def node(self, path):
        assert path == self.root.path()
        return self.root

    def summary(self, node):
        return {'type': node.kind, 'display': node.display,
                'inputs': [{'input': c.index, 'source': c.source.path(), 'output': c.output} for c in node._inputs]}

    def revision(self, node):
        return node.rev


def rows_for(hou, node, parameters, include_snippet, include_defaults, limit, offset):
    rows = node.rows[offset:offset + limit]
    return {'parameters': rows, 'next_offset': offset + limit if offset + limit < len(node.rows) else None}


inspection.inspect_parameters = rows_for


def network():
    inner_secret = Node('/obj/net/asset/secret', 'null')
    asset = Node('/obj/net/asset', 'acme::tool::1.0', children=[inner_secret], locked=True)
    controls = Node('/obj/net/geo/CONTROLS', 'null', rows=[{'name': 'scale', 'value': 2.5}])
    wrangle = Node('/obj/net/geo/wrangle', 'attribwrangle', comment='moves points\nsecond line', locked=True,
                   children=[Node('/obj/net/geo/wrangle/attribvop1', 'attribvop')], rows=[
        {'name': 'snippet', 'value': 'vector p = @P;\n@P = p * 2;\n'},
        {'name': 'tx', 'expression': 'ch("../CONTROLS/scale")', 'language': 'Hscript', 'value': 2.5},
        {'name': 'ty', 'expression': 'hou.frame()', 'language': 'Python', 'value': 1.0},
        {'name': 'scale', 'reference': '/obj/net/geo/CONTROLS/scale', 'value': 2.5},
        {'name': 'group', 'value': 'tips', 'hidden': True},
        {'name': 'input', 'reference': '/obj/net/usept0', 'value': 0}])
    split = Node('/obj/net/geo/split', 'split')
    merge = Node('/obj/net/geo/merge', 'merge', display=True,
                 inputs=[Conn(0, wrangle), Conn(1, split, output=1), Conn(2, Node('/obj/other', 'null'))])
    geo = Node('/obj/net/geo', 'geo', children=[controls, wrangle, split, merge], boxes=[Box()], notes=[Note()])
    return Node('/obj/net', 'subnet', children=[geo, asset])


root = network()
ops = Ops(root)
whole = snapshot.snapshot_network(ops, '/obj/net')
text = whole['text']
assert whole['total'] == 7 and whole['next_offset'] is None, whole       # secret inside the locked asset excluded
assert 'secret' not in text and '== asset acme::tool::1.0 [locked asset: contents not listed]' in text, text
assert '== geo/merge merge [display]' in text
assert '  <- 0: geo/wrangle  1: geo/split:1  2: /obj/other' in text
assert '  # moves points\n  # second line' in text
assert '  snippet:\n    | vector p = @P;\n    | @P = p * 2;' in text
assert '  tx = `ch("../CONTROLS/scale")` (= 2.5)  (3 keys)' in text
assert '  ty = `hou.frame()` [py] (= 1.0)' in text
assert '  scale -> geo/CONTROLS/scale' in text
assert '  group = "tips"  (hidden)' in text
assert '  input -> ./usept0' in text                                         # a parameter on the root
assert '== geo/wrangle attribwrangle\n' in text and 'attribvop1' not in text  # native asset: internals skipped, no marker
assert '-- box in geo: stage_a "Stage A": geo/wrangle' in text
assert '-- note in geo note1: read me / second line' in text
print("format: locked asset contents skipped; flags, ports, comments, expressions, references, keys, code, boxes, notes")

# Paging: small pages join to the same text; every node exactly once.
pages, offset = [], 0
while offset is not None:
    page = snapshot.snapshot_network(ops, '/obj/net', offset=offset, max_chars=120)
    pages.append(page['text'])
    offset = page['next_offset']
assert ''.join(pages) == text and len(pages) > 2, len(pages)
print("paging: %d pages join to the single-page text" % len(pages))

# Revision: changes with any node's own revision; revision_only carries no text.
head = snapshot.snapshot_network(ops, '/obj/net', revision_only=True)
assert 'text' not in head and head['revision'] == whole['revision']
root.children()[0].children()[1].rev = 'r1'
assert snapshot.snapshot_network(ops, '/obj/net', revision_only=True)['revision'] != whole['revision']
print("revision: follows node revisions; revision_only sends no text")

# The MCP tool: pages through the bridge call, writes the local file, then reuses it.
from houdini_session_tools import server  # noqa: E402
calls = []


def bridge(connection, method, **params):
    calls.append(params.get('revision_only', False))
    return snapshot.snapshot_network(ops, params['path'], params.get('offset', 0), 150,
                                     params.get('revision_only', False))


server.call = bridge
out = Path(tempfile.mkdtemp(prefix='snapshot-check-')) / 'net.txt'
first = server.snapshot_network('/obj/net', output_file=str(out), connection='studio')
saved = out.read_text()
assert first['cached'] is False and first['pages'] > 1 and first['nodes'] == 7, first
assert saved.startswith('# snapshot_network /obj/net | scene shot_v004.hip | studio') and saved.endswith(text), saved[:200]
again = server.snapshot_network('/obj/net', output_file=str(out), connection='studio')
assert again['cached'] is True and calls[-1] is True, (again, calls)          # only the revision asked
refreshed = server.snapshot_network('/obj/net', output_file=str(out), refresh=True, connection='studio')
assert refreshed['cached'] is False
assert 'path' in first and 'text' not in first                                  # the conversation gets a summary only
print("tool: %d pages written to the local file; unchanged network reused; refresh re-reads" % first['pages'])
print("ok")
