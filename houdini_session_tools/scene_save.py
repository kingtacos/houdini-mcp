"""Native HIP save with explicit diagnostics; no silent retry or scene reload."""
import contextlib
import os
import sys
from pathlib import Path

OUTPUT_CHARS = 4000


class _Tee:
    """Passes writes through and keeps a copy: what Houdini or a callback prints while the save runs."""
    def __init__(self, stream):
        self.stream, self.parts = stream, []

    def write(self, text):
        self.parts.append(text)
        return self.stream.write(text) if self.stream is not None else len(text)

    def flush(self):
        if self.stream is not None:
            self.stream.flush()

    def text(self):
        return ''.join(self.parts)[-OUTPUT_CHARS:]


def _failure_context(hou, destination, error, printed, mtime_before):
    hip = hou.hipFile
    context = {'destination': destination, 'loading_or_saving': hip.isLoadingHipFile(),
               'shutting_down': hip.isShuttingDown(), 'parent_exists': Path(destination).parent.exists(),
               'houdini_output': printed}
    for name in ('instanceMessage', 'description'):            # F94: hou.OperationFailed's own detail
        try:
            context['error_' + name] = getattr(error, name)()
        except Exception:
            pass
    try:
        context['file_changed'] = os.stat(destination).st_mtime != mtime_before
    except OSError:
        context['file_changed'] = None
    try:
        context['libraries_missing'] = [f for f in hou.hda.loadedFiles()
                                        if f != 'Embedded' and not os.path.exists(f)]
        context['libraries_temporary'] = [f for f in hou.hda.loadedFiles() if f.startswith(('/var/tmp/', '/tmp/'))]
    except Exception:
        pass
    try:
        context['scene_callbacks'] = ['%s.%s' % (getattr(c, '__module__', None), getattr(c, '__qualname__', repr(c)))
                                      for c in hip.eventCallbacks()]
    except Exception:
        pass
    return context


def save_scene(ops, path=None, save_to_recent_files=False):
    hip = ops.hou.hipFile
    if path is None and hip.isNewFile():
        raise ValueError('Choose a path for the new scene')
    if hip.isLoadingHipFile() or hip.isShuttingDown():
        raise RuntimeError('Houdini is loading/saving or shutting down; wait before saving')
    destination = path if path is not None else hip.path()
    try:
        mtime_before = os.stat(destination).st_mtime
    except OSError:
        mtime_before = None
    out, err = _Tee(sys.stdout), _Tee(sys.stderr)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            hip.save(file_name=destination, save_to_recent_files=save_to_recent_files)
    except Exception as error:
        error.save_context = _failure_context(ops.hou, destination, error, (out.text() + err.text())[-OUTPUT_CHARS:],
                                              mtime_before)
        error.save_context['save_to_recent_files'] = save_to_recent_files
        raise
    file = Path(hip.path())
    if not file.is_file() or not file.stat().st_size:
        raise RuntimeError('Native save returned without a nonempty HIP file: ' + str(file))
    return {'file':str(file), 'bytes':file.stat().st_size, 'save_to_recent_files':save_to_recent_files}
