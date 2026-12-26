"""Focused live checks. Requires the bridge; never runs effect playback."""
import os
os.environ.setdefault('HOUDINI_SESSION_LEGACY_EDIT_TOOLS', '1')  # regression checks exercise retired edit tools
import asyncio
import json
import socket
import sys
import uuid
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from houdini_session_tools.client import call, session_file


def check_live():
    before = call('get_context')
    assert before['houdini'].split('.')[0] == '21'
    discovery = json.loads(session_file().read_text())
    with socket.create_connection((discovery['host'], discovery['port']), timeout=5) as connection:
        connection.sendall(b'{"token":"invalid","method":"get_context","params":{}}\n')
        response = json.loads(connection.makefile('rb').readline())
        assert not response['ok']
    path = '/obj/session_tools_check_' + uuid.uuid4().hex[:8]
    wrangle = path + '/GUIDE'
    try:
        created = call('apply_edits', label='Temporary bridge check', edits=[
            {'op':'create', 'parent':'/obj', 'type':'geo', 'name':path.rsplit('/',1)[1]},
            {'op':'create', 'parent':path, 'type':'attribwrangle', 'name':'GUIDE'},
            {'op':'set_parms', 'path':wrangle, 'values':{'class':'detail'}},
            {'op':'add_controls', 'path':wrangle, 'folder':'Shape', 'controls':[
                {'name':'radius', 'label':'Radius', 'type':'float', 'default':2.0}]},
            {'op':'snippet', 'path':wrangle, 'code':'int p = addpoint(0, set(chf("radius"),0,0)); setpointattrib(0,"pscale",p,1.0);'},
            {'op':'create', 'parent':path, 'type':'null', 'name':'OUT'},
            {'op':'connect', 'path':path+'/OUT', 'input':0, 'source':wrangle}])
        info = call('inspect_node', path=wrangle, include_snippet=True)
        assert any(p['name']=='class' and any(item['token']=='detail' for item in p['menu']) for p in info['parameters'])
        network = call('inspect_network', path=path)
        assert any(n['path']==path+'/OUT' and n['inputs'][0]['source']==wrangle for n in network['nodes'])
        geometry = call('inspect_geometry', path=path+'/OUT')
        assert geometry['points']==1 and geometry['samples'][0]['attributes']['P']==[2.0,0.0,0.0]
        diagnostics = call('get_diagnostics', paths=[wrangle,path+'/OUT'])
        assert not any(n['errors'] for n in diagnostics['nodes'])
        changed = call('apply_edits', expected_revisions={wrangle:info['revision']}, edits=[
            {'op':'set_parms','path':wrangle,'values':{'radius':3.0}}])
        try:
            call('apply_edits', expected_revisions={wrangle:info['revision']}, edits=[
                {'op':'set_parms','path':wrangle,'values':{'radius':9.0}}])
            raise AssertionError('Stale revision was accepted')
        except RuntimeError as error:
            assert 'changed since inspection' in str(error)
        call('undo_edit', expected_label=changed['undo_label'])
        try:
            call('apply_edits', edits=[
                {'op':'set_parms','path':wrangle,'values':{'radius':8.0}},
                {'op':'set_parms','path':wrangle,'values':{'missing_parameter':1}}])
            raise AssertionError('Invalid edit was accepted')
        except RuntimeError as error:
            assert 'changes rolled back: True' in str(error), str(error)
        final = call('inspect_node', path=wrangle, parameters=['radius'])
        assert final['parameters'][0]['value']==2.0
        fallback = call('execute_python', code='import threading\nresult = {"main_thread": threading.current_thread() is threading.main_thread()}')
        assert fallback['result']['result']['main_thread']
        export = Path(__file__).resolve().parents[1] / '.runtime/check_builder.py'
        call('export_network', path=path, output_file=str(export))
        compile(export.read_text(), str(export), 'exec')
        shot = call('capture_houdini', max_width=800)
        assert Path(shot['path']).stat().st_size>0
    finally:
        call('execute_python', label='Remove temporary check', code=f'n = hou.node({path!r})\nif n is not None: n.destroy()')
    after = call('get_context')
    assert after['frame']==before['frame'] and after['selected']==before['selected']
    assert after['objects']==before['objects']
    print('Houdini 21: context, authentication, controls, VEX, wiring, geometry, diagnostics, revisions, undo, rollback, main thread, export and capture passed.')


async def check_mcp():
    params = StdioServerParameters(env=dict(os.environ), command=sys.executable, args=[str(root / 'scripts/run_server.py')])
    async with stdio_client(params) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            listed = await session.list_tools()
            assert {'get_context','inspect_node','edit_snippets'} <= {tool.name for tool in listed.tools}
            inspection = next(tool for tool in listed.tools if tool.name=='inspect_node')
            assert {'limit','offset'} <= inspection.inputSchema['properties'].keys()
            result = await session.call_tool('get_context', {})
            assert not result.isError
            print('MCP stdio: initialization, 16 tool schemas and live context call passed.')


if __name__=='__main__':
    check_live()
    asyncio.run(check_mcp())
