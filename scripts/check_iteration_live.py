"""Small live checks using disposable local geometry; never saves or captures images."""
import os
os.environ.setdefault('HOUDINI_SESSION_LEGACY_EDIT_TOOLS', '1')  # regression checks exercise retired edit tools
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools.client import call_connection


def run():
    def call(method, **kwargs):
        return call_connection('local', method, **kwargs)
    context = call('get_context')
    created = call('execute_python', code='''
import uuid
with hou.undos.disabler():
    root=hou.node('/obj').createNode('geo','__iteration_'+uuid.uuid4().hex[:8],run_init_scripts=False)
    root.setDisplayFlag(False)
    a=root.createNode('attribwrangle','GUIDE')
    a.parm('class').set('detail')
    a.parm('snippet').set('addpoint(0, set(1,0,0));')
    b=root.createNode('attribwrangle','MOVE')
    b.parm('snippet').set('@P.x += 1;')
    b.setInput(0,a)
result=root.path()
''')['result']['result']
    try:
        a, b = created+'/GUIDE', created+'/MOVE'
        focus=call('inspect_focus',root=created,names=['MOVE'],neighbors=1)
        assert {n['path'] for n in focus['nodes']} == {a,b}
        baseline=call('capture_geometry_baseline',paths=[b],frames=[1,2],attributes=['P'])['baseline']
        revisions={n['path']:n['revision'] for n in focus['nodes']}
        result=call('edit_batch',edits=[{'op':'connect','path':b,'input':0,'source':a},
                       {'op':'snippet','path':b,'code':'@P.x += 2;'}],expected_revisions={b:revisions[b]},cook_paths=[b])
        assert not call('compare_geometry_baseline',baseline=baseline,release=True)['matches']
        focus=call('inspect_focus',root=created,names=['MOVE'],neighbors=0)
        before=focus['nodes'][0]
        try:
            call('edit_batch',edits=[{'op':'connect','path':b,'input':0,'source':None},
                   {'op':'snippet','path':b,'code':'invalid vex syntax;'}],expected_revisions={b:before['revision']},cook_paths=[b])
            raise AssertionError('Invalid VEX accepted')
        except Exception as error:
            assert 'rolled back: True' in str(error), str(error)
        after=call('inspect_focus',root=created,names=['MOVE'],neighbors=0)['nodes'][0]
        assert after['revision']==before['revision'], 'Rollback changed wiring or source'
        print({'passed':True,'checks':['focused graph','geometry baseline','mixed edits','whole-batch rollback'],
               'edit_seconds':result['result']['seconds']})
    finally:
        call('execute_python',code=f"with hou.undos.disabler(): hou.node({created!r}).destroy()\nresult=True")
        restored = call('get_context')
        for key in ('frame', 'selected', 'open_networks'):
            assert context[key] == restored[key], 'Artist context changed: ' + key


if __name__ == '__main__':
    run()
