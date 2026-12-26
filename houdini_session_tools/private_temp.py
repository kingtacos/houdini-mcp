"""The one temporary folder for Session Tools and the other hubs: .runtime/tmp in this install.

Artist 2026-10-15: the workstation's /var/tmp is shared, and nothing of ours goes there; temporary
files go in one folder inside the Session Tools install (on the workstation
/home/<user>/houdini21.0/houdini_session_tools/.runtime/tmp). Houdini's environment there sets
TMPDIR=/var/tmp, so tempfile calls need dir= (or tempfile_dir around a pipeline call). Folders are
created owner-only and refused unless they are real folders owned by this user with no group or
other access.
"""
import contextlib
import os
import stat
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / '.runtime' / 'tmp'


def _checked(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError(f'{path} is not a private folder of this user; refusing to use it.')
    return path


def folder(sub=None):
    """The private folder (or its subfolder `sub`), created and checked on every call."""
    ROOT.parent.mkdir(exist_ok=True)
    root = _checked(ROOT)
    return _checked(root / sub) if sub else root


def local_runtime():
    """$XDG_RUNTIME_DIR (/run/user/<uid>: local tmpfs, this user's only, exists while they are logged
    in), or None when it is missing or not a 0700 folder of this user. Only for the artist's exceptions
    to .runtime/tmp (2026-10-15): files that must stay off NFS for speed (see local_folder).
    tmpfs is RAM, and the whole login session (PipeWire, D-Bus, the desktop) uses this folder: anything
    put here must be bounded and clean itself up (2026-10-19: 13.2 GB of PCoIP agent recordings left by
    an exited Houdini filled it and stopped the PCoIP microphone)."""
    path = os.environ.get('XDG_RUNTIME_DIR') or ('/run/user/%d' % os.getuid())
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        return None
    return Path(path)


def local_folder(sub):
    """A checked owner-only subfolder of local_runtime() (for local high-throughput caches such as
    PCoIP agent recordings), or of .runtime/tmp without it."""
    base = local_runtime()
    return _checked(base / sub) if base else folder(sub)


@contextlib.contextmanager
def tempfile_dir(path):
    """Point Python's tempfile at `path` while a pipeline call creates its temporary files."""
    before = tempfile.tempdir
    tempfile.tempdir = str(path)
    try:
        yield path
    finally:
        tempfile.tempdir = before
