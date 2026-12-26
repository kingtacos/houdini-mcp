"""Disposable Houdini 21 checks. Preserve frame, selection, network and update mode."""
import json
import tempfile
import uuid
from pathlib import Path
import hou
from houdini_session_tools.operations import Operations
from houdini_session_tools.rig import BASELINE_KEY, VERSION_KEY, snapshot, unpack, digest


def run(root):
    ops = Operations(hou, root)
    before = (hou.frame(), tuple(hou.selectedNodes()), hou.updateModeSetting())
    container = None
    try:
        with hou.undos.disabler():
            hou.setUpdateMode(hou.updateMode.Manual)
            container = hou.node('/obj').createNode('subnet', '__rig_check_' + uuid.uuid4().hex[:8])
            reference = container.createNode('geo', 'REFERENCE', run_init_scripts=False)
            control = reference.createNode('null', 'CONTROL')
            control.addSpareParmTuple(hou.FloatParmTemplate('gain', 'Gain', 1, default_value=(1,)))
            control.addSpareParmTuple(hou.FloatParmTemplate('motion', 'Motion', 1))
            for frame, value in ((1, 0), (10, 1)):
                key = hou.Keyframe(); key.setFrame(frame); key.setValue(value)
                control.parm('motion').setKeyframe(key)
            reference.setUserData(VERSION_KEY, 'published-v1')
            reference.setUserData('houdini_effects_library_tool', 'test_rig')
            wrangle = reference.createNode('attribwrangle', 'VEX')
            wrangle.parm('snippet').set('f@gain = ch("../CONTROL/gain");')
            wrangle.setInput(0, control)
            subnet = reference.createNode('subnet', 'NESTED')
            indirect = subnet.createNode('null', 'INDIRECT')
            indirect.setInput(0, subnet.indirectInputs()[0])
            artist = hou.copyNodesTo((reference,), container)[0]
            artist.setName('ARTIST')
            ops.capture_rig_baseline(artist.path(), reference.path())
            assert not ops.review_rig_changes(artist.path())['changed']
            authored = snapshot(ops, artist.path())['nodes']['CONTROL']['parameters']['motion']
            assert len(authored['keys']) == 2 and 'raw' not in authored
            artist.node('CONTROL').parm('gain').set(2)
            artist.node('VEX').parm('snippet').set('f@gain = 2 * ch("../CONTROL/gain");')
            reference.node('CONTROL').parm('gain').set(3)
            review = ops.review_rig_changes(artist.path(), reference.path())
            assert review['total_conflicts'] == 1, review
            assert review['total_changes'] == 2, review
            paged = ops.review_rig_changes(artist.path(), limit=1)
            assert paged['next_offset'] == 1
            reference.node('VEX').destroy()
            review = ops.review_rig_changes(artist.path(), reference.path())
            assert review['total_conflicts'] == 2, review
            target = {'repository': 'artist/effects', 'branch': 'main', 'head': 'old',
                      'manifest': {'schema': 1, 'tools': [{'id': 'test_rig', 'version': 'published-v1'}]}}
            prepared = ops.stage_rig_publish(artist.path(), target, 'test_rig', 'Test', '', review['revision'])
            package = json.loads((Path(root) / '.runtime/rig_exports' / (prepared['artifact'] + '.json')).read_text())
            import base64
            namespace = {'__name__': 'check_published_builder'}
            exec(base64.b64decode(package['files'][package['entry']['path']]), namespace)
            rebuilt = namespace['build'](container)
            assert not ops.review_rig_changes(rebuilt.path())['changed']
            assert unpack(rebuilt.userData(BASELINE_KEY))['version'] == prepared['version']
            artist.node('CONTROL').parm('gain').set(4)
            from houdini_session_tools.rig import validate_artifact
            try:
                validate_artifact(ops, prepared['artifact'])
                raise AssertionError('Stale artifact accepted')
            except ValueError:
                pass
            for file in (Path(root) / '.runtime/rig_exports').glob(prepared['artifact'] + '*'):
                file.unlink()
            return {'passed': True, 'checks': ['relative paths', 'parameter and VEX edits', 'three-way conflicts',
                                             'delete versus edit', 'pagination', 'builder baseline roundtrip',
                                             'authored animation keys', 'stale preparation'], 'frame': hou.frame()}
    finally:
        with hou.undos.disabler():
            if container is not None:
                container.destroy()
            hou.setUpdateMode(before[2])
        assert hou.frame() == before[0]
        assert tuple(hou.selectedNodes()) == before[1]
