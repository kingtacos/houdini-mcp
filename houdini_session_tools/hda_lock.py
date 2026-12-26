"""The edit tool's unlock op (artist decision 2026-10-16): revision runs may edit inside a rig's HDA
instance in the shot scene, never save over the HDA. unlock() is Allow Editing of Contents on that one
instance: what is changed inside stays in the scene (the hip file), the asset definition is untouched.
No edit op writes a definition (no updateFromNode, definition save or definition parm templates);
scripts/check_hda_unlock.py checks the edit code for them.
"""


def locked_ancestor(node):
    """The nearest enclosing HDA whose contents are locked, or None."""
    parent = node.parent()
    while parent is not None:
        if parent.type().definition() is not None and parent.isLockedHDA():
            return parent
        parent = parent.parent()
    return None


def lock_changes(before, after):
    """[{path, before, after}] for HDA instances whose lock state changed (gone nodes skipped)."""
    return [{'path': path, 'locked_before': was, 'locked_after': after[path]}
            for path, was in sorted(before.items()) if path in after and after[path] != was]


def unlock(node):
    """Allow editing of node's contents. True when it was locked, False when it already was editable."""
    if node.type().definition() is None:
        raise ValueError('unlock: %s is not an HDA instance.' % node.path())
    outer = locked_ancestor(node)
    if outer is not None:
        raise ValueError('unlock: %s is inside the locked HDA %s; unlock %s first (in the same batch is fine).'
                         % (node.path(), outer.path(), outer.path()))
    if not node.isLockedHDA():
        return False
    node.allowEditingOfContents()
    return True
