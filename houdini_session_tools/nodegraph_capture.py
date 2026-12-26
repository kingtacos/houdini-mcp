"""Local native Network Editor screenshots with temporary framing."""
import uuid

from .artist_context import preserve_artist_context
from .window_capture import capture_window, save_image


def capture_steps(operations, path=None, editor=None, max_width=2400, frame_all=True):
    """Yield after preparation so Houdini can repaint before native capture."""
    from .capture_policy import check
    check(operations, 'capture_nodegraph')     # T52: studio only over PCoIP
    if not isinstance(max_width, int) or isinstance(max_width, bool) or not 320 <= max_width <= 3000:
        raise ValueError('max_width must be an integer between 320 and 3000')
    if not isinstance(frame_all, bool):
        raise ValueError('frame_all must be a boolean')
    hou = operations.hou
    panes = [pane for pane in hou.ui.paneTabs()
             if pane.type() == hou.paneTabType.NetworkEditor and pane.isCurrentTab()
             and (editor is None or pane.name() == editor)]
    if not panes:
        raise ValueError('Open a visible Network Editor matching editor')
    network_editor = panes[0]
    network = operations.node(path) if path else network_editor.pwd()
    if not network.isNetwork():
        raise ValueError('path must refer to a network')
    output = operations.root / '.runtime' / ('nodegraph-' + uuid.uuid4().hex[:12] + '.png')
    output.parent.mkdir(parents=True, exist_ok=True)
    with preserve_artist_context(hou):
        with hou.undos.disabler():
            # A background macOS window may retain an old GPU surface. Request
            # activation before yielding to the native event loop for repaint.
            window = network_editor.qtParentWindow()
            window.raise_()
            window.activateWindow()
            if window.windowHandle() is not None:
                window.windowHandle().requestActivate()
            network_editor.setPwd(network)
            if frame_all:
                items = network.allItems()
                if items:
                    bounds = hou.BoundingRect()
                    for item in items:
                        position, size = item.position(), item.size()
                        bounds.enlargeToContain(position)
                        bounds.enlargeToContain(position + size)
                    low, high = bounds.min(), bounds.max()
                    network_editor.setVisibleBounds(hou.BoundingRect(
                        low[0]-1, low[1]-1, high[0]+3, high[1]+1))
            network_editor.redraw()
        # Leave undo enabled while the UI can process artist input.
        # The bridge resumes this on a later native event-loop pass.
        yield
        if network_editor.pwd() != network:
            raise RuntimeError('Network Editor changed during screenshot preparation')
        image, metadata = capture_window(window, output)
        rectangle = network_editor.qtScreenGeometry()
        x, y, width, height = metadata['window_bounds']
        scale_x, scale_y = image.width()/width, image.height()/height
        left, top = round((rectangle.x()-x)*scale_x), round((rectangle.y()-y)*scale_y)
        cropped = image.copy(left, top, round(rectangle.width()*scale_x), round(rectangle.height()*scale_y))
        dimensions = save_image(cropped, output, max_width)
    return {'path': str(output), 'width': dimensions[0], 'height': dimensions[1],
            'network': network.path(), 'editor': network_editor.name(),
            'method': metadata['method'], 'format': 'png'}
