"""Run in Houdini 21 on disposable nodes: F64–F68 hardening (multiparm fields, interface
restore, stable revisions, in-batch VEX checks, callback reporting). No geometry cooks
except the compile-only VEX check. Undo must be enabled (rollback is exercised)."""
import uuid
from pathlib import Path


def expect_error(action, *fragments):
    try:
        action()
    except Exception as error:
        text = str(error)
        assert all(fragment in text for fragment in fragments), text
        return text
    raise AssertionError('Expected an error containing: %s' % (fragments,))


def check():
    import hou
    from houdini_session_tools.operations import Operations
    operations = Operations(hou, Path(__file__).resolve().parents[1])
    assert hou.undos.areEnabled()
    network = hou.node('/obj').createNode('geo', '__edit_hardening_' + uuid.uuid4().hex[:8], run_init_scripts=False)
    network.setDisplayFlag(False)
    passed = []
    try:
        node = network.createNode('null', 'HOST')
        path = node.path()

        # --- F64: multiparm fields keep instances; folders can be simple sections -----------------
        group = node.parmTemplateGroup()
        block = hou.FolderParmTemplate('items', 'Items', folder_type=hou.folderType.MultiparmBlock)
        block.addParmTemplate(hou.FloatParmTemplate('weight#', 'Weight', 1))
        group.append(block)
        node.setParmTemplateGroup(group)
        node.parm('items').set(3)
        for index, value in enumerate((1.5, 2.5, 3.5), 1):
            node.parm('weight%d' % index).set(value)
        revision = operations.revision(node)
        operations.edit([{'op': 'add_controls', 'path': path, 'folder': ['Look'], 'folder_style': 'simple',
                          'controls': [{'name': 'gain#', 'type': 'float', 'multiparm': 'items', 'after': 'weight#',
                                        'default': 4}]}], {path: revision})
        assert [node.parm('weight%d' % i).eval() for i in (1, 2, 3)] == [1.5, 2.5, 3.5]
        assert [node.parm('gain%d' % i).eval() for i in (1, 2, 3)] == [4, 4, 4]
        expect_error(lambda: operations.edit([{'op': 'add_controls', 'path': path, 'controls': [
            {'name': 'x', 'type': 'float', 'multiparm': 'items'}]}]), '#')
        passed.append('multiparm fields and simple folder style')

        # --- F95: a definition-owned multiparm on an HDA instance refuses new fields -------------
        import tempfile
        library = Path(tempfile.mkdtemp()) / 'f95_check.hda'
        source = network.createNode('subnet', 'F95_SOURCE')
        source_group = source.parmTemplateGroup()
        owned = hou.FolderParmTemplate('objects', 'Objects', folder_type=hou.folderType.MultiparmBlock)
        owned.addParmTemplate(hou.FloatParmTemplate('jet_flow#', 'Jet Flow', 1))
        source_group.append(owned)
        source.setParmTemplateGroup(source_group)
        asset = source.createDigitalAsset('f95_check_' + uuid.uuid4().hex[:6], str(library))
        asset.type().definition().setParmTemplateGroup(asset.parmTemplateGroup())   # the definition owns it
        asset.removeSpareParms()
        asset.allowEditingOfContents()
        asset.parm('objects').set(2)
        expect_error(lambda: operations.edit([{'op': 'add_controls', 'path': asset.path(), 'controls': [
            {'name': 'jet_blur#', 'type': 'float', 'multiparm': 'objects', 'after': 'jet_flow#'}]}],
            {asset.path(): operations.revision(asset)}), 'belongs to the', 'localize_hda')
        assert asset.parm('jet_blur1') is None
        asset_type = asset.type()
        asset.destroy()
        asset_type.definition().destroy()
        passed.append('definition-owned multiparm refuses instance fields (F95)')

        # --- F88: int controls get the schema's float min/max/default as ints ----------------------
        revision = operations.revision(node)
        operations.edit([{'op': 'add_controls', 'path': path, 'controls': [
            {'name': 'copies', 'type': 'int', 'default': 9.0, 'min': 2.0, 'max': 32.0}]}], {path: revision})
        template = node.parm('copies').parmTemplate()
        assert (template.type(), template.defaultValue(), template.minValue(), template.maxValue()) == \
            (hou.parmTemplateType.Int, (9,), 2, 32), template
        passed.append('int control with float min/max/default (F88)')

        # --- F66: a failing interface batch leaves values and instances as they were ---------------
        before = {p.name(): p.eval() for p in node.parms()}
        revision = operations.revision(node)
        expect_error(lambda: operations.edit([
            {'op': 'add_controls', 'path': path, 'controls': [{'name': 'extra', 'type': 'float'}]},
            {'op': 'set_parms', 'path': path, 'values': {'no_such_parm': 1}}], {path: revision}),
            'Unknown parameter', 'rolled back')
        after = {p.name(): p.eval() for p in node.parms()}
        assert before == after, 'Values changed after a rolled-back interface edit'
        passed.append('rolled-back interface edit preserves multiparm values')

        # execute_python protect_paths reports the post-rollback state
        expect_error(lambda: operations.execute_python(
            "n = hou.node(%r)\ng = n.parmTemplateGroup()\ng.remove('extra') if g.find('extra') else None\n"
            "n.setParmTemplateGroup(g)\nraise RuntimeError('planned')" % path, protect_paths=[path]), 'planned')
        assert {p.name(): p.eval() for p in node.parms() if p.name() != 'extra'} == \
            {k: v for k, v in before.items() if k != 'extra'}
        passed.append('execute_python protect_paths')

        # --- F68: revisions follow stored definitions, not evaluated values -------------------------
        source = network.createNode('null', 'SOURCE')
        group = source.parmTemplateGroup()
        group.append(hou.FloatParmTemplate('level', 'Level', 1))
        source.setParmTemplateGroup(group)
        group = node.parmTemplateGroup()
        group.append(hou.FloatParmTemplate('follow', 'Follow', 1))
        node.setParmTemplateGroup(group)
        node.parm('follow').setExpression('ch("%s/level")' % source.path())
        revision = operations.revision(node)
        source.parm('level').set(9)
        assert operations.revision(node) == revision, 'Referenced value changed the revision'
        node.parm('follow').setExpression('ch("%s/level") * 2' % source.path())
        expect_error(lambda: operations.edit([{'op': 'comment', 'path': path, 'value': 'x'}],
                                                       {path: revision}), 'follow', 'Inspect it again')
        passed.append('stable revisions and changed-parameter report')

        # --- F67: wrangles created in the batch are compiled before anything changes ---------------
        bad = [{'op': 'create', 'parent': network.path(), 'type': 'attribwrangle', 'name': 'NEW'},
               {'op': 'snippet', 'path': network.path() + '/NEW', 'code': 'f@a = ;'}]
        expect_error(lambda: operations.edit(bad), 'does not compile')
        assert network.node('NEW') is None, 'Rejected batch created a node'
        good = [dict(bad[0]), {'op': 'set_parms', 'path': network.path() + '/NEW', 'values': {'class': 'detail'}},
                {'op': 'snippet', 'path': network.path() + '/NEW', 'code': 'f@a = 1;'}]
        result = operations.edit(good)
        row = [r for r in result['vex_check']['nodes'] if r['path'].endswith('/NEW')][0]
        assert row['checked'] and row['ok'] and row.get('pending'), row
        passed.append('in-batch wrangle compile')

        # --- F65: callbacks are reported, and run on request ----------------------------------------
        group = node.parmTemplateGroup()
        control = hou.FloatParmTemplate('strength', 'Strength', 1)
        control.setScriptCallback("kwargs['node'].setUserData('callback_ran', 'yes')")
        control.setScriptCallbackLanguage(hou.scriptLanguage.Python)
        group.append(control)
        node.setParmTemplateGroup(group)
        result = operations.edit([{'op': 'set_parms', 'path': path, 'values': {'strength': 3}}])
        assert result['callbacks'][0]['parameter'] == 'strength' and node.userData('callback_ran') is None
        result = operations.edit([{'op': 'set_parms', 'path': path, 'values': {'strength': 4}}], run_callbacks=True)
        assert result['callbacks'][0]['status'] == 'ran' and node.userData('callback_ran') == 'yes'
        passed.append('callbacks reported and run on request')
    finally:
        with hou.undos.disabler():
            network.destroy()
    return {'passed': passed}


if __name__ == '__main__':
    print(check())
