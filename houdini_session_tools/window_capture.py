"""Capture only Houdini's identified window, including with no active Mac display.

The compatibility window-surface API is private and can change between macOS builds.
If unavailable, fail explicitly rather than capture the desktop or alter permissions.
Uses standard-library ctypes and system frameworks. No permission requests or installs.
"""
import ctypes
import os
import plistlib
import sys


def function(library, name, result, *arguments):
    native = getattr(library, name)
    native.restype, native.argtypes = result, list(arguments)
    return native


def capture_mac_window(window, output):
    """Match both process and exact Qt window title; never select another app."""
    pointer = ctypes.c_void_p
    cg = ctypes.CDLL('/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics')
    cf = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
    imageio = ctypes.CDLL('/System/Library/Frameworks/ImageIO.framework/ImageIO')
    release = function(cf, 'CFRelease', None, pointer)
    allocated = []

    def retain_created(value, description):
        if not value:
            raise RuntimeError('macOS could not create ' + description)
        allocated.append(value)
        return value

    try:
        allowed = function(cg, 'CGPreflightScreenCaptureAccess', ctypes.c_bool)()
        if not allowed:
            raise PermissionError('Houdini lacks macOS screen capture permission; no permission changes were requested')
        listing = retain_created(function(cg, 'CGWindowListCopyWindowInfo', pointer,
                                          ctypes.c_uint32, ctypes.c_uint32)(0, 0), 'window metadata')
        data = retain_created(function(cf, 'CFPropertyListCreateData', pointer,
                                       pointer, pointer, ctypes.c_long, ctypes.c_ulong, pointer)
                              (None, listing, 200, 0, None), 'window metadata data')
        length = function(cf, 'CFDataGetLength', ctypes.c_long, pointer)(data)
        address = function(cf, 'CFDataGetBytePtr', pointer, pointer)(data)
        windows = plistlib.loads(ctypes.string_at(address, length))
        matches = [entry for entry in windows
                   if entry.get('kCGWindowOwnerPID') == os.getpid()
                   and entry.get('kCGWindowName') == window.windowTitle()
                   and entry.get('kCGWindowBounds', {}).get('Width', 0) > 1
                   and entry.get('kCGWindowBounds', {}).get('Height', 0) > 1]
        if len(matches) != 1:
            raise RuntimeError('Expected one Houdini window matching process/title; found ' + str(len(matches)))
        selected = matches[0]
        sky = ctypes.CDLL('/System/Library/PrivateFrameworks/SkyLight.framework/SkyLight')
        if not hasattr(sky, 'CGSHWCaptureWindowList'):
            raise RuntimeError('This macOS build does not provide window-surface capture')
        connection = function(sky, 'CGSMainConnectionID', ctypes.c_uint32)()
        window_ids = (ctypes.c_uint32 * 1)(selected['kCGWindowNumber'])
        images = retain_created(function(sky, 'CGSHWCaptureWindowList', pointer,
                                         ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
                                         ctypes.c_int, ctypes.c_uint32)
                                (connection, window_ids, 1, 0), 'Houdini window surfaces')
        if function(cf, 'CFArrayGetCount', ctypes.c_long, pointer)(images) != 1:
            raise RuntimeError('macOS did not return exactly one window surface')
        image = function(cf, 'CFArrayGetValueAtIndex', pointer, pointer, ctypes.c_long)(images, 0)
        if not image:
            raise RuntimeError('macOS returned an empty Houdini window surface')
        path_bytes = os.fsencode(output)
        url = retain_created(function(cf, 'CFURLCreateFromFileSystemRepresentation', pointer,
                                      pointer, ctypes.c_char_p, ctypes.c_long, ctypes.c_bool)
                             (None, path_bytes, len(path_bytes), False), 'PNG file URL')
        png = retain_created(function(cf, 'CFStringCreateWithCString', pointer,
                                      pointer, ctypes.c_char_p, ctypes.c_uint32)
                             (None, b'public.png', 0x08000100), 'PNG type')
        destination = retain_created(function(imageio, 'CGImageDestinationCreateWithURL', pointer,
                                               pointer, pointer, ctypes.c_size_t, pointer)
                                      (url, png, 1, None), 'PNG destination')
        function(imageio, 'CGImageDestinationAddImage', None, pointer, pointer, pointer)(destination, image, None)
        if not function(imageio, 'CGImageDestinationFinalize', ctypes.c_bool, pointer)(destination):
            raise RuntimeError('macOS could not save the Houdini window image')
        bounds = selected['kCGWindowBounds']
        return {'method': 'macos_window_surface', 'window_id': selected['kCGWindowNumber'],
                'window_bounds': [bounds[key] for key in ('X', 'Y', 'Width', 'Height')]}
    finally:
        for value in reversed(allocated):
            release(value)


def capture_window(window, output):
    """Return a native QImage and the window's global logical bounds."""
    from PySide6 import QtGui
    if sys.platform == 'darwin':
        metadata = capture_mac_window(window, output)
        image = QtGui.QImage(str(output))
    else:
        image = window.grab().toImage()
        rectangle = window.geometry()
        metadata = {'method': 'qt_window', 'window_bounds':
                    [rectangle.x(), rectangle.y(), rectangle.width(), rectangle.height()]}
        if image.isNull() or _uniform(image):
            # GPU-drawn panes (the network editor on Linux) grab blank; read the window's
            # area from the screen instead (what is shown there, including overlapping windows).
            frame = window.frameGeometry()
            screen = window.screen() or QtGui.QGuiApplication.primaryScreen()
            origin = screen.geometry()
            image = screen.grabWindow(0, frame.x() - origin.x(), frame.y() - origin.y(),
                                      frame.width(), frame.height()).toImage()
            metadata['method'] = 'screen_region'

    if image.isNull():
        raise RuntimeError('Window capture returned an empty image')
    return image, metadata


def _uniform(image):
    sample = image.scaled(32, 32)
    return len({sample.pixelColor(x, y).rgb() for x in range(32) for y in range(32)}) < 2


def save_image(image, output, max_width):
    """Reject uniform blank captures; bound resolution without losing text quality."""
    from PySide6 import QtCore
    sample = image.scaled(32, 32)
    if len({sample.pixelColor(x, y).rgb() for x in range(32) for y in range(32)}) < 2:
        raise RuntimeError('Window capture returned a uniform blank image')
    if image.width() > max_width:
        image = image.scaledToWidth(max_width, QtCore.Qt.SmoothTransformation)
    if not image.save(str(output), 'PNG'):
        raise RuntimeError('Could not save Houdini screenshot')
    return image.width(), image.height()
