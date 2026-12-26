"""Run in Houdini 21: attribute summaries and folder editing on disposable nodes."""
import os
os.environ.setdefault('HOUDINI_SESSION_LEGACY_EDIT_TOOLS', '1')  # regression checks exercise retired edit tools
import uuid
from pathlib import Path


def check():
    import hou
    from houdini_session_tools.operations import Operations
    from houdini_session_tools.sampling import temporary_state
    from houdini_session_tools.geometry_stats import summarize_values, UNIQUE_LIMIT
    operations = Operations(hou, Path(__file__).resolve().parents[1])
    before = (hou.frame(), tuple(hou.selectedNodes()), hou.updateModeSetting(), tuple(hou.undos.undoLabels()))
    with hou.undos.disabler(), temporary_state(hou, {}):
        network = hou.node('/obj').createNode('geo', '__stats_controls_' + uuid.uuid4().hex[:8], run_init_scripts=False)
        network.setDisplayFlag(False)
        try:
            points = network.createNode('attribwrangle', 'POINTS')
            points.parm('class').set('detail')
            points.parm('snippet').set('''
                for (int i=0; i<6; i++) {
                    int p=addpoint(0,set(i,0,0));
                    setpointattrib(0,"pscale",p,float(i%3),"set");
                    setpointattrib(0,"v",p,i<4?set(i+1,0,0):set(0,i+1,0),"set");
                    setpointattrib(0,"tag",p,i<4?"chip":"dot","set");
                }
                int face=addprim(0,"polyline",0,1,2);
                addvertexattrib(0,"uv",set(0,0,0));
                setvertexattrib(0,"uv",face,0,set(0,0,0),"set");
                setvertexattrib(0,"uv",face,1,set(0.5,0,0),"set");
                setvertexattrib(0,"uv",face,2,set(1,0,0),"set");
                setprimattrib(0,"path",face,"/test/chips","set");
                setdetailattrib(0,"gain",2.0,"set");
            ''')
            stats = operations.inspect_geometry(points.path(), samples=0,
                statistics=['point:pscale', 'v', 'point:tag', 'vertex:uv', 'primitive:path', 'detail:gain', 'missing'])['statistics']
            rows = {(row['class'], row['name']): row for row in stats['attributes']}
            assert rows['point', 'pscale']['min'] == 0 and rows['point', 'pscale']['max'] == 2
            assert rows['point', 'pscale']['zero_count'] == 2
            assert rows['point', 'v']['unique_count'] == 6
            assert rows['point', 'v']['directions']['unique_count'] == 2
            assert rows['point', 'v']['directions']['most_common'][0]['count'] == 4
            assert rows['point', 'tag']['most_common'][0] == {'value': 'chip', 'count': 4}
            assert rows['vertex', 'uv']['count'] == 3 and rows['primitive', 'path']['count'] == 1
            assert rows['detail', 'gain']['min'] == 2 and stats['missing'] == ['missing']
            frames = operations.inspect_frames([points.path()], [3, 4], digest=False, statistics=['pscale'])
            assert all(row['nodes'][0]['statistics']['attributes'][0]['zero_count'] == 2 for row in frames['frames'])
            empty = network.createNode('null', 'EMPTY')
            assert operations.inspect_geometry(empty.path(), samples=0, statistics=['P'])['statistics']['attributes'][0]['count'] == 0
            nonfinite = summarize_values([0, 2, float('nan'), float('inf')], 1, True)
            assert nonfinite['nonfinite_count'] == 2 and nonfinite['zero_count'] == 1 and nonfinite['max'] == 2
            capped = summarize_values(range(UNIQUE_LIMIT + 20), 1, True)
            assert capped['count'] == UNIQUE_LIMIT + 20 and capped['unique_count_is_lower_bound']

            node = network.createNode('null', 'CONTROLS')
            operations.add_controls(node, [{'name': 'gain', 'type': 'float', 'default': 2},
                                           {'name': 'animated', 'type': 'float'},
                                           {'name': 'linked', 'type': 'float'},
                                           {'name': 'offset', 'type': 'vector', 'default': [1, 2, 3]}], ['Main', 'Shape'])
            node.parm('gain').set(7)
            node.parm('linked').setExpression('ch("gain")')
            key = hou.Keyframe(); key.setFrame(3); key.setValue(8)
            node.parm('animated').setKeyframe(key)
            node.parm('gain').lock(True)
            original_keys = [k.asCode() for k in node.parm('animated').keyframes()]
            revision = operations.revision(node)
            operations.apply_edits([
                {'op': 'move_controls', 'path': node.path(), 'names': ['gain', 'animated', 'linked', 'offset'],
                 'folder': ['Main', 'Animation'], 'create_folder': True},
                {'op': 'add_controls', 'path': node.path(), 'controls': [{'name': 'gain', 'label': 'Strength', 'max': 20}]},
                {'op': 'rename_folder', 'path': node.path(), 'folder': ['Main', 'Animation'], 'label': 'Motion'}
            ], {node.path(): revision})
            assert node.parm('gain').eval() == 7 and node.parm('gain').isLocked()
            assert node.parm('linked').expression() == 'ch("gain")' and node.parm('linked').eval() == 7
            assert [k.asCode() for k in node.parm('animated').keyframes()] == original_keys
            assert node.parmTuple('offset').eval() == (1, 2, 3)
            assert node.parm('gain').containingFolders() == ('Main', 'Motion')
            assert operations.revision(node) != revision, 'Folder/UI changes were absent from revision'
            try:
                operations.apply_edits([{'op': 'set_parms', 'path': node.path(), 'values': {'linked': 1}}],
                                       {node.path(): revision})
                raise AssertionError('Stale control revision accepted')
            except ValueError as error:
                assert 'changed since inspection' in str(error)
            info = operations.inspect_node(node.path(), parameters=[])
            assert any(folder['path'] == ['Main', 'Motion'] for folder in info['folders'])
            # Upsert an existing control into a folder, preserving its expression.
            operations.add_controls(node, [{'name': 'linked', 'help': 'Referenced strength'}], ['Main', 'Shape'])
            assert node.parm('linked').expression() == 'ch("gain")'
            from houdini_session_tools.controls import move_controls, folder_indices
            before_schema = node.parmTemplateGroup().asDialogScript()
            try:
                move_controls(hou, node, ['linked'], ['Main', 'Typo'])
                raise AssertionError('Missing folder accepted')
            except ValueError as error:
                assert 'Folder not found' in str(error)
            assert before_schema == node.parmTemplateGroup().asDialogScript()
            try:
                operations.add_controls(node, [{'name': 'gain', 'type': 'vector'}], None)
                raise AssertionError('Type change accepted')
            except ValueError:
                pass
            group = node.parmTemplateGroup()
            group.append(hou.FolderParmTemplate('dup_a', 'Duplicate'))
            group.append(hou.FolderParmTemplate('dup_b', 'Duplicate'))
            try:
                folder_indices(hou, group, ['Duplicate'])
                raise AssertionError('Ambiguous folder accepted')
            except ValueError as error:
                assert 'Ambiguous' in str(error)
        finally:
            network.destroy()
    after = (hou.frame(), tuple(hou.selectedNodes()), hou.updateModeSetting(), tuple(hou.undos.undoLabels()))
    assert before == after, 'Artist context changed'
    return {'passed': ['four attribute classes', 'direction distributions', 'zeros and nonfinite values',
                       'empty geometry and missing attributes', 'bounded distributions', 'frame inspection',
                       'nested folder creation and inspection', 'move, rename and metadata edits',
                       'values, expressions, keys, tuples and locks preserved', 'invalid folder/type rejection',
                       'artist context preserved']}


if __name__ == '__main__':
    print(check())
