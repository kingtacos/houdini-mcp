"""Small local capture through MCP, with state and studio guards checked.

Usage: check_playblast.py --left SOP --right SOP --camera OBJ --first N [--last N]
(two SOPs and a camera in the open local scene; nothing is assumed about the scene).
"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from houdini_session_tools.playblast_comparison import capture_comparison
from houdini_session_tools.client import call_connection
from houdini_session_tools.operations import Operations


def guards():
    def forbidden(*args,**kwargs): raise AssertionError('Capture dispatched on studio')
    with patch.dict(os.environ,{'HOUDINI_CONNECTION':'studio'}):
        try: capture_comparison(forbidden,'a','b','c',1,2)
        except PermissionError: pass
        else: raise AssertionError('Host studio guard failed')
    try: call_connection('studio','capture_playblast_chunk')
    except PermissionError: pass
    else: raise AssertionError('Client studio guard failed')
    ops=Operations(None,root);ops.is_studio=True
    try: ops.dispatch('capture_playblast_chunk',{})
    except PermissionError: pass
    else: raise AssertionError('Embedded studio guard failed')
    for options in [{'first':-1},{'last':500},{'width':321},{'increment':0}]:
        args={'first':1,'last':2};args.update(options)
        with patch.dict(os.environ,{'HOUDINI_CONNECTION':'local'}):
            try: capture_comparison(forbidden,'a','b','c',**args)
            except ValueError: pass
            else: raise AssertionError('Invalid input was dispatched')


async def check(args):
    parameters=StdioServerParameters(command=sys.executable,args=[str(root/'scripts/run_server.py')])
    async with stdio_client(parameters) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            async def call(name,args):
                response=await session.call_tool(name,args)
                assert not response.isError,response
                return response.structuredContent or json.loads(next(c.text for c in response.content if c.type=='text'))
            assert 'capture_playblast_comparison' in [t.name for t in (await session.list_tools()).tools]
            code='''
view=next(p for p in hou.ui.paneTabs() if p.type()==hou.paneTabType.SceneViewer and p.isCurrentTab())
v=view.curViewport()
result={'frame':hou.frame(),'selected':[n.path() for n in hou.selectedNodes()],
        'viewer':view.pwd().path(),'camera':v.camera().path() if v.camera() else None,
        'lock':v.isCameraLockedToView(),'mode':str(hou.updateModeSetting()),
        'camera_transform':hou.node(CAMERA).worldTransform().asTuple(),
        'flags':{n.path():[n.isDisplayFlagSet(),n.isRenderFlagSet() if hasattr(n,'isRenderFlagSet') else None] for n in hou.node('/obj').allSubChildren()
                 if hasattr(n,'isDisplayFlagSet')},
        'flipbook':view.flipbookSettings().output()}
'''
            code=code.replace('CAMERA',repr(args.camera))
            before=(await call('execute_python',{'code':code,'read_only':True}))['result']['result']
            movie=await call('capture_playblast_comparison',{
                'left':args.left,'right':args.right,
                'camera':args.camera,'first':args.first,'last':args.last,'width':640,'height':360,
                'left_label':'Before native SOPs','right_label':'Current native SOPs'})
            after=(await call('execute_python',{'code':code,'read_only':True}))['result']['result']
            (root/'.runtime/playblast_check.json').write_text(json.dumps(movie,indent=2)+'\n')
            differences={key:([p for p in before[key] if before[key][p]!=after[key].get(p)] if key=='flags' else (before[key],after[key])) for key in before if before[key]!=after[key]}
            assert not differences,differences
            failure_code='''
from unittest.mock import patch
from houdini_session_tools import playblast,bridge
pane=next(p for p in hou.ui.paneTabs() if p.type()==hou.paneTabType.SceneViewer and p.isCurrentTab())
class FailingViewer:
    def __getattr__(self,name):return getattr(pane,name)
    def flipbook(self,*args,**kwargs):raise RuntimeError('Intentional flipbook failure')
with patch.object(playblast,'scene_viewers',return_value=[FailingViewer()]):
    try:
        playblast.capture_chunk(bridge._bridge.operations,'f'*32,'left',
            LEFT,RIGHT,CAMERA,FIRST,FIRST)
    except RuntimeError as error:
        assert str(error)=='Intentional flipbook failure'
    else:raise AssertionError('Forced failure did not occur')
result=True
'''
            failure_code=(failure_code.replace('LEFT',repr(args.left)).replace('RIGHT',repr(args.right))
                          .replace('CAMERA',repr(args.camera)).replace('FIRST',str(args.first)))
            await call('execute_python',{'code':failure_code,'label':'Check capture failure restoration'})
            restored=(await call('execute_python',{'code':code,'read_only':True}))['result']['result']
            assert restored==after,'Capture failure changed artist state'
            assert movie['frames']==list(range(args.first,args.last+1)) and movie['resolution']==[1280,416]
            for key in ('video','still'): assert Path(movie[key]).stat().st_size>0
            (root/'.runtime/playblast_check.json').write_text(json.dumps(movie,indent=2)+'\n')
            print(json.dumps({'passed':'Local MCP capture, MP4, labeled still, exact success/failure state restoration and studio guards',
                              'video':movie['video'],'still':movie['still'],'seconds':movie['seconds']}))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--left',required=True,help='reference SOP')
    parser.add_argument('--right',required=True,help='current SOP')
    parser.add_argument('--camera',required=True)
    parser.add_argument('--first',type=int,required=True)
    parser.add_argument('--last',type=int)
    arguments=parser.parse_args()
    arguments.last=arguments.first+2 if arguments.last is None else arguments.last
    guards()
    asyncio.run(check(arguments))
