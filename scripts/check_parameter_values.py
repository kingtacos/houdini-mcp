"""Focused menu assignment checks. --live uses disposable local nodes only."""
import os
os.environ.setdefault('HOUDINI_SESSION_LEGACY_EDIT_TOOLS', '1')  # regression checks exercise retired edit tools
import argparse
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from houdini_session_tools.parameter_values import parameter_value


def fixtures():
    hou = SimpleNamespace(parmTemplateType=SimpleNamespace(Int='Int'))
    template = SimpleNamespace(type=lambda: 'Int', menuUseToken=lambda: False,
                               menuItems=lambda: ('red', 'greyscale'), itemGeneratorScript=lambda: '')
    parm = SimpleNamespace(parmTemplate=lambda: template, menuItems=lambda: ('greyscale', 'red'),
                           isDynamicMenu=lambda: False, path=lambda: '/obj/fixture/color_channel')
    assert parameter_value(hou, parm, 'red') == 1
    assert parameter_value(hou, parm, 'greyscale') == 0
    for value in (0, 4, True, 0.5, (1, 2, 3), None):
        assert parameter_value(hou, parm, value) is value
    for value in ('unknown', '1', 'RED'):
        try:
            parameter_value(hou, parm, value)
        except ValueError as error:
            assert 'Unknown menu token' in str(error) and parm.path() in str(error)
        else:
            raise AssertionError('Unknown token accepted: ' + value)
    template.menuItems = lambda: ()
    template.itemGeneratorScript = lambda: 'dynamic fixture'
    assert parameter_value(hou, parm, 'red') == 1
    parm.menuItems = lambda: ('red', 'greyscale')
    assert parameter_value(hou, parm, 'red') == 0  # Re-evaluate the script's current order.
    template.itemGeneratorScript = lambda: ''
    parm.isDynamicMenu = lambda: True
    assert parameter_value(hou, parm, 'red') == 0  # Native compiled menu, no template list.
    parm.menuItems = lambda: ()
    try:
        parameter_value(hou, parm, 'red')
    except ValueError as error:
        assert 'Unknown menu token' in str(error)
    else:
        raise AssertionError('Empty dynamic menu accepted a token')
    parm.menuItems = lambda: ('red', 'red')
    try:
        parameter_value(hou, parm, 'red')
    except ValueError as error:
        assert 'Ambiguous menu token' in str(error)
    else:
        raise AssertionError('Duplicate menu token guessed an index')
    parm.isDynamicMenu = lambda: False
    assert parameter_value(hou, parm, '123') == '123'  # Plain integer: no coercion.
    template.menuUseToken = lambda: True
    assert parameter_value(hou, parm, '20') == '20'  # Token-valued integer: no ordinal mapping.
    for kind in ('String', 'Menu', 'Float'):
        template.type = lambda: kind
        assert parameter_value(hou, parm, 'red') == 'red'
    print('PASS: ordinal Int tokens/live ordering, dynamic menus, invalid/ambiguous tokens, other values unchanged')


def live():
    from houdini_session_tools.client import call_connection
    before = call_connection('local', 'get_context')
    code = '''
import uuid
from houdini_session_tools.parameter_values import parameter_value
from houdini_session_tools.artist_context import preserve_artist_context
from houdini_session_tools import bridge
with preserve_artist_context(hou), hou.undos.disabler():
    previous_mode = hou.updateModeSetting()
    root = None
    try:
        hou.setUpdateMode(hou.updateMode.Manual)
        root = hou.node('/obj').createNode('geo', '__menu_values_' + uuid.uuid4().hex[:8], run_init_scripts=False)
        root.setDisplayFlag(False)
        native = root.createNode('attribfrommap')
        parm = native.parm('color_channel')
        assert parm.parmTemplate().type() == hou.parmTemplateType.Int
        assert not parm.parmTemplate().menuUseToken()
        items = parm.menuItems()
        for token in ('red', 'greyscale'):
            parm.set(parameter_value(hou, parm, token))
            assert parm.eval() == items.index(token)
        ops = bridge._bridge.operations
        revision = ops.revision(native)
        ops.apply_edits([{'op':'set_parms', 'path':native.path(), 'values':{'color_channel':'red'}}],
                        expected_revisions={native.path():revision})
        assert parm.eval() == items.index('red')
        try:
            ops.apply_edits([{'op':'set_parms', 'path':native.path(), 'values':{'color_channel':'__invalid_token__'}}])
        except Exception as error:
            assert 'Unknown menu token' in str(error)
        else:
            raise AssertionError('Invalid native token accepted')
        assert parm.eval() == items.index('red')
        generator = "['greyscale','Grey','red','Red'] if hou.pwd().parm('flip').eval() else ['red','Red','greyscale','Grey']"
        root.setParmTemplateGroup(hou.ParmTemplateGroup([
            hou.ToggleParmTemplate('flip', 'Flip'),
            hou.IntParmTemplate('dynamic_choice','Choice',1,item_generator_script=generator,
                                item_generator_script_language=hou.scriptLanguage.Python),
            hou.MenuParmTemplate('native_choice', 'Menu', menu_items=('red','greyscale')),
            hou.StringParmTemplate('string_choice', 'String', 1, menu_items=('red','greyscale')),
        ]))
        dynamic = root.parm('dynamic_choice')
        for flip in (False, True):
            root.parm('flip').set(flip)
            dynamic.set(parameter_value(hou, dynamic, 'red'))
            assert dynamic.eval() == dynamic.menuItems().index('red')
        for name in ('native_choice','string_choice'):
            control = root.parm(name)
            assert parameter_value(hou, control, 'red') == 'red'
            control.set(parameter_value(hou, control, 'red'))
        result = {'native_type':native.type().name(), 'tested_tokens':['red','greyscale'], 'dynamic_order':True}
    finally:
        if root is not None:
            root.destroy()
        hou.setUpdateMode(previous_mode)
'''
    response = call_connection('local', 'execute_python', code=code)
    after = call_connection('local', 'get_context')
    for key in ('frame', 'selected', 'open_networks', 'hip', 'objects'):
        assert after[key] == before[key], key
    print('PASS: real native attribfrommap and apply_edits, scripted menu order, native Menu/String controls; artist context restored')
    return response


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--live', action='store_true')
    args = parser.parse_args()
    fixtures()
    if args.live:
        live()
