"""Focused bundled-help checks. --live exercises fresh MCP transport, without scene edits."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from houdini_session_tools import documentation as docs


def fails(action, message):
    try:
        action()
    except ValueError as error:
        assert message in str(error), str(error)
    else:
        raise AssertionError('Expected rejection: ' + message)


def fixtures():
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        pages = {
            'nodes.zip': {
                'sop/sweep.txt': '= Sweep =\n#internal: sweep\n#context: sop\n#version: 2.0\n'
                                 '"""Sweeps curves into surfaces."""\n== Overview ==\nNative tube.\n'
                                 '@parameters\nScale:\n    #id: scale_factor\n    A scale value.\n',
                'sop/sweep-.txt': '= Sweep =\n#internal: sweep\n#context: sop\n'
                                  '"""Old sweep."""\n== Overview ==\nLegacy.\n',
                'sop/clip.txt': '= Clip =\n#internal: clip::2.0\n#context: sop\n#version: 2.0\n',
                'sop/filecache.txt': '= File Cache =\n#internal: filecache::2.0\n#context: sop\n',
                'sop/kinefx--skeleton.txt': '= Skeleton =\n#internal: skeleton\n#namespace: kinefx\n#context: sop\n',
                'sop/kinefx--characterio.txt': '= Character IO =\n#internal: kinefx::characterio::2.0\n'
                                               '#namespace: kinefx\n#version: 2.0\n#context: sop\n',
                'sop/conflict.txt': '= Conflicting Help =\n#internal: conflict::2.0\n#version: 3.0\n#context: sop\n',
                'cop/ramp.txt': '= Ramp =\n#internal: ramp\n#context: cop\n@parameters\n'
                                'Unidentified:\n'
                                'Ramp:\n    #id: ramp, rampmono\n    Shared controls.\n'
                                'Next:\n    #id: next\n    Separate control.\n',
                'sop/duplicate-a.txt': '= Duplicate A =\n#internal: duplicate\n#context: sop\n',
                'sop/duplicate-b.txt': '= Duplicate B =\n#internal: duplicate\n#context: sop\n',
                '../escape.txt': '= Should not be indexed =\n',
            },
            'hom.zip': {
                'hou/Geometry.txt': '= hou.Geometry =\n"""Geometry data."""\n@methods\n'
                                    '== Methods ==\n::`freeze(self)` -> Geometry:\n    Keeps geometry.\n'
                                    'NOTE:\n    This is still part of freeze.\n'
                                    '::`transform(self, matrix)`:\n    Changes geometry.\n',
            },
            'vex.zip': {
                'functions/uvsample.txt': '= uvsample =\n"""Sample UV attributes."""\n'
                                          ':arg:uvw:\n    UV position.\n:include _common#geometry:\n',
            },
        }
        for archive, entries in pages.items():
            with zipfile.ZipFile(directory / archive, 'w') as bundle:
                for name, text in entries.items():
                    bundle.writestr(name, text)
        index = docs.HelpIndex(directory)
        assert len(index.pages) == 12
        assert index.search('sweep::2.0')['matches'][0]['document'] == 'node:sop/sweep'
        assert index.node_document('sweep', '', 'sop') == 'node:sop/sweep-'
        assert index.node_document('sweep', '2.0', 'sop') == 'node:sop/sweep'
        fails(lambda: index.node_document('sweep', '3.0', 'sop'), 'No unique')
        assert index.node_document('clip', '2.0', 'sop') == 'node:sop/clip'
        assert index.node_document('filecache', '2.0', 'sop') == 'node:sop/filecache'
        assert index.search('clip::2.0')['matches'][0]['document'] == 'node:sop/clip'
        assert 'clip::2.0::2.0' not in index.pages['node:sop/clip']['aliases']
        assert index.read('node:sop/filecache')['version'] == '2.0'
        assert index.node_document('skeleton', '', 'sop', 'kinefx') == 'node:sop/kinefx--skeleton'
        assert index.node_document('characterio', '2.0', 'sop', 'kinefx') == 'node:sop/kinefx--characterio'
        assert index.search('kinefx::characterio::2.0')['matches'][0]['document'] == 'node:sop/kinefx--characterio'
        for internal, version, context, namespace in [('clip', '', 'sop', ''), ('clip', '3.0', 'sop', ''),
                                                       ('clip', '2.0', 'obj', ''), ('skeleton', '', 'sop', ''),
                                                       ('sweep', '2.0', 'sop', 'artist'),
                                                       ('conflict', '2.0', 'sop', ''),
                                                       ('conflict', '3.0', 'sop', ''),
                                                       ('duplicate', '', 'sop', '')]:
            fails(lambda: index.node_document(internal, version, context, namespace), 'No unique')
        assert index.search('native tube', kind='node', context='sop')['total'] == 1
        assert index.search('native tube', context='obj')['total'] == 0
        assert index.search('no such content')['total'] == 0
        first = index.search('sweep', limit=1)
        assert first['next_offset'] == 1
        second = index.search('sweep', limit=1, offset=1)
        assert first['matches'][0]['document'] != second['matches'][0]['document']
        member = index.search('hou.Geometry.freeze', kind='hom')['matches'][0]
        assert member['matched_section'] == 'freeze'
        read = index.read(member['document'], section='freeze')
        assert 'Keeps geometry.' in read['text'] and 'Changes geometry.' not in read['text']
        assert 'still part of freeze' in read['text']
        assert index.read('node:sop/sweep', section='Scale')['text'].startswith('Scale:')
        assert index.read('node:sop/sweep', section='scale_factor')['text'].startswith('Scale:')
        ramp = index.read('node:cop/ramp', section='rampmono')
        assert ramp['section'] == 'ramp' and 'Shared controls.' in ramp['text'] and 'Separate control.' not in ramp['text']
        assert next(row for row in ramp['sections'] if row['id'] == 'ramp')['aliases'] == ['ramp', 'rampmono']
        assert index.search('rampmono')['matches'][0]['matched_section'] == 'ramp'
        assert index.read('node:cop/ramp', section='unidentified')['text'] == 'Unidentified:\n'
        category = SimpleNamespace(name=lambda: 'Sop')
        operator = SimpleNamespace(category=lambda: category, name=lambda: 'kinefx::skeleton',
                                   nameComponents=lambda: ('', 'kinefx', 'skeleton', ''))
        runtime = SimpleNamespace(hou=SimpleNamespace(nodeTypeCategories=lambda: {'Sop': category},
                                                      nodeType=lambda category, name: operator))
        with patch.object(docs, 'installed_index', return_value=(index, {})):
            assert docs.read_docs(runtime, node_type='kinefx::skeleton', context='sop')['document'] == 'node:sop/kinefx--skeleton'
            operator.nameComponents = lambda: ('', 'artist', 'sweep', '2.0')
            fails(lambda: docs.read_docs(runtime, node_type='artist::sweep::2.0', context='sop'), 'No unique')
            operator.nameComponents = lambda: ('local', '', 'sweep', '2.0')
            fails(lambda: docs.read_docs(runtime, node_type='local::sweep::2.0', context='sop'), 'native node types')
        assert index.read('vex:functions/uvsample', section='uvw')['includes_expanded'] is False
        fails(lambda: index.read('hom:hou/Geometry', section='missing'), 'Section not found')
        fails(lambda: index.read('node:../../etc/passwd'), 'page not found')
        fails(lambda: index.search('', limit=1), 'nonempty')
        fails(lambda: index.search('test', limit=21), 'limit')
        fails(lambda: index.read('node:sop/sweep', max_chars=100000), 'max_chars')
        fails(lambda: index.read('node:sop/sweep', offset=100000), 'offset')
        # Character pagination reconstructs even a long line without skipping bytes.
        page = index.pages['node:sop/sweep']
        page['text'] += '\n' + 'x' * 800
        output, cursor = '', 0
        while cursor is not None:
            read = index.read(page['document'], offset=cursor, max_chars=256)
            output += read['text']
            cursor = read['next_offset']
        assert output == page['text']
        with patch.object(docs, 'HelpIndex', wraps=docs.HelpIndex) as constructor:
            docs.cached_index.cache_clear()
            a = docs.cached_index(str(directory), ('first',))
            assert docs.cached_index(str(directory), ('first',)) is a
            assert docs.cached_index(str(directory), ('replaced',)) is not a
            assert constructor.call_count == 2
        (directory / 'vex.zip').unlink()
        assert docs.HelpIndex(directory).missing == ['vex.zip']
        missing = SimpleNamespace(hou=SimpleNamespace(getenv=lambda name: str(directory),
                                                      applicationVersionString=lambda: '21.0.700'))
        fails(lambda: docs.installed_index(missing), 'No bundled help archives')
    print('PASS: search/ranking, exact versions, section boundaries, cursors, bounds, cache invalidation')


def installed(hfs):
    hou = SimpleNamespace(getenv=lambda name: str(hfs), applicationVersionString=lambda: '21.0.700')
    ops = SimpleNamespace(hou=hou)
    started = time.monotonic()
    index, provenance = docs.installed_index(ops)
    cold = time.monotonic() - started
    assert provenance['indexed_pages'] > 6000 and not provenance['missing_archives']
    assert docs.search_docs(ops, query='sweep::2.0', kind='node')['matches'][0]['document'] == 'node:sop/sweep'
    assert index.node_document('sweep', '', 'sop') == 'node:sop/sweep-'
    sweep = index.read('node:sop/sweep', section='Overview', max_chars=1000)
    assert sweep['version'] == '2.0' and len(sweep['text']) <= 1000
    freeze = docs.read_docs(ops, document='hom:hou/Geometry', section='freeze')
    assert 'freeze(self' in freeze['text'] and '::`isValid' not in freeze['text']
    assert index.search('hou.Geometry.freeze', kind='hom')['matches'][0]['matched_section'] == 'freeze'
    assert docs.read_docs(ops, document='vex:functions/uvsample')['title'] == 'uvsample'
    assert index.read('node:sop/normal', section='normalattrib')['text'].startswith('Override Normal:')
    for internal, version, document in [('clip', '2.0', 'clip'), ('filecache', '2.0', 'filecache'),
                                         ('attribnoise', '2.0', 'attribnoise')]:
        assert index.node_document(internal, version, 'sop') == 'node:sop/' + document
        fails(lambda: index.node_document(internal, '9.0', 'sop'), 'No unique')
    assert index.node_document('skeleton', '', 'sop', 'kinefx') == 'node:sop/kinefx--skeleton'
    assert index.node_document('characterio', '2.0', 'sop', 'kinefx') == 'node:sop/kinefx--characterio'
    ramp = index.read('node:cop/ramp', section='rampmono', max_chars=500)
    assert ramp['section'] == 'ramp' and ramp['text'].startswith('Ramp:')
    started = time.monotonic()
    docs.search_docs(ops, query='orient pscale', kind='node', context='sop', limit=3)
    warm = time.monotonic() - started
    print('PASS: installed %s-page index; cold %.3fs, warm search %.3fs' %
          (provenance['indexed_pages'], cold, warm))


async def schemas():
    from houdini_session_tools import server
    tools = {tool.name: tool for tool in await server.mcp.list_tools()}
    for name in ('search_docs', 'read_docs'):
        assert tools[name].annotations.readOnlyHint is True
    with patch.object(server, 'bridge_call', return_value={'ok': True}) as bridge:
        await server.mcp._tool_manager.get_tool('search_docs').run({'query': 'sweep::2.0', 'limit': 2})
        assert bridge.call_args.args == ('search_docs',)
        assert bridge.call_args.kwargs['limit'] == 2
        await server.mcp._tool_manager.get_tool('read_docs').run({'node_type': 'sweep::2.0', 'context': 'sop'})
        assert bridge.call_args.kwargs['node_type'] == 'sweep::2.0'
    print('PASS: read-only MCP schemas and argument forwarding')


async def live(node_path=None):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from houdini_session_tools.client import call_connection
    before = call_connection('local', 'get_context')
    parameters = StdioServerParameters(command=sys.executable, args=[str(ROOT / 'scripts/run_server.py')])
    async with stdio_client(parameters) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()

            async def tool(name, arguments, error=False):
                response = await session.call_tool(name, arguments)
                assert bool(response.isError) == error, response
                return response.structuredContent or json.loads(next(item.text for item in response.content
                                                                      if item.type == 'text'))

            result = await tool('search_docs', {'query': 'sweep::2.0', 'kind': 'node', 'limit': 2})
            assert result['matches'][0]['version'] == '2.0'
            result = await tool('read_docs', {'node_type': 'sweep::2.0', 'context': 'sop', 'section': 'Overview'})
            assert result['resolved_node']['version_match'] == 'exact'
            camera = await tool('read_docs', {'node_type': 'cam', 'context': 'obj', 'max_chars': 500})
            assert camera['document'] == 'node:obj/cam'
            for node_type, document in [('clip::2.0', 'node:sop/clip'), ('filecache::2.0', 'node:sop/filecache'),
                                         ('kinefx::skeleton', 'node:sop/kinefx--skeleton'),
                                         ('kinefx::characterio::2.0', 'node:sop/kinefx--characterio')]:
                native = await tool('read_docs', {'node_type': node_type, 'context': 'sop', 'max_chars': 500})
                assert native['document'] == document and native['resolved_node']['version_match'] == 'exact'
            ramp = await tool('read_docs', {'document': 'node:cop/ramp', 'section': 'rampmono', 'max_chars': 500})
            assert ramp['section'] == 'ramp' and ramp['text'].startswith('Ramp:')
            await tool('read_docs', {'node_type': 'clip::99.0', 'context': 'sop', 'max_chars': 500}, error=True)
            if node_path:
                native = await tool('read_docs', {'node_path': node_path, 'max_chars': 500})
                assert native['resolved_node']['path'] == node_path
                assert native['resolved_node']['version_match'] == 'exact'
            failure = await tool('read_docs', {'node_path': '/__documentation_missing_node__'}, error=True)
            assert failure['error']['type'] == 'ValueError'
            await tool('read_docs', {'document': 'node:sop/sweep', 'node_type': 'sweep', 'context': 'sop'}, error=True)
            member = await tool('read_docs', {'document': 'hom:hou/Geometry', 'section': 'freeze'})
            assert 'freeze(self' in member['text']
            vex = await tool('search_docs', {'query': 'uvsample', 'kind': 'vex', 'limit': 1})
            assert vex['matches'][0]['document'] == 'vex:functions/uvsample'
            await tool('read_docs', {'document': 'vex:functions/uvsample', 'max_chars': 100000}, error=True)
    after = call_connection('local', 'get_context')
    ignored = {'timings'}
    assert {k:v for k,v in before.items() if k not in ignored} == {k:v for k,v in after.items() if k not in ignored}
    print('PASS: real local MCP search/read/version resolution/errors; artist context unchanged')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--hfs', type=Path)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--node-path', help='Optional existing native node to check path resolution without edits')
    args = parser.parse_args()
    fixtures()
    asyncio.run(schemas())
    if args.hfs:
        installed(args.hfs)
    if args.live:
        asyncio.run(live(args.node_path))
