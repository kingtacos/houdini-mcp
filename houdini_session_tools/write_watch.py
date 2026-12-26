"""What an execute_python call changed outside undo (Fable review, 2026-11-18): HDA lock states and files.

One cheap walk (locked contents are not entered) collects the lock state of every HDA instance and the library
file each one uses; the hip file is added. Before and after the code, each file's modification time and size are
read with os.stat, so a definition save, a library write or a hip save shows up in the reply as file_changes,
whatever code made it. Detection, not a guard: it reports what happened and never raises.
"""
import os

LIMIT = 20000


def scan(hou, root='/'):
    """(locks {path: locked}, files {path: (mtime_ns, size)}) for HDA instances under root and the hip file."""
    locks, libraries = {}, set()
    top = hou.node(root)
    if top is not None:
        for node in top.allSubChildren(recurse_in_locked_nodes=False):
            try:
                definition = node.type().definition()
                if definition is None:
                    continue
                locks[node.path()] = node.isLockedHDA()
                library = definition.libraryFilePath()
                if library and not library.startswith(('Embedded', 'opdef:')):
                    libraries.add(library)
            except Exception:
                continue
            if len(locks) >= LIMIT:
                break
    try:
        libraries.add(hou.hipFile.path())
    except Exception:
        pass
    return locks, {path: stat(path) for path in libraries}


def stat(path):
    try:
        info = os.stat(path)
        return (info.st_mtime_ns, info.st_size)
    except OSError:
        return None


def file_changes(before, after_paths=None):
    """[{path, change}] for files in before whose mtime/size changed, or that appeared or disappeared."""
    rows = []
    for path, was in sorted(before.items()):
        now = stat(path)
        if now != was:
            change = 'created' if was is None else 'removed' if now is None else 'written'
            rows.append({'path': path, 'change': change})
    return rows
