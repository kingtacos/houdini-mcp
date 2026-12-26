"""Real MCP tool calls: disposable VEX edits, rollback, comparison and viewport image."""
import os
os.environ.setdefault('HOUDINI_SESSION_LEGACY_EDIT_TOOLS', '1')  # regression checks exercise retired edit tools
import asyncio
import json
import sys
import uuid
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from houdini_session_tools.client import call


async def check():
    before = call('get_context')
    artist = call('execute_python', read_only=True, code='''
pane = hou.ui.paneTabOfType(hou.paneTabType.SceneViewer)
settings = pane.flipbookSettings()
result = {'undo': list(hou.undos.undoLabels()), 'camera': list(pane.curViewport().viewTransform().asTuple()),
          'flipbook': [settings.output(), settings.resolution(), settings.outputZoom(), settings.frameRange()],
          'flags': {n.path(): [n.isDisplayFlagSet(), n.isRenderFlagSet()] for n in pane.pwd().children()
                    if hasattr(n, 'isDisplayFlagSet') and hasattr(n, 'isRenderFlagSet')}}
''')['result']['result']
    path = '/obj/iteration_transport_' + uuid.uuid4().hex[:8]
    source = 'int a=addpoint(0,set(@Frame,0,0)); int b=addpoint(0,set(0,1,0)); addprim(0,"polyline",a,b);'
    setup = f'''
import importlib
from houdini_session_tools import capture, snippets, comparison
for module in (capture, snippets, comparison): importlib.reload(module)
with hou.undos.disabler():
    network=hou.node('/obj').createNode('geo',{path.rsplit('/',1)[1]!r},run_init_scripts=False)
    network.setDisplayFlag(False)
    for name in ('REFERENCE','EDITED'):
        node=network.createNode('attribwrangle',name)
        node.parm('class').set('detail')
        node.parm('snippet').set({source!r})
'''
    params = StdioServerParameters(env=dict(os.environ), command=sys.executable, args=[str(root / 'scripts/run_server.py')])
    try:
        call('execute_python', code=setup, label='Create disposable MCP check')
        async with stdio_client(params) as streams:
            async with ClientSession(*streams) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = {tool.name for tool in tools.tools}
                assert {'inspect_snippets', 'edit_snippets', 'compare_frames',
                        'undo_edit', 'execute_python'} <= names

                async def tool(name, args, error=False):
                    response = await session.call_tool(name, args)
                    assert bool(response.isError) == error, (name, response)
                    if response.structuredContent is not None:
                        return response.structuredContent
                    return json.loads(next(c.text for c in response.content if c.type == 'text'))

                paths = [path + '/REFERENCE', path + '/EDITED']
                inspect = await tool('inspect_snippets', {'paths': paths})
                revision = inspect['nodes'][1]['revision']
                edited = await tool('edit_snippets', {'edits': [
                    {'path': paths[1], 'code': source + '\n// Reviewed edit\n', 'expected_revision': revision}],
                    'cook_paths': paths})
                assert edited['result']['changes'][0]['diff']
                comparison = await tool('compare_frames', {'pairs': [{'left': paths[0], 'right': paths[1]}],
                                                           'frames': [10, 12, 15]})
                assert comparison['matches'] and comparison['comparisons'] == 3
                stale = await tool('edit_snippets', {'edits': [
                    {'path': paths[1], 'code': source, 'expected_revision': revision}]}, error=True)
                assert 'changed since inspection' in stale['error']['message']
                await tool('undo_edit', {'expected_label': edited['undo_label']})
                assert (await tool('inspect_snippets', {'paths': [paths[1]]}))['nodes'][0]['code'] == source
                inspect = await tool('inspect_snippets', {'paths': paths})
                failed = await tool('edit_snippets', {'edits': [
                    {'path': paths[0], 'code': source + '\n// First edit\n',
                     'expected_revision': inspect['nodes'][0]['revision']},
                    {'path': paths[1], 'code': 'invalid vex !!!',
                     'expected_revision': inspect['nodes'][1]['revision']}]}, error=True)
                assert failed['error']['rolled_back'] and failed['error']['source_restored'], failed
                assert failed['error']['diagnostics'][0]['errors']
                inspect = await tool('inspect_snippets', {'paths': paths})
                assert all(node['code'] == source for node in inspect['nodes'])
                shot = await session.call_tool('capture_houdini', {'max_width': 800, 'frame': 53})
                assert not shot.isError and any(c.type == 'image' and c.mimeType == 'image/jpeg' for c in shot.content)
                metadata = json.loads(next(c.text for c in shot.content if c.type == 'text'))
                assert metadata['frame'] == 53 and metadata['width'] == 800
    finally:
        call('execute_python', label='Remove disposable MCP check', code=f'''
with hou.undos.disabler():
    node=hou.node({path!r})
    if node is not None: node.destroy()
''')
    after = call('get_context')
    assert {k:v for k,v in after.items() if k != 'timings'} == {
        k:v for k,v in before.items() if k != 'timings'}, (before, after)
    restored = call('execute_python', read_only=True, code='''
pane = hou.ui.paneTabOfType(hou.paneTabType.SceneViewer)
settings = pane.flipbookSettings()
result = {'undo': list(hou.undos.undoLabels()), 'camera': list(pane.curViewport().viewTransform().asTuple()),
          'flipbook': [settings.output(), settings.resolution(), settings.outputZoom(), settings.frameRange()],
          'flags': {n.path(): [n.isDisplayFlagSet(), n.isRenderFlagSet()] for n in pane.pwd().children()
                    if hasattr(n, 'isDisplayFlagSet') and hasattr(n, 'isRenderFlagSet')}}
''')['result']['result']
    assert restored == artist, (artist, restored)
    print('Passed: required MCP schemas, batched VEX, stale revisions, undo, failed-batch rollback, frame comparisons, JPEG image + metadata, and preserved scene/frame/selection/flags/camera/flipbook/undo.')


if __name__ == '__main__':
    asyncio.run(check())
