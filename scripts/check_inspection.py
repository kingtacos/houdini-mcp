"""Run inside Houdini 21; inspect a disposable network without touching the effect."""
import hou
import uuid
from pathlib import Path
from houdini_session_tools.operations import Operations


def check():
    root = Path(__file__).resolve().parents[1]
    operations = Operations(hou, root)
    before = (hou.frame(), tuple(n.path() for n in hou.selectedNodes()), hou.updateModeSetting())
    network = hou.node('/obj').createNode('geo', 'inspection_check_' + uuid.uuid4().hex[:8], run_init_scripts=False)
    network.setDisplayFlag(False)
    try:
        copy = network.createNode('copytopoints')
        describe = lambda node, **args: operations.dispatch('inspect_node', dict(path=node.path(), **args))
        empty = describe(copy)
        block = next(m for m in empty['multiparms'] if m['name']=='targetattribs')
        assert block['count']==0
        assert any(f['name']=='applyattribs#' for f in block['fields'])
        assert isinstance(next(f for f in block['fields'] if f['name']=='applyto#')['menu'][0], dict)
        copy.parm('targetattribs').set(2)
        expanded = describe(copy, parameters=['targetattribs'])
        assert expanded['parameter_count']==9
        assert any(p['name']=='applyattribs2' and p['multiparm']['parent']=='targetattribs' for p in expanded['parameters'])
        page = describe(copy, parameters=['targetattribs'], limit=3, offset=3)
        assert len(page['parameters'])==3 and page['next_offset']==6

        controls = network.createNode('null')
        offset = hou.FloatParmTemplate('offset', 'Offset', 3, default_value=(1,2,3))
        enabled = hou.ToggleParmTemplate('enabled', 'Enabled', default_value=False)
        gated = hou.FloatParmTemplate('gated', 'Gated', 1)
        gated.setConditional(hou.parmCondType.DisableWhen, '{ enabled == 0 }')
        hidden = hou.FloatParmTemplate('hidden', 'Hidden', 1, is_hidden=True)
        menu = hou.MenuParmTemplate('choice', 'Choice', menu_items=(),
                                   item_generator_script="['one', 'One', 'two', 'Two']",
                                   item_generator_script_language=hou.scriptLanguage.Python)
        ramp = hou.RampParmTemplate('curve', 'Curve', hou.rampParmType.Float)
        inner = hou.FolderParmTemplate('children#', 'Children', folder_type=hou.folderType.MultiparmBlock,
                                      parm_templates=[hou.FloatParmTemplate('weight##', 'Weight', 1)])
        outer = hou.FolderParmTemplate('layers', 'Layers', folder_type=hou.folderType.MultiparmBlock,
                                      parm_templates=[inner], default_value=1)
        fields = [offset, enabled, gated, hidden, menu, ramp, outer,
                  hou.FloatParmTemplate('broken', 'Broken', 1), hou.FloatParmTemplate('linked', 'Linked', 1)]
        group = controls.parmTemplateGroup()
        group.append(hou.FolderParmTemplate('main', 'Main', parm_templates=fields))
        controls.setParmTemplateGroup(group)
        controls.parm('children1').set(2)
        controls.parm('curve').set(hou.Ramp((hou.rampBasis.Linear,)*2, (0,1), (0.2,0.8)))
        controls.parm('linked').setExpression('ch("offsetx")')
        controls.parm('broken').setExpression('1/0', hou.exprLanguage.Python)
        values = describe(controls, parameters=['offset','gated','hidden','choice','curve','linked','broken','does_not_exist'])
        rows = {p['name']:p for p in values['parameters']}
        assert rows['offsetx']['tuple']=='offset' and rows['offsetz']['component']==2
        assert rows['offsetx']['folder']==['Main']
        assert any(f['label']=='Main' for f in values['folders'])
        assert rows['gated']['disabled'] and rows['hidden']['hidden']
        assert rows['choice'].get('menu')==[{'token':'one','label':'One'},{'token':'two','label':'Two'}], rows['choice']
        assert rows['choice']['selected_token']=='one'
        assert rows['curve']['value']['keys']==[0.0,1.0] and rows['curve']['value']['basis']==['Linear','Linear']
        assert rows['linked']['reference']==controls.parm('offsetx').path()
        # HOM may return a fallback value for a broken channel instead of raising.
        assert rows['broken']['expression']=='1/0' and rows['linked']['value']==1.0
        assert values['missing_parameters']==['does_not_exist']
        nested = describe(controls, parameters=['layers'])
        assert len([p for p in nested['parameters'] if p['label']=='Weight' and p['multiparm']['parent']=='children1'])==2, nested
        assert any(m['name']=='children1' and m['count']==2 for m in nested['multiparms'])
    finally:
        network.destroy()
    after = (hou.frame(), tuple(n.path() for n in hou.selectedNodes()), hou.updateModeSetting())
    assert after==before, 'Inspection changed artist context'
    return {'passed': ['empty and populated multiparms', 'nested multiparms', 'folders and tuples',
                       'dynamic menus', 'UI states', 'ramps and references', 'broken expressions',
                       'missing names', 'pagination', 'artist context preserved']}


if __name__=='__main__':
    print(check())
