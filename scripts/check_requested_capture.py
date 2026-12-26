"""Run in Houdini: preview a disposable SOP and verify artist-state restoration."""
import uuid
import math
from pathlib import Path


def check():
    import hou
    from houdini_session_tools.operations import Operations
    from houdini_session_tools.sampling import temporary_state
    operations = Operations(hou, Path(__file__).resolve().parents[1])
    pane = next(p for p in hou.ui.paneTabs() if p.type() == hou.paneTabType.SceneViewer and p.isCurrentTab())
    viewport = pane.curViewport()
    def state():
        return (hou.frame(), tuple(hou.selectedNodes()), hou.updateModeSetting(), pane.pwd().path(),
                tuple(viewport.viewTransform().asTuple()), tuple(hou.undos.undoLabels()))
    def same_context(a, b):
        # Houdini's camera stash round-trips through native floats.
        return a[:4] == b[:4] and a[5] == b[5] and all(
            math.isclose(x, y, rel_tol=1e-6, abs_tol=1e-4) for x, y in zip(a[4], b[4]))
    original = state()
    with hou.undos.disabler(), temporary_state(hou, {}):
        network = hou.node('/obj').createNode('geo', '__capture_check_' + uuid.uuid4().hex[:8], run_init_scripts=False)
        network.setDisplayFlag(False)
        try:
            network.parmTuple('t').set((3000,2000,1000))
            network.parmTuple('r').set((20,35,10))
            network.parmTuple('s').set((2,1,3))
            box = network.createNode('box', 'BOX')
            empty = network.createNode('null', 'EMPTY')
            empty.setDisplayFlag(True)
            box.setRenderFlag(True)
            before = state()
            capture = operations.capture_houdini(max_width=640, sop_path=box.path(), frame_bounds=True)
            assert capture['displayed_sop'] == box.path() and capture['framed_bounds']
            assert Path(capture['path']).stat().st_size > 1000
            after = state()
            assert after[:4] == before[:4] and after[5] == before[5], ('Capture changed context', before[:4], after[:4], before[5], after[5])
            camera_delta = max(abs(a-b) for a,b in zip(after[4], before[4]))
            assert same_context(after, before), ('Capture changed camera', camera_delta)
            assert network.displayNode() == empty and network.renderNode() == box and not network.isDisplayFlagSet()
            assert abs((capture['world_bounds'][0] + capture['world_bounds'][3]) / 2 - 3000) < 1e-4
            try:
                operations.capture_houdini(max_width=640, sop_path=empty.path(), frame_bounds=True)
                raise AssertionError('Empty geometry was framed')
            except ValueError as error:
                assert 'empty SOP' in str(error)
            assert same_context(state(), before) and network.displayNode() == empty
            default = operations.capture_houdini(max_width=640)
            assert 'displayed_sop' in default and not default['framed_bounds']
            assert same_context(state(), before)
            result = {'passed': ['transformed SOP world framing', 'display/render and camera restoration',
                                 'empty-geometry rejection and restoration', 'default displayed-SOP context'],
                      'image': capture['path']}
        finally:
            network.destroy()
    assert same_context(state(), original), 'Disposable check changed artist context'
    return result


if __name__ == '__main__':
    print(check())
