"""Disposable Houdini checks for identity targets, native replacement and shape mode."""
import os
os.environ.setdefault('HOUDINI_SESSION_LEGACY_EDIT_TOOLS', '1')  # regression checks exercise retired edit tools
from pathlib import Path
import uuid


def check(hou):
    from houdini_session_tools.operations import Operations
    ops = Operations(hou, Path(__file__).resolve().parents[1])
    def batch(edits, revisions, **kwargs):
        return ops.edit_batch(edits=edits, expected_revisions=revisions, **kwargs)
    before = (hou.frame(), tuple(hou.selectedNodes()), hou.updateModeSetting())
    with hou.undos.disabler():
        root = hou.node('/obj').createNode('geo', '__refactor_checks_' + uuid.uuid4().hex[:8], run_init_scripts=False)
        root.setDisplayFlag(False)
        source = root.createNode('attribwrangle', 'SOURCE')
        source.parm('class').set('detail')
        source.parm('snippet').set('addpoint(0, set(1,0,0));')
        edited = root.createNode('attribwrangle', 'EDITED')
        edited.setInput(0, source)
        edited.parm('snippet').set('@P.x += 1;')
        out = root.createNode('null', 'OUT')
        out.setInput(0, edited)
    checks = []
    try:
        # Both direct and ancestor renames retain the original cook target identity.
        path, parent_path = edited.path(), root.path()
        result = batch([
            {'op': 'snippet', 'path': path, 'code': '@P.x += 2;'},
            {'op': 'rename', 'path': path, 'name': 'RENAMED'},
            {'op': 'rename', 'path': parent_path, 'name': root.name() + '_renamed'}],
            {path: ops.revision(edited), parent_path: ops.revision(root)}, cook_paths=[path, out.path()])
        assert result['result']['validated_paths'] == [edited.path(), out.path()], result
        assert all('/EDITED' not in row['path'] for row in result['result']['nodes'])
        assert edited.geometry().points()[0].position()[0] == 3
        ops.undo_edit(result['undo_label'])
        edited, out = root.node('EDITED'), root.node('OUT')
        created_path = root.path()+'/CREATED'
        result = batch([dict(op='create',parent=root.path(),type='null',name='CREATED'),
                        dict(op='rename',path=created_path,name='CREATED_RENAMED')],
                       {root.path():ops.revision(root)},cook_paths=[created_path])
        assert result['result']['validated_paths']==[root.path()+'/CREATED_RENAMED']
        ops.undo_edit(result['undo_label'])
        checks.append('direct/ancestor rename identity and undo')

        revision = ops.revision(edited)
        try:
            batch([{'op':'rename','path':edited.path(),'name':'BROKEN'},
                            {'op':'snippet','path':edited.path(),'code':'bad vex !!!'}],
                           {edited.path():revision}, cook_paths=[out.path()])
            raise AssertionError('Failed renamed cook accepted')
        except RuntimeError as error:
            assert error.rolled_back
        edited = root.node('EDITED')
        assert ops.revision(edited) == revision
        checks.append('renamed failed-cook rollback')

        path = edited.path()
        result = batch([{'op':'delete','path':path}], {path:ops.revision(edited)}, cook_paths=[path])
        assert result['result']['validated_paths'] == [] and result['result']['skipped_cook_targets'][0]['path'] == path
        ops.undo_edit(result['undo_label'])
        edited = root.node('EDITED')
        try:
            batch([{'op':'comment','path':path,'value':'must roll back'}],
                           {path:ops.revision(edited)}, cook_paths=[root.path()+'/TYPO'])
            raise AssertionError('Unknown target ignored')
        except RuntimeError as error:
            assert error.rolled_back
        assert not edited.comment()
        checks.append('deleted target reporting; unknown target rejection')
        with hou.undos.disabler():
            branch=root.createNode('subnet','BRANCH')
            child=branch.createNode('null','CHILD')
        child_path=child.path()
        result=batch([dict(op='delete',path=branch.path())],{branch.path():ops.revision(branch)},cook_paths=[child_path])
        assert result['result']['skipped_cook_targets'][0]['path']==child_path
        ops.undo_edit(result['undo_label'])
        branch=root.node('BRANCH')
        try:
            batch([dict(op='replace_type',path=branch.path(),type='null')],{branch.path():ops.revision(branch)},cook_paths=[branch.path()])
            raise AssertionError('Children silently discarded')
        except RuntimeError as error: assert error.rolled_back
        assert branch.node('CHILD') is not None

        with hou.undos.disabler():
            original = root.createNode('null', 'REPLACE_ME')
            original.setInput(0, source)
            out.setInput(0, original)
            original.addSpareParmTuple(hou.FloatParmTemplate('gain', 'Gain', 1))
            original.addSpareParmTuple(hou.FloatParmTemplate('offset', 'Offset', 3))
            original.addSpareParmTuple(hou.StringParmTemplate('note', 'Note', 1))
            key = hou.Keyframe(); key.setFrame(1); key.setValue(2)
            original.parm('gain').setKeyframe(key)
            key2 = hou.Keyframe(); key2.setFrame(12); key2.setValue(3)
            original.parm('gain').setKeyframe(key2)
            original.parm('gain').setKeyframeExtrapolation(False, hou.parmExtrapolate.Cycle)
            original.parmTuple('offset').set((4, 5, 6))
            original.parm('offsety').setExpression('ch("gain")')
            original.parm('note').set('$HIP/raw-text')
            original.parm('note').lock(True)
            original.setPosition(hou.Vector2(3, 4))
            original.setColor(hou.Color(.2, .4, .6))
            original.setComment('Replacement presentation')
            box = root.createNetworkBox('replacement'); box.addItem(original)
            reference = root.createNode('attribwrangle', 'REFERENCE')
            reference.setInput(0, out)
            reference.parm('snippet').set('@P.y += chf("../REPLACE_ME/gain");')
        path = original.path()
        revision = ops.revision(original)
        try:
            ops.apply_edits([dict(op='replace_type',path=path,type='xform')])
            raise AssertionError('Unguarded replacement accepted')
        except ValueError as error: assert 'pre-edit revision' in str(error)
        values = [k.asCode() for k in original.parm('gain').keyframes()]
        result = batch([{'op':'replace_type','path':path,'type':'xform',
                                 'preserve_controls':['gain','note'], 'parameter_map':{'offset':'t'}}],
                               {path:revision}, cook_paths=[path,reference.path()])
        replacement = root.node('REPLACE_ME')
        assert replacement.type().name() == 'xform'
        assert [k.asCode() for k in replacement.parm('gain').keyframes()] == values
        assert replacement.parm('gain').keyframeExtrapolation(False) == hou.parmExtrapolate.Cycle
        assert replacement.parm('ty').expression() == 'ch("gain")'
        assert replacement.parm('note').rawValue() == '$HIP/raw-text' and replacement.parm('note').isLocked()
        assert out.input(0) == replacement and replacement.input(0) == source
        assert replacement in box.nodes()
        assert tuple(replacement.position()) == (3,4) and replacement.comment() == 'Replacement presentation'
        assert abs(reference.geometry().points()[0].position()[0]-5) < 1e-6
        assert reference.parm('snippet').rawValue().find('../REPLACE_ME/gain') >= 0
        ops.undo_edit(result['undo_label'])
        original = root.node('REPLACE_ME')
        assert original.type().name() == 'null' and ops.revision(original) == revision
        checks.append('replacement controls/keys/expression/locks/wiring/box/presentation/reference/undo')
        for edit in [dict(op='replace_type',path=path,type='xform',input_map={0:99999}),
                     dict(op='replace_type',path=path,type='null'),
                     dict(op='replace_type',path=path,type='xform',preserve_controls=['gain'],parameter_map={'offset':'scale'})]:
            try:
                batch([edit], {path:ops.revision(original)}, cook_paths=[path])
                raise AssertionError('Incompatible replacement accepted')
            except RuntimeError as error:
                assert error.rolled_back
            original = root.node('REPLACE_ME')
            assert ops.revision(original) == revision
        with hou.undos.disabler():
            original.addSpareParmTuple(hou.FloatParmTemplate('scale','Scale',1))
        try:
            batch([dict(op='replace_type',path=path,type='xform',preserve_controls=['scale'])],
                  {path:ops.revision(original)},cook_paths=[path])
            raise AssertionError('Native control collision accepted')
        except RuntimeError as error: assert error.rolled_back
        with hou.undos.disabler(): original.removeSpareParmTuple(original.parmTuple('scale'))
        revision=ops.revision(original)
        try:
            batch([dict(op='replace_type',path=path,type='xform',preserve_controls=['gain']),
                            dict(op='snippet',path=reference.path(),code='bad vex !!!')],
                           {path:revision, reference.path():ops.revision(reference)}, cook_paths=[reference.path()])
            raise AssertionError('Failed replacement batch accepted')
        except RuntimeError as error:
            assert error.rolled_back
        assert root.node('REPLACE_ME').type().name() == 'null'
        checks.append('incompatible replacement and downstream-error rollback')
        # Replacement invalidates HOM wrappers: selection must follow it or restored undo.
        original=root.node('REPLACE_ME')
        with hou.undos.disabler(): original.setSelected(True)
        result=batch([dict(op='replace_type',path=path,type='xform',preserve_controls=['gain'])],
                     {path:ops.revision(original)},cook_paths=[path])
        assert root.node('REPLACE_ME') in hou.selectedNodes()
        ops.undo_edit(result['undo_label'])
        original=root.node('REPLACE_ME')
        with hou.undos.disabler(): original.setSelected(True)
        try:
            batch([dict(op='replace_type',path=path,type='xform',preserve_controls=['gain']),
                   dict(op='snippet',path=reference.path(),code='bad vex !!!')],
                  {path:ops.revision(original),reference.path():ops.revision(reference)},cook_paths=[reference.path()])
            raise AssertionError('Failed selected replacement accepted')
        except RuntimeError: pass
        assert root.node('REPLACE_ME') in hou.selectedNodes()
        with hou.undos.disabler():
            for node in hou.selectedNodes(): node.setSelected(False)
            for node in before[1]: node.setSelected(True)
        checks.append('selection follows replacement and failed-replacement undo')

        # Same square surface, different topology. A new bulge shares the same bounds.
        with hou.undos.disabler():
            left = root.createNode('attribwrangle','SQUARE')
            right = root.createNode('attribwrangle','TRIANGULATED')
            header = 'int a=addpoint(0,{0,0,0});int b=addpoint(0,{1,0,0});int c=addpoint(0,{1,1,0});int d=addpoint(0,{0,1,0});'
            for node in (left,right): node.parm('class').set('detail')
            left.parm('snippet').set(header+'addprim(0,"poly",a,b,c,d);')
            right.parm('snippet').set(header+'int e=addpoint(0,{.5,.5,0});addprim(0,"poly",a,b,e);addprim(0,"poly",b,c,e);addprim(0,"poly",c,d,e);addprim(0,"poly",d,a,e);')
            # VEX queries input rather than geometry being authored: use primitive tag SOPs.
            tagged=[]
            for node in (left,right):
                label=root.createNode('attribwrangle',node.name()+'_PATH')
                label.setInput(0,node);label.parm('class').set('primitive');label.parm('snippet').set('s@path="/shape";')
                tagged.append(label)
        pair=[{'left':tagged[0].path(),'right':tagged[1].path()}]
        exact=ops.compare_frames(pair,[before[0]],attributes=['P'])
        assert not exact['matches']
        shaped=ops.compare_frames(pair,[before[0]],comparison_mode='shape',shape_samples=64,tolerance=1e-5)
        assert shaped['matches'] and shaped['frames'][0]['comparisons'][0]['topology_changed'], shaped
        full_triangles = right.parm('snippet').rawValue()
        with hou.undos.disabler():
            right.parm('snippet').set(full_triangles.replace('addprim(0,"poly",a,b,e);',''))
        hole=ops.compare_frames(pair,[before[0]],comparison_mode='shape',shape_samples=64,tolerance=1e-5)
        assert not hole['matches']
        element=hole['frames'][0]['comparisons'][0]['elements'][0]
        assert element['bounds_difference']==0 and element['left_to_right']['maximum']>.01, hole
        with hou.undos.disabler(): right.parm('snippet').set(full_triangles)
        baseline=ops.capture_geometry_baseline(paths=[tagged[1].path()],frames=[before[0]],attributes=['P'])['baseline']
        with hou.undos.disabler(): right.parm('snippet').set(right.parm('snippet').rawValue().replace('{.5,.5,0}','{.5,.5,.1}'))
        assert not ops.compare_geometry_baseline(baseline=baseline,comparison_mode='shape',release=True,tolerance=.01)['matches']
        with hou.undos.disabler():
            right.parm('snippet').set(right.parm('snippet').rawValue().replace('{.5,.5,.1}','{.5,.5,0}'))
            tagged[1].parm('snippet').set('s@path="/different";')
        assert not ops.compare_frames(pair,[before[0]],comparison_mode='shape')['matches']
        assert ops.compare_frames(pair,[before[0]],comparison_mode='shape',group_attribute=None,tolerance=1e-5)['matches']
        from houdini_session_tools.shape_comparison import compare_shape, validate_options
        empty=hou.Geometry()
        assert compare_shape(hou,empty,empty,1e-6)[0]['matches']
        points=hou.Geometry();points.createPoint().setPosition((1,2,3))
        assert compare_shape(hou,points,points,1e-6,group_attribute=None)[0]['matches']
        for mode,samples,group in [('typo',64,'path'),('shape',1,'path'),('shape',64,'')]:
            try:
                validate_options(mode,samples,group)
                raise AssertionError('Invalid shape option accepted')
            except ValueError: pass
        checks.append('retessellation accepted; same-bounds hole/deformation/element changes rejected; baseline/empty/point mode')
    finally:
        with hou.undos.disabler(): root.destroy()
    assert (hou.frame(), tuple(hou.selectedNodes()), hou.updateModeSetting()) == before
    return {'passed':True,'checks':checks,'artist_context_restored':True}
