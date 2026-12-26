"""Studio capture policy (artist decision, 2026-10-12, T52).

Studio screenshots (capture_houdini viewport stills, capture_nodegraph) are allowed over the
PCoIP route, where nothing crosses the internet; the image comes back as raw bytes in a packed
reply (T51). The relay keeps refusing them. Studio clips (playblasts) stay refused: their video
is assembled on the Mac from frame files the workstation does not send. Local Houdini is
unaffected.
"""
import os

STILLS = ('capture_houdini', 'capture_nodegraph', 'view_cop')
CLIPS = ('capture_playblast_chunk',)
CAPTURES = STILLS + CLIPS


def is_still(method):
    from . import extensions
    return method in STILLS or method in extensions.still_methods()
RELAY_REFUSAL = 'Studio screenshots go over the PCoIP route only, never the relay'
CLIP_REFUSAL = 'Studio clips (playblasts) are not supported; studio screenshots work over PCoIP'
# Studio viewport JPEGs on the air (2026-11-05): Houdini's flipbook writes them at high quality (72 KB at 640 wide),
# and the PCoIP line carries about 13 KB/s with resends after any lost frame; smaller stills arrive in seconds.
STUDIO_JPEG_QUALITY = 70
STUDIO_MAX_WIDTH = 960


def check(operations, method):
    """Inside Houdini: raise PermissionError unless this capture may run for this job."""
    if not getattr(operations, 'is_studio', False):
        return
    if method in CLIPS:
        raise PermissionError(CLIP_REFUSAL)
    if getattr(operations, 'route', None) != 'pcoip' or getattr(operations, 'reply_mode', 'limited') != 'packed':
        raise PermissionError(RELAY_REFUSAL)


def allowed(operations):
    try:
        check(operations, 'capture_houdini')
        return True
    except PermissionError:
        return False


def smaller_jpeg(data, quality=STUDIO_JPEG_QUALITY, max_width=STUDIO_MAX_WIDTH):
    """The JPEG re-encoded at this quality (and at most max_width wide) when that is smaller; else the original.
    Returns (bytes, (width, height) or None)."""
    try:
        from PySide6 import QtCore, QtGui
    except ImportError:
        return data, None
    image = QtGui.QImage.fromData(data, 'JPG')
    if image.isNull():
        return data, None
    if image.width() > max_width:
        image = image.scaledToWidth(max_width, QtCore.Qt.SmoothTransformation)
    buffer = QtCore.QBuffer()
    buffer.open(QtCore.QIODevice.WriteOnly)
    if not image.save(buffer, 'JPG', quality):
        return data, None
    smaller = bytes(buffer.data())
    if len(smaller) >= len(data):
        return data, None
    return smaller, (image.width(), image.height())


def attach_image(operations, result):
    """Studio: the image file's bytes go into the reply (a Packed block) and the
    workstation's temporary file is removed. Local results keep their path."""
    if not getattr(operations, 'is_studio', False) or not isinstance(result, dict) or not result.get('path'):
        return result
    from .packed import Packed
    path = result['path']
    with open(path, 'rb') as handle:
        data = handle.read()
    try:
        os.remove(path)
    except OSError:
        pass
    original = len(data)
    if path.lower().endswith(('.jpg', '.jpeg')):
        data, size = smaller_jpeg(data)
        if size:
            result = dict(result, width=size[0], height=size[1])
    result = dict(result)
    if len(data) != original:
        result['bytes_before'] = original
    result['image'] = Packed.from_value(data)
    result['studio_path'] = result.pop('path')
    result['bytes'] = len(data)
    return result
