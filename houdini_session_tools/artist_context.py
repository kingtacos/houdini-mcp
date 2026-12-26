"""Restore incidental UI changes outside undo; explicit navigation can opt out."""
from contextlib import contextmanager


@contextmanager
def preserve_artist_context(hou, enabled=True, replacements=None):
    if not enabled:
        yield
        return
    frame, mode = hou.frame(), hou.updateModeSetting()
    replacements = replacements if replacements is not None else {}
    selected = tuple((node, node.sessionId(), node.path()) for node in hou.selectedNodes())
    panes = []
    for pane in hou.ui.paneTabs() if hou.isUIAvailable() else ():
        if pane.type() in (hou.paneTabType.NetworkEditor, hou.paneTabType.SceneViewer):
            panes.append((pane, pane.pwd(), pane.pwd().path(),
                          pane.visibleBounds() if pane.type() == hou.paneTabType.NetworkEditor else None))
    try:
        yield
    finally:
        # Restoring selection/navigation must not become the newest undo action.
        with hou.undos.disabler():
            hou.setUpdateMode(hou.updateMode.Manual)
            try:
                for pane, network, original_path, bounds in panes:
                    try:
                        network.path()  # Renames keep the same object; deletions invalidate it.
                    except hou.ObjectWasDeleted:
                        path = original_path
                        network = None
                        while path and network is None:
                            path = path.rpartition('/')[0] or '/'
                            network = hou.node(path)
                            if path == '/':
                                break
                    try:
                        if network is not None and pane.pwd() != network:
                            pane.setPwd(network)
                        if bounds is not None:
                            pane.setVisibleBounds(bounds)
                    except hou.ObjectWasDeleted:
                        pass  # A closed pane is not recreated.
                surviving = []
                for node, session_id, original_path in selected:
                    node = replacements.get(session_id, node)
                    try:
                        node.path()
                        surviving.append(node)
                    except hou.ObjectWasDeleted:
                        # Failed replacement undo can recreate the original node object.
                        restored = hou.node(original_path) if session_id in replacements else None
                        if restored is not None:
                            surviving.append(restored)
                if tuple(hou.selectedNodes()) != tuple(surviving):
                    for node in hou.selectedNodes():
                        node.setSelected(False)
                    for node in surviving:
                        node.setSelected(True)
                if hou.frame() != frame:
                    hou.setFrame(frame)
            finally:
                hou.setUpdateMode(mode)
