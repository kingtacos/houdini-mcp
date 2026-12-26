"""Focused MCP schema/error checks; no network writes or scene playback."""
import os
os.environ.setdefault('HOUDINI_SESSION_LEGACY_EDIT_TOOLS', '1')  # regression checks exercise retired edit tools
import asyncio
import json
import sys
import uuid
from pathlib import Path
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from houdini_session_tools import server
from houdini_session_tools.errors import error_details


async def check():
    tools = {tool.name: tool for tool in await server.mcp.list_tools()}
    for name in ['inspect_geometry', 'inspect_frames']:
        assert 'statistics' in tools[name].inputSchema['properties']
    assert {'sop_path', 'frame_bounds'} <= tools['capture_houdini'].inputSchema['properties'].keys()
    schema = tools['edit_snippets'].inputSchema
    item = schema['properties']['edits']['items']
    required = schema['$defs'][item['$ref'].rsplit('/', 1)[-1]]['required']
    assert set(required) == {'path', 'code', 'expected_revision'}
    with patch.object(server, 'bridge_call', return_value={'fixture': True}) as bridge:
        result = await server.mcp._tool_manager.get_tool('inspect_geometry').run(
            {'path': '/test', 'statistics': ['point:pscale', 'point:v']})
        assert bridge.call_args.kwargs['statistics'] == ['point:pscale', 'point:v']
        try:
            await server.mcp._tool_manager.get_tool('edit_snippets').run(
                {'edits': [{'path': '/test', 'code': 'test'}]})
            raise AssertionError('Missing revision accepted')
        except Exception as error:
            assert 'expected_revision' in str(error)
    # No source lines or locals in the bounded traceback payload.
    try:
        exec(compile('private_fixture = "DO_NOT_INCLUDE"\nraise ValueError("fixture failure")',
                     '<Houdini Session Tools>', 'exec'), {})
    except Exception as error:
        details = error_details(error, 'execute_python')
        assert details['traceback'][-1] == {'file': '<Houdini Session Tools>', 'line': 2, 'function': '<module>'}
        assert 'DO_NOT_INCLUDE' not in json.dumps(details)
    try:
        compile('x =', '<Houdini Session Tools>', 'exec')
    except SyntaxError as error:
        assert error_details(error, 'execute_python')['traceback'][-1]['line'] == 1
    from houdini_session_tools import client
    with patch.object(client.socket, 'create_connection', side_effect=PermissionError('fixture denial')):
        try:
            client.call('get_context')
            raise AssertionError('Denied socket accepted')
        except RuntimeError as error:
            assert 'denied by the OS or sandbox' in str(error)
    print('Passed: statistics forwarding, typed edit schemas, required revisions, bounded Python locations.')


async def check_live_transport():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from houdini_session_tools.client import call
    name = '__roi_transport_' + uuid.uuid4().hex[:8]
    path = '/obj/' + name
    call('execute_python', code=f'''
from houdini_session_tools.sampling import temporary_state
with hou.undos.disabler(), temporary_state(hou,{{}}):
    root=hou.node('/obj').createNode('geo',{name!r},run_init_scripts=False)
    root.setDisplayFlag(False)
    node=root.createNode('attribwrangle','POINTS')
    node.parm('class').set('detail')
    node.parm('snippet').set('int a=addpoint(0,set(0,0,0)); int b=addpoint(0,set(1,0,0)); setpointattrib(0,"v",a,set(1,0,0)); setpointattrib(0,"v",b,set(2,0,0));')
    root.createNode('null','CONTROLS')
''', label='Create disposable transport check')
    try:
        params = StdioServerParameters(env=dict(os.environ), command=sys.executable, args=[str(root / 'scripts/run_server.py')])
        async with stdio_client(params) as streams:
            async with ClientSession(*streams) as session:
                await session.initialize()
                async def tool(name, args):
                    response = await session.call_tool(name, args)
                    assert not response.isError, response
                    return response.structuredContent or json.loads(next(c.text for c in response.content if c.type == 'text'))
                stats = await tool('inspect_geometry', {'path': path + '/POINTS', 'samples': 0, 'statistics': ['point:v']})
                assert stats['statistics']['attributes'][0]['directions']['unique_count'] == 1
                control = path + '/CONTROLS'
                revision = (await tool('inspect_node', {'path': control, 'parameters': []}))['revision']
                await tool('apply_edits', {'expected_revisions': {control: revision}, 'edits': [
                    {'op': 'add_controls', 'path': control, 'folder': ['Main', 'Motion'],
                     'controls': [{'name': 'gain', 'type': 'float', 'default': 3}]},
                    {'op': 'rename_folder', 'path': control, 'folder': ['Main', 'Motion'], 'label': 'Movement'}]})
                inspected = await tool('inspect_node', {'path': control, 'parameters': ['gain']})
                assert inspected['parameters'][0]['value'] == 3
                assert inspected['parameters'][0]['folder'] == ['Main', 'Movement']
                assert any(f['path'] == ['Main', 'Movement'] for f in inspected['folders'])
                failure = await session.call_tool('execute_python', {'code': 'raise ValueError("deliberate fixture failure")', 'read_only': True})
                assert failure.isError and failure.structuredContent['error']['traceback'][-1]['line'] == 1
        print('Passed: real MCP statistics, nested controls, revision guards and Python error locations.')
    finally:
        call('execute_python', code=f'''
from houdini_session_tools.sampling import temporary_state
with hou.undos.disabler(), temporary_state(hou,{{}}):
    node=hou.node({path!r})
    if node: node.destroy()
''', label='Remove disposable transport check')


if __name__ == '__main__':
    asyncio.run(check())
    if '--live' in sys.argv:
        asyncio.run(check_live_transport())
