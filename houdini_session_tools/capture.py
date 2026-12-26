"""Single-frame viewport images using Houdini's own flipbook renderer."""
import math
import uuid

from .sampling import temporary_state


def scene_viewers(hou):
    return [pane for pane in hou.ui.paneTabs() if pane.type() == hou.paneTabType.SceneViewer]


def world_bounds(hou, sop, geometry):
    """Transform all eight local AABB corners, including parent object transforms."""
    bounds = geometry.boundingBox()
    low, high = bounds.minvec(), bounds.maxvec()
    transform = sop.creator().worldTransform()
    corners = [hou.Vector3((x,y,z)) * transform
               for x in (low[0],high[0]) for y in (low[1],high[1]) for z in (low[2],high[2])]
    return hou.BoundingBox(*(min(p[i] for p in corners) for i in range(3)),
                           *(max(p[i] for p in corners) for i in range(3)))


def capture_viewport(operations, max_width, viewer=None, frame=None, sop_path=None, frame_bounds=False):
    from .capture_policy import check
    check(operations, 'capture_houdini')       # T52: studio only over PCoIP
    hou = operations.hou
    viewers = scene_viewers(hou)
    if viewer is not None:
        viewers = [pane for pane in viewers if pane.name() == viewer]
    else:
        viewers = [pane for pane in viewers if pane.isCurrentTab()]
    if not viewers:
        raise ValueError('No matching visible Scene Viewer; open a Scene View tab first')
    pane = viewers[0]
    viewport = pane.curViewport()
    if not pane.isCurrentTab():
        raise ValueError('The requested viewport is not visible')
    if frame is not None and (not isinstance(frame, (int, float)) or not math.isfinite(frame)):
        raise ValueError('Frame must be finite')
    if frame_bounds and not sop_path:
        raise ValueError('frame_bounds requires an explicit sop_path')
    sop = operations.node(sop_path) if sop_path else None
    if sop is not None and sop.type().category() != hou.sopNodeTypeCategory():
        raise ValueError('sop_path must refer to a SOP')
    width, height = viewport.size()[2:]
    if width <= 1 or height <= 1:
        raise ValueError('The viewport is too small to capture')
    width = min(int(width), max_width)
    height = max(2, round(width * viewport.size()[3] / viewport.size()[2]))
    # Houdini's PNG alpha can distort the background when displayed by an MCP client.
    # An opaque JPEG gives the same viewport colors and smaller relay payloads.
    output = operations.root / '.runtime' / ('viewport-' + uuid.uuid4().hex[:12] + '.jpg')
    output.parent.mkdir(parents=True, exist_ok=True)
    capture_frame = hou.frame() if frame is None else frame
    # A stashed settings object leaves the artist's flipbook dialog untouched.
    settings = pane.flipbookSettings().stash()
    settings.frameRange((capture_frame, capture_frame))
    settings.frameIncrement(1)
    settings.output(str(output))
    settings.outputToMPlay(False)
    settings.useResolution(True)
    settings.resolution((width, height))
    settings.outputZoom(100)
    settings.overrideGamma(False)
    settings.overrideLUT(False)
    settings.useSheetSize(False)
    settings.renderAllViewports(False)
    settings.cropOutMaskOverlay(False)
    settings.useMotionBlur(False)
    settings.useDepthOfField(False)
    settings.initializeSimulations(False)
    settings.scopeChannelKeyframesOnly(False)
    settings.leaveFrameAtEnd(False)
    settings.beautyPassOnly(False)
    camera = viewport.defaultCamera().stash() if frame_bounds else None
    parent = sop.parent() if sop else None
    display = parent.displayNode() if parent else None
    render = parent.renderNode() if parent else None
    object_node = sop.creator() if sop else None
    from .playblast import object_chain
    object_flags = [(node,node.isDisplayFlagSet()) for node in object_chain(hou, sop)] if sop else []
    original_camera = viewport.camera() if frame_bounds else None
    original_lock = viewport.isCameraLockedToView() if frame_bounds else None
    framed = None
    original_pwd = pane.pwd()
    displayed = None
    try:
        with temporary_state(hou, {}):
            if frame is not None:
                hou.setFrame(frame)
            if sop:
                geometry = sop.geometry()
                if frame_bounds and not geometry.intrinsicValue('pointcount'):
                    raise ValueError('Cannot frame empty SOP geometry at the requested frame')
                sop.setDisplayFlag(True)
                for node, _ in object_flags:
                    node.setDisplayFlag(True)
                if pane.pwd() != parent:
                    pane.setPwd(parent)
                if frame_bounds:
                    viewport.lockCameraToView(False)
                    viewport.setCamera(None)
                    framed = world_bounds(hou, sop, geometry)
                    viewport.frameBoundingBox(framed)
                displayed = sop.path()
            else:
                current = pane.pwd()
                current_display = current.displayNode() if hasattr(current, 'displayNode') else None
                displayed = current_display.path() if current_display else None
            viewport.draw()
            pane.flipbook(viewport, settings, open_dialog=False)
    finally:
        with hou.undos.disabler():
            if display:
                display.setDisplayFlag(True)
            elif sop:
                sop.setDisplayFlag(False)
            if render:
                render.setRenderFlag(True)
            elif sop:
                sop.setRenderFlag(False)
            for node, flag in object_flags:
                node.setDisplayFlag(flag)
            if pane.pwd() != original_pwd:
                pane.setPwd(original_pwd)
            if camera:
                viewport.lockCameraToView(False)
                viewport.setCamera(None)
                viewport.setDefaultCamera(camera)
                viewport.setCamera(original_camera)
                viewport.lockCameraToView(original_lock)
    if not output.exists() or not output.stat().st_size:
        raise RuntimeError('Viewport capture produced no image')
    return {'path': str(output), 'width': width, 'height': height, 'frame': capture_frame,
            'viewer': pane.name(), 'viewport': viewport.name(), 'method': 'flipbook', 'format': 'jpeg',
            'displayed_sop': displayed, 'framed_bounds': bool(frame_bounds),
            'world_bounds':list(framed.minvec()) + list(framed.maxvec()) if framed else None}
