"""Focused backlog checks. --live uses disposable local nodes; no saves or publication."""
import os
os.environ.setdefault('HOUDINI_SESSION_LEGACY_EDIT_TOOLS', '1')  # regression checks exercise retired edit tools
import argparse
import asyncio
import base64
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))


def unit():
    from pydantic import ValidationError
    from houdini_session_tools.edit_schema import dictionaries
    from houdini_session_tools.local_connection import request
    from houdini_session_tools.timing import attach
    from houdini_session_tools import mac_publishing as mac
    from houdini_session_tools import rig
    valid = [{'op':'connect','path':'/obj/a','input':0,'source':None},
             {'op':'box_create','path':'/obj/g','name':'guides','members':['a']},
             {'op':'add_controls','path':'/obj/a','controls':[{'name':'size','label':'Size'}]}]
    assert dictionaries(valid)[2]['controls'] == [{'name':'size','label':'Size'}]
    for bad in [dict(op='unknown',path='/obj/a'), dict(op='position',path='/obj/a',value=[1]),
                dict(op='connect',path='/obj/a',source=None,input=-1),
                dict(op='snippet',path='/obj/a',code='x',typo=True),
                dict(op='color',path='/obj/a',value=[float('nan'),0,0])]:
        try:
            dictionaries([bad])
            raise AssertionError('Malformed edit accepted')
        except ValidationError:
            pass
    measured = attach({'result': {'timings': {'cook_seconds': .1}}},
                      {'timings': {'queue_seconds': .2, 'execution_seconds': .5}}, 1)
    assert measured['timings']['transport_and_wait_seconds'] == .3
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        file = tmp/'bootstrap.json'
        assert request(file,'status')['status'] == 'offline'
        file.write_text(json.dumps({'host':'127.0.0.1','port':123,'token':'test-only'}))
        with patch('socket.create_connection', side_effect=PermissionError):
            assert request(file,'status')['status'] == 'permission_denied'
        with patch('socket.create_connection', side_effect=TimeoutError):
            assert request(file,'status')['status'] == 'busy'
        package = {'target':{'repository':'test/fixture'},'entry':{'version':'test', 'snapshot':'rig.json'},
                   'files':{'rig.json':base64.b64encode(json.dumps({'schema':1,'nodes':{}}).encode()).decode()}}
        payload = json.dumps(package).encode()
        package_file = tmp/'package.json'; package_file.write_bytes(payload)
        record = tmp/('a'*32+'.json')
        record.write_text(json.dumps({'package_file':str(package_file),'source_path':'/obj/fixture','source_revision':'source'}))
        import hashlib
        checksum = hashlib.sha256(payload).hexdigest()
        calls=[]
        def call(connection, method, **kwargs):
            calls.append((connection,method))
            assert connection == 'local', 'Offline publication contacted studio'
            return {'valid':True}
        class InlineThread:
            def __init__(self,target,**kwargs): self.target=target
            def start(self): self.target()
        with patch.object(mac,'record_file',return_value=record), patch.object(mac,'call_connection',side_effect=call), \
             patch.object(mac,'GitHub',return_value=object()), patch.object(mac,'credentials',return_value={}), \
             patch.object(mac,'publish_package',return_value={'commit':'fake-only'}), patch.object(mac.threading,'Thread',InlineThread):
            for kwargs, needle in [({'expected_sha256':'bad','local_path':'/obj/test','expected_local_revision':'revision'},'checksum'),
                                   ({'expected_sha256':checksum,'local_path':'/obj/test'},'revision')]:
                try:
                    mac.start_on_mac('a'*32,message='Test only',**kwargs)
                    raise AssertionError('Missing guard accepted')
                except ValueError as error:
                    assert needle in str(error)
            assert not calls
            mac.start_on_mac('a'*32,checksum,'Test only',local_path='/obj/test',expected_local_revision='revision')
            state=mac.status_on_mac('a'*32)
            assert state['status']=='published' and state['baseline_deferred']
            assert calls==[('local','verify_mac_artifact')]
    # Offline verification rejects authored drift, rather than just checking VEX.
    from copy import deepcopy
    from types import SimpleNamespace
    desired={'schema':1,'nodes':{'.':{'type':'subnet','parameters':{'gain':{'raw':'1'}},
        'inputs':[],'controls':'fixture controls'}, 'child':{'type':'null','parameters':{},'inputs':[]}}}
    fixture={'entry':{'version':'fixture','snapshot':'snapshot.json'},
             'files':{'snapshot.json':base64.b64encode(json.dumps(desired).encode()).decode()}}
    fake_node=SimpleNamespace(parm=lambda name:None)
    ops=SimpleNamespace(is_studio=False,node=lambda path:fake_node)
    with tempfile.TemporaryDirectory() as tmp:
        file=Path(tmp)/'fixture.json';file.write_text(json.dumps(fixture))
        with patch.object(rig,'artifact_file',return_value=file):
            for mutate in ('parameter','wiring','type','controls','user_data','delete','stale'):
                current=deepcopy(desired)
                if mutate=='parameter': current['nodes']['.']['parameters']['gain']['raw']='2'
                elif mutate=='wiring': current['nodes']['child']['inputs']=[['.',0]]
                elif mutate=='type': current['nodes']['child']['type']='box'
                elif mutate=='controls': current['nodes']['.']['controls']='changed controls'
                elif mutate=='user_data': current['nodes']['child']['user_data']={'script':'changed'}
                elif mutate=='delete': del current['nodes']['child']
                revision=rig.digest(current['nodes']) if mutate!='stale' else 'stale'
                with patch.object(rig,'snapshot',return_value=current):
                    try:
                        mac.verify_local_artifact(ops,'a'*32,'/obj/fixture',revision)
                        raise AssertionError('Authored drift accepted: '+mutate)
                    except ValueError: pass
                    if mutate=='parameter':
                        assert mac.verify_local_artifact(ops,'a'*32,'/obj/fixture',revision,['./gain'])['valid']
    async def schema():
        from houdini_session_tools.server import mcp
        tools={t.name:t for t in await mcp.list_tools()}
        assert {'get_local_connection_status','start_local_connection'} <= tools.keys()
        assert len(tools['edit_batch'].inputSchema['properties']['edits']['items']['oneOf']) == 19
        assert 'preserve_context' in tools['execute_python'].inputSchema['properties']
    asyncio.run(schema())
    print('PASS: typed schemas, timing merge, recovery diagnosis, offline publication guards/no studio calls')


