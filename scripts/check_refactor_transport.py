"""Exercise new schemas and operations through real local MCP calls. No captures/saves."""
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


async def check():
    parameters = StdioServerParameters(env=dict(os.environ), command=sys.executable, args=[str(root/'scripts/run_server.py')])
    async with stdio_client(parameters) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()

            async def call(name, arguments, error=False):
                response = await session.call_tool(name, arguments)
                assert bool(response.isError) == error, (name, response)
                if response.structuredContent is not None:
                    return response.structuredContent
                content = next(item.text for item in response.content if item.type == 'text')
                if error:
                    return content
                return json.loads(content)

            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            edit_schema = tools['edit_batch'].inputSchema
            variants = edit_schema['properties']['edits']['items']['oneOf']
            variants = [edit_schema['$defs'][item['$ref'].rsplit('/',1)[1]] if '$ref' in item else item for item in variants]
            assert any(variant['properties']['op'].get('const') == 'replace_type' for variant in variants)
            assert tools['compare_frames'].inputSchema['properties']['comparison_mode']['enum'] == ['exact','shape']
            before = await call('get_context', {})
            assert before['connection'] == 'local'
            path = '/obj/__refactor_transport_' + uuid.uuid4().hex[:8]
            try:
                await call('execute_python', {'code':f'''
with hou.undos.disabler():
    root=hou.node('/obj').createNode('geo',{path.rsplit('/',1)[1]!r},run_init_scripts=False)
    root.setDisplayFlag(False)
    source=root.createNode('attribwrangle','SOURCE');source.parm('class').set('detail')
    source.parm('snippet').set('int a=addpoint(0,{{0,0,0}});int b=addpoint(0,{{1,0,0}});addprim(0,"polyline",a,b);')
    node=root.createNode('null','EDITED');node.setInput(0,source)
    node.addSpareParmTuple(hou.FloatParmTemplate('gain','Gain',1,default_value=(2,)))
result=True
''', 'label':'Create disposable transport checks'})
                node_path=path+'/EDITED'
                revision=(await call('inspect_nodes',{'paths':[node_path]}))['nodes'][0]['revision']
                edit=await call('edit_batch',{'edits':[
                    {'op':'replace_type','path':node_path,'type':'xform','preserve_controls':['gain']},
                    {'op':'rename','path':node_path,'name':'REPLACED'}],
                    'expected_revisions':{node_path:revision},'cook_paths':[node_path]})
                assert edit['result']['validated_paths']==[path+'/REPLACED']
                comparison=await call('compare_frames',{'pairs':[{'left':path+'/SOURCE','right':path+'/REPLACED'}],
                    'frames':[before['frame']], 'comparison_mode':'shape','group_attribute':None,'shape_samples':32})
                assert comparison['matches'] and comparison['attributes_checked']==[]
                await call('undo_edit',{'expected_label':edit['undo_label']})
                assert (await call('inspect_nodes',{'paths':[node_path]}))['nodes'][0]['type']=='null'
                malformed=await call('edit_batch',{'edits':[{'op':'replace_type','path':node_path,'type':'xform',
                    'input_map':{'0':-1}}], 'expected_revisions':{node_path:revision}},error=True)
                assert malformed
            finally:
                await call('execute_python',{'code':f"with hou.undos.disabler():\n    node=hou.node({path!r})\n    if node is not None: node.destroy()\nresult=True",'label':'Remove disposable transport checks'})
            after=await call('get_context',{})
            for key in ('frame','selected','open_networks'):
                assert before[key]==after[key],key
    print('PASS: MCP discovery, replacement+rename validation, shape-mode roundtrip, undo, schema rejection and context restoration')


if __name__ == '__main__':
    asyncio.run(check())
