"""Run inside Houdini 21: focused snippet/comparison checks on disposable geometry."""
import os
os.environ.setdefault('HOUDINI_SESSION_LEGACY_EDIT_TOOLS', '1')  # regression checks exercise retired edit tools
import math
import uuid
from pathlib import Path

import hou
from houdini_session_tools.operations import Operations
from houdini_session_tools.errors import error_details


def check():
    operations = Operations(hou, Path(__file__).resolve().parents[1])
    before = (hou.frame(), tuple(hou.selectedNodes()), hou.updateModeSetting(), tuple(hou.undos.undoLabels()))
    source = '''
int a = addpoint(0, set(@Frame * chf("gain"), 0, 0));
int b = addpoint(0, set(0, 1, 0));
int line = addprim(0, "polyline", a, b);
addvertexattrib(0, "uv", set(0, 0, 0));
setvertexattrib(0, "uv", line, 0, set(0, 0, 0));
setvertexattrib(0, "uv", line, 1, set(0, 1, 0));
setpointattrib(0, "id", a, 12);
setprimattrib(0, "name", line, "guide");
setdetailattrib(0, "weight", 0.25);
'''
    with hou.undos.disabler():
        network = hou.node('/obj').createNode('geo', 'iteration_check_' + uuid.uuid4().hex[:8], run_init_scripts=False)
        network.setDisplayFlag(False)
        try:
            nodes = []
            for name in ('REFERENCE', 'EDITED'):
                node = network.createNode('attribwrangle', name)
                node.parm('class').set('detail')
                node.addSpareParmTuple(hou.FloatParmTemplate('gain', 'Gain', 1, default_value=(2,)))
                node.parm('snippet').set(source)
                nodes.append(node)
            left, right = nodes
            paths = [node.path() for node in nodes]
            pairs = [{'left': paths[0], 'right': paths[1]}]
            attributes = ['P', 'uv', 'id', 'name', 'weight']
            report = operations.inspect_snippets(paths)
            assert report['nodes'][1]['code'] == source
            assert {'class', 'gain'} <= {p['name'] for p in report['nodes'][1]['controls']}
            revision = report['nodes'][1]['revision']
            unchanged = operations.compare_frames(pairs, [10, 12], attributes=attributes)
            assert unchanged['matches'] and unchanged['comparisons'] == 2, unchanged
            success = operations.edit_snippets([{'path': right.path(), 'code': source + '\n// Readable comment\n',
                                                'expected_revision': revision}], cook_paths=paths)
            assert success['result']['changes'][0]['diff'].find('+// Readable comment') >= 0
            assert success['result']['diagnostics'] == []
            assert operations.compare_frames(pairs, [10], attributes=attributes)['matches']
            try:
                operations.edit_snippets([{'path': right.path(), 'code': source, 'expected_revision': revision}])
                raise AssertionError('Stale source edit accepted')
            except ValueError as error:
                assert 'changed since inspection' in str(error)
            good = right.parm('snippet').rawValue()
            current_revision = operations.revision(right)
            try:
                operations.edit_snippets([{'path': right.path(), 'code': 'this is not valid vex !!!',
                                          'expected_revision': current_revision}])
                raise AssertionError('Invalid VEX accepted')
            except RuntimeError as error:
                details = error_details(error)
                assert details['source_restored'] and details['diagnostics'][0]['errors'], details
            assert right.parm('snippet').rawValue() == good
            assert operations.revision(right) == current_revision
            # A failure later in the batch restores all edited source, even with undo disabled.
            try:
                operations.edit_snippets([
                    {'path': left.path(), 'code': source + '\n// First edit\n',
                     'expected_revision': operations.revision(left)},
                    {'path': right.path(), 'code': 'bad vex !!!', 'expected_revision': current_revision}])
                raise AssertionError('Invalid batch accepted')
            except RuntimeError:
                assert left.parm('snippet').rawValue() == source and right.parm('snippet').rawValue() == good
            # Attribute values compare across all geometry classes, not just point positions.
            right.parm('snippet').set(source.replace('set(0, 1, 0));\nsetpointattrib',
                                                     'set(0, 0.5, 0));\nsetpointattrib'))
            mismatch = operations.compare_frames(pairs, [10], attributes=attributes, max_differences=1)
            assert not mismatch['matches']
            row = mismatch['frames'][0]['comparisons'][0]
            assert row['changed_attributes'] == ['vertex:uv'] and not row['topology_changed'], row
            assert mismatch['differences'][0]['attribute'] == 'uv' and row['max_numeric_difference'] == 0.5
            right.parm('snippet').set(source.replace('"guide"', '"other"').replace('0.25', '0.5'))
            mismatch = operations.compare_frames(pairs, [10], attributes=attributes)
            assert mismatch['frames'][0]['comparisons'][0]['changed_attributes'] == ['primitive:name', 'detail:weight']
            right.parm('snippet').set(source)
            right.parm('gain').setExpression('ch("../REFERENCE/gain")')
            mismatch = operations.compare_frames(pairs, [10], overrides={right.parm('gain').path(): 3})
            assert not mismatch['matches'] and right.parm('gain').getReferencedParm() == left.parm('gain')
            assert left.parm('gain').eval() == 2
            right.parm('snippet').set('this is not valid vex !!!')
            failure = operations.compare_frames(pairs, [10])
            assert not failure['matches'] and 'diagnostics' in failure['frames'][0]['comparisons'][0]
            assert 'geometry' not in failure['frames'][0]['comparisons'][0]['diagnostics']['left']
            from houdini_session_tools.comparison import value_difference
            assert value_difference([0.0], [1e-7], 1e-6)[0] is None
            assert value_difference([1], [2], 10)[0] is not None
            assert value_difference([math.nan], [math.nan], 1e-6)[0]['reason'] == 'nonfinite'
            hou.setUpdateMode(hou.updateMode.Manual)
            right.parm('snippet').set(source)
            assert operations.compare_frames(pairs, [10])['matches']
            assert hou.updateModeSetting() == hou.updateMode.Manual
            hou.setUpdateMode(before[2])
        finally:
            network.destroy()
    after = (hou.frame(), tuple(hou.selectedNodes()), hou.updateModeSetting(), tuple(hou.undos.undoLabels()))
    assert after == before, (before, after)
    return {'passed': True, 'checks': ['batched source + controls', 'stale revisions', 'readable diffs',
        'invalid VEX + batch source restoration', 'frame comparisons', 'vertex UVs', 'primitive strings',
        'detail values', 'reference restoration', 'structured cook failures', 'numeric tolerance',
        'nonfinite values', 'Manual-mode comparisons', 'artist context and undo history preserved']}