def live():
    from houdini_session_tools.client import call_connection
    from houdini_session_tools.local_connection import start, status
    call=lambda method,**kwargs:call_connection('local',method,**kwargs)
    context=call('get_context')
    assert context['bridge_api_version']==3
    path=call('execute_python',code='''
import uuid
with hou.undos.disabler():
    root=hou.node('/obj').createNode('geo','__backlog_'+uuid.uuid4().hex[:8],run_init_scripts=False)
    root.setDisplayFlag(False)
    a=root.createNode('attribwrangle','GUIDE')
    a.parm('class').set('detail')
    a.parm('snippet').set('addpoint(0, set(1,0,0));')
result=root.path()
''')['result']['result']
    try:
        guide=path+'/GUIDE'
        revision=call('inspect_network',path=path)['revision']
        result=call('edit_batch',edits=[{'op':'box_create','path':path,'name':'guides','label':'Guides','members':['GUIDE'], 'color':[.2,.5,.8]}],
                    expected_revisions={path:revision})
        assert result['result']['timings']['cook_seconds']==0
        label=result['undo_label']
        boxes=call('execute_python',read_only=True,code=f"result=[b.name() for b in hou.node({path!r}).networkBoxes()]")['result']['result']
        assert boxes==['guides']
        call('undo_edit',expected_label=label)
        boxes=call('execute_python',read_only=True,code=f"result=[b.name() for b in hou.node({path!r}).networkBoxes()]")['result']['result']
        assert boxes==[]
        revision=call('inspect_network',path=path)['revision']
        try:
            call('edit_batch',edits=[{'op':'box_create','path':path,'name':'rollback','members':['GUIDE']},
                                   {'op':'box_members','path':path,'name':'rollback','members':['missing']}],expected_revisions={path:revision})
            raise AssertionError('Invalid box member accepted')
        except Exception as error:
            assert 'rolled back: True' in str(error)
        assert call('inspect_network',path=path)['revision']==revision
        inspected=call('inspect_snippets',paths=[guide])['nodes'][0]
        edited=call('edit_snippets',edits=[{'path':guide,'code':'addpoint(0, set(2,0,0));','expected_revision':inspected['revision']}])
        assert all(name in edited['timings'] for name in ('guard_seconds','edit_seconds','cook_seconds','queue_seconds','execution_seconds','serialization_seconds','roundtrip_seconds'))
        call('undo_edit',expected_label=edited['undo_label'])
        try:
            call('edit_snippets',edits=[{'path':guide,'code':'invalid vex !!!','expected_revision':inspected['revision']}])
            raise AssertionError('Invalid VEX accepted')
        except Exception as error:
            assert error.details['rolled_back'] and error.details['source_restored']
            assert 'cook_seconds' in error.details['timings']
        # Deliberately disturb frame, navigation and selection; default restores them.
        call('execute_python',code=f"hou.setFrame(1)\nhou.node({guide!r}).setSelected(True)\nfor pane in hou.ui.paneTabs():\n    if pane.type() in (hou.paneTabType.NetworkEditor,hou.paneTabType.SceneViewer): pane.setPwd(hou.node({path!r}))\nresult=True")
        after=call('get_context')
        for key in ('frame','selected','open_networks'):
            assert after[key]==context[key], key
        try:
            call('execute_python',code=f"hou.node({path!r}).createNode('null','PARTIAL')\nraise RuntimeError('intentional failure')")
            raise AssertionError('Python failure accepted')
        except Exception as error:
            assert error.details['rolled_back']
        assert path+'/PARTIAL' not in [n['path'] for n in call('inspect_network',path=path)['nodes']]
        call('execute_python',code=f"""
from houdini_session_tools.artist_context import preserve_artist_context
root=hou.node({path!r});guide=root.node('GUIDE')
with preserve_artist_context(hou), hou.undos.disabler():
    for node in hou.selectedNodes(): node.setSelected(False)
    guide.setSelected(True)
    pane=hou.ui.paneTabOfType(hou.paneTabType.NetworkEditor)
    pane.setPwd(root)
    with preserve_artist_context(hou):
        root.setName(root.name()+'_renamed')
        guide.setSelected(False)
        pane.setPwd(hou.node('/obj'))
    assert pane.pwd()==root and guide in hou.selectedNodes()
    root.setName({path.rsplit('/',1)[1]!r})
    sub=root.createNode('subnet','TEMP_PANE')
    pane.setPwd(sub)
    with preserve_artist_context(hou): sub.destroy()
    assert pane.pwd()==root
result=True
""")
        # Delete boxes without deleting their contents, then guarded one-step undo.
        revision=call('inspect_network',path=path)['revision']
        result=call('edit_batch',edits=[{'op':'box_create','path':path,'name':'x','members':['GUIDE']},
                      {'op':'box_update','path':path,'name':'x','label':'New','position':[0,0]},
                      {'op':'box_members','path':path,'name':'x','members':[],'mode':'set'},
                      {'op':'box_fit','path':path,'name':'x'},
                      {'op':'box_delete','path':path,'name':'x'}],expected_revisions={path:revision})
        assert call('inspect_snippets',paths=[guide])['nodes'][0]['code']==inspected['code']
        call('undo_edit',expected_label=result['undo_label'])
    finally:
        call('execute_python',code=f"with hou.undos.disabler(): hou.node({path!r}).destroy()\nresult=True")
    assert status()['status']=='running'
    # Stop only the local bridge; recovery remains alive. No scene/session reload.
    call('execute_python',code="from houdini_session_tools import bridge\nbridge.stop()\nresult=True")
    assert status()['status']=='stopped'
    assert start()['status']=='running'
    after=call('get_context')
    for key in ('frame','selected','open_networks','hip','objects'):
        assert after[key]==context[key], key
    print('PASS: native boxes/undo/rollback, snippet timing/errors, artist context, stopped-bridge recovery')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--live',action='store_true');args=parser.parse_args()
    unit()
    if args.live: live()
