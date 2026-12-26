"""Run in Houdini: disposable geometry only, no artist-effect playback."""
import hou
import uuid
from pathlib import Path
from houdini_session_tools.operations import Operations
from houdini_session_tools.sampling import temporary_state


def check():
    operations = Operations(hou, Path(__file__).resolve().parents[1])
    before = (hou.frame(), tuple(hou.selectedNodes()), hou.updateModeSetting(), tuple(hou.undos.undoLabels()))
    with hou.undos.disabler():
        network = hou.node('/obj').createNode('geo', 'workflow_check_' + uuid.uuid4().hex[:8], run_init_scripts=False)
        network.setDisplayFlag(False)
        try:
            driver = network.createNode('null', 'DRIVER')
            driver.addSpareParmTuple(hou.FloatParmTemplate('gain', 'Gain', 1, default_value=(2,)))
            guide = network.createNode('attribwrangle', 'GUIDE')
            guide.parm('class').set('detail')
            guide.addSpareParmTuple(hou.FloatParmTemplate('gain', 'Gain', 1))
            guide.parm('gain').setExpression('ch("../DRIVER/gain")')
            guide.parm('snippet').set('''
                int a=addpoint(0,set(@Frame*chf("gain"),0,0));
                int b=addpoint(0,set(0,1,0));
                int line=addprim(0,"polyline",a,b);
                addvertexattrib(0,"uv",set(0,0,0));
                setvertexattrib(0,"uv",line,0,set(0,0,0));
                setvertexattrib(0,"uv",line,1,set(0,1,0));
            ''')
            info=operations.inspect_nodes([guide.path()], ['gain'])
            assert len(info['nodes'])==1 and 'folders' not in info['nodes'][0]
            assert info['nodes'][0]['parameters'][0]['reference']==driver.parm('gain').path()
            original=guide.parm('gain').expression()
            rows=operations.inspect_frames([guide.path()], [10,12,10], samples=1,
                                          overrides={guide.parm('gain').path():3})['frames']
            assert all(row['nodes'][0].get('samples') for row in rows), rows
            assert [r['nodes'][0]['samples'][0]['attributes']['P'][0] for r in rows]==[30,36,30]
            assert rows[0]['nodes'][0]['position_hash']==rows[2]['nodes'][0]['position_hash']
            assert rows[0]['nodes'][0]['position_hash']!=rows[1]['nodes'][0]['position_hash']
            assert rows[0]['nodes'][0]['topology_hash']==rows[1]['nodes'][0]['topology_hash']
            assert rows[0]['nodes'][0]['attributes']['vertex']==['uv']
            assert rows[0]['nodes'][0]['finite_positions']
            assert guide.parm('gain').expression()==original and driver.parm('gain').eval()==2
            assert hou.frame()==before[0] and hou.updateModeSetting()==before[2]
            hou.setUpdateMode(hou.updateMode.Manual)
            manual=operations.inspect_frames([guide.path()],[10],samples=1)
            assert manual['frames'][0]['nodes'][0]['samples'][0]['attributes']['P']==[20,0,0]
            assert hou.updateModeSetting()==hou.updateMode.Manual
            hou.setUpdateMode(before[2])
            # Animated controls retain all their keys, not just their current value.
            keys=[]
            for frame,value in [(1,2),(12,4)]:
                key=hou.Keyframe();key.setFrame(frame);key.setValue(value);keys.append(key)
            driver.parm('gain').setKeyframes(keys)
            original_keys=[k.asCode() for k in driver.parm('gain').keyframes()]
            operations.inspect_frames([guide.path()],[10],overrides={driver.parm('gain').path():7})
            assert [k.asCode() for k in driver.parm('gain').keyframes()]==original_keys
            # Deliberately fail inside the temporary state and verify restoration.
            try:
                with temporary_state(hou, {guide.parm('gain').path():9}):
                    hou.setFrame(999)
                    raise ValueError('Deliberate sample failure')
            except ValueError:
                pass
            assert guide.parm('gain').expression()==original and hou.frame()==before[0]
            # Individual node failures are structured and do not prevent restoration.
            inspect=operations.inspect_geometry
            def fail(*args, **kwargs): raise RuntimeError('Deliberate cook failure')
            operations.inspect_geometry=fail
            failure=operations.inspect_frames([guide.path()], [20], overrides={guide.parm('gain').path():9})
            operations.inspect_geometry=inspect
            assert failure['frames'][0]['nodes'][0]['error']['message']=='Deliberate cook failure'
            assert guide.parm('gain').expression()==original and hou.frame()==before[0]
            for overrides in [{guide.path()+'/missing':4}, {guide.parm('gain').path():float('nan')}]:
                try:
                    operations.inspect_frames([guide.path()],[30],overrides=overrides)
                    raise AssertionError('Invalid override accepted')
                except ValueError:
                    pass
            assert guide.parm('gain').expression()==original
            result=operations.execute_python('result = hou.frame()', read_only=True)
            assert 'undo_label' not in result and result['result']['result']==before[0]
        finally:
            network.destroy()
    after=(hou.frame(), tuple(hou.selectedNodes()), hou.updateModeSetting(), tuple(hou.undos.undoLabels()))
    assert after==before, (before, after)
    return {'passed':True, 'checks':['compact summaries','frame sampling','UV class','hashes',
                                    'reference/keyframe restoration','Manual-mode sampling','failure restoration','invalid overrides',
                                    'read-only Python','frame/selection/update mode/undo preserved']}
