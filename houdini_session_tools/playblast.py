"""Local native flipbook chunks. Compositing stays outside embedded Houdini Python."""
import re
import time
from pathlib import Path

from .capture import scene_viewers
from .sampling import temporary_state


def object_chain(hou, node):
    result = []
    while node is not None and node.path() != '/':
        if node.type().category() == hou.objNodeTypeCategory():
            result.append(node)
        node = node.parent()
    return result


def capture_chunk(ops, comparison, side, sop_path, peer_path, camera_path, first, last,
                  increment=1, width=960, height=540, viewer=None):
    if getattr(ops, 'is_studio', False):
        raise PermissionError('Studio screenshots and clips are prohibited')
    if not re.fullmatch(r'[0-9a-f]{32}', comparison) or side not in ('left', 'right'):
        raise ValueError('Invalid comparison ID/side')
    if any(not isinstance(value, int) or isinstance(value, bool) for value in (first,last,increment,width,height)):
        raise ValueError('Frames, increment and resolution must be integers')
    if not 0 <= first <= last <= 1000000 or increment < 1 or len(range(first,last+1,increment)) > 8:
        raise ValueError('Supply at most eight nonnegative frames per capture chunk')
    if not 320 <= width <= 1920 or not 180 <= height <= 1080 or width % 2 or height % 2:
        raise ValueError('Use even dimensions: width 320–1920, height 180–1080')
    hou = ops.hou
    sop, peer, camera = (ops.node(path) for path in (sop_path,peer_path,camera_path))
    if any(node.type().category() != hou.sopNodeTypeCategory() for node in (sop,peer)):
        raise ValueError('Comparison outputs must be SOPs')
    if camera.type().category() != hou.objNodeTypeCategory() or camera.type().name() != 'cam':
        raise ValueError('camera_path must refer to a Camera OBJ')
    panes = [p for p in scene_viewers(hou) if p.isCurrentTab() and (viewer is None or p.name() == viewer)]
    if not panes:
        raise ValueError('Open a matching visible Scene Viewer before capture')
    pane, viewport = panes[0], panes[0].curViewport()
    own_chain, peer_chain = object_chain(hou,sop), object_chain(hou,peer)
    flags = [(node,node.isDisplayFlagSet()) for node in set(own_chain+peer_chain)]
    parents = set((sop.parent(),peer.parent()))
    displays = [(node,node.displayNode(),node.renderNode()) for node in parents]
    original_camera, default_camera = viewport.camera(), viewport.defaultCamera().stash()
    original_lock = viewport.isCameraLockedToView()
    folder = ops.root / '.runtime' / 'comparisons' / comparison / side
    folder.mkdir(parents=True,exist_ok=True)
    settings = pane.flipbookSettings().stash()
    settings.frameRange((first,last)); settings.frameIncrement(increment)
    settings.output(str(folder/'frame.$F4.jpg')); settings.outputToMPlay(False)
    settings.useResolution(True); settings.resolution((width,height)); settings.outputZoom(100)
    settings.cropOutMaskOverlay(True); settings.beautyPassOnly(True)
    settings.useMotionBlur(False); settings.useDepthOfField(False); settings.initializeSimulations(False)
    settings.leaveFrameAtEnd(False); settings.overrideGamma(False); settings.overrideLUT(False)
    settings.useSheetSize(False); settings.renderAllViewports(False); settings.scopeChannelKeyframesOnly(False)
    started = time.monotonic()
    with temporary_state(hou, {}):
        try:
            for node in peer_chain:
                if node not in own_chain: node.setDisplayFlag(False)
            for node in own_chain: node.setDisplayFlag(True)
            sop.setDisplayFlag(True)
            pane.setPwd(sop.parent())
            viewport.lockCameraToView(False)
            viewport.setCamera(camera)
            hou.setFrame(first)
            viewport.draw()
            pane.flipbook(viewport,settings,open_dialog=False)
        finally:
            for parent,display,render in displays:
                if display is not None: display.setDisplayFlag(True)
                else:
                    for node in (sop,peer):
                        if node.parent()==parent: node.setDisplayFlag(False)
                if render is not None: render.setRenderFlag(True)
                else:
                    for node in (sop,peer):
                        if node.parent()==parent: node.setRenderFlag(False)
            for node,flag in flags: node.setDisplayFlag(flag)
            viewport.setCamera(original_camera)
            viewport.setDefaultCamera(default_camera)
            viewport.lockCameraToView(original_lock)
    frames = list(range(first,last+1,increment))
    files = [folder / ('frame.%04d.jpg' % frame) for frame in frames]
    if any(not file.exists() or not file.stat().st_size for file in files):
        raise RuntimeError('Flipbook produced an incomplete chunk; partial files retained at ' + str(folder))
    return {'comparison':comparison,'side':side,'folder':str(folder),'frames':frames,
            'width':width,'height':height,'fps':hou.fps(),'viewer':pane.name(),
            'ffmpeg':str(Path(hou.getenv('HFS'))/'bin'/('hffmpeg.exe' if __import__('os').name=='nt' else 'hffmpeg')),
            'capture_seconds':round(time.monotonic()-started,3)}
