"""view_cop (T66): a Copernicus COP output as a small image, made in Houdini from the layer's own data.

Agents had no way to look at a COP: capture_houdini shows Scene Viewers only, and reading a whole layer
through execute_python overruns the PCoIP reply cap (a 1024² RGBA float layer is 16.8 MB). Here the layer
(hou.CopNode.layer / layerAtFrame: cooks that COP only, never the viewer, flipbook or frame) is read once
with allBufferElements, turned into a numpy array, measured at full resolution, area-downsampled and
encoded; only the image (tens of KB) and the numbers travel. Studio images follow T52 (capture_policy:
PCoIP route only, never the relay).

Orientation: buffer row 0 is the bottom of the image (image space y = -1), so rows are flipped for display
and the reported bounds are image pixels with (0, 0) at the top left, as the image shows them.
Colour: layers hold linear values; the colour views are exposed by 2**exposure and given the sRGB curve,
the alpha/channel views are shown linear. Standard library and numpy (bundled with Houdini) only.
"""
import struct
import zlib

CHANNELS = ('rgb', 'alpha', 'rgba_checker', 'r', 'g', 'b')
DTYPES = {'Float32': ('<f4', None), 'Float16': ('<f2', None), 'Fixed8': ('u1', 255.0), 'Fixed16': ('<u2', 65535.0),
          'Int8': ('i1', None), 'Int16': ('<i2', None), 'Int32': ('<i4', None)}
ALPHA_THRESHOLD = 0.01
CHECKER = 16        # checker square size in output pixels


def layer_array(data, width, height, channels, storage):
    """(height, width, channels) float32 array of a layer's buffer, row 0 at the bottom as stored."""
    import numpy as np
    dtype, scale = DTYPES[storage]
    array = np.frombuffer(bytes(data), dtype=dtype)
    if array.size != width * height * channels:
        raise ValueError('layer buffer has %d values, expected %d x %d x %d' % (array.size, width, height, channels))
    array = array.reshape(height, width, channels).astype(np.float32)
    return array / scale if scale else array


def stats(array, threshold=ALPHA_THRESHOLD):
    """Per-channel min/max/mean (full resolution, NaN-safe) and, with alpha, the top-left-origin pixel bounds
    [x0, y0, x1, y1] (inclusive) of alpha > threshold, or None when nothing passes."""
    import numpy as np
    channels = array.shape[2]
    names = {1: ('v',), 2: ('v', 'a'), 3: ('r', 'g', 'b'), 4: ('r', 'g', 'b', 'a')}.get(channels) or tuple(
        'c%d' % i for i in range(channels))
    out = {}
    for index, name in enumerate(names):
        plane = array[:, :, index]
        finite = plane[np.isfinite(plane)]
        out[name] = ({'min': round(float(finite.min()), 6), 'max': round(float(finite.max()), 6),
                      'mean': round(float(finite.mean()), 6)} if finite.size else None)
        if finite.size != plane.size:
            out[name + '_nonfinite'] = int(plane.size - finite.size)
    bounds = None
    if names[-1] == 'a':
        flipped = array[::-1, :, -1]
        rows = np.nonzero((flipped > threshold).any(axis=1))[0]
        cols = np.nonzero((flipped > threshold).any(axis=0))[0]
        if rows.size:
            bounds = [int(cols[0]), int(rows[0]), int(cols[-1]), int(rows[-1])]
    return out, bounds


def downsample(array, max_width):
    """Area average to at most max_width wide (whole-pixel factor), keeping the aspect."""
    import numpy as np
    height, width, channels = array.shape
    factor = max(1, -(-width // max_width))
    if factor == 1:
        return array
    h, w = height // factor * factor, width // factor * factor
    cropped = np.nan_to_num(array[:h, :w], nan=0.0, posinf=0.0, neginf=0.0)
    return cropped.reshape(h // factor, factor, w // factor, factor, channels).mean(axis=(1, 3))


def _srgb(linear):
    import numpy as np
    linear = np.clip(linear, 0.0, 1.0)
    return np.where(linear <= 0.0031308, linear * 12.92, 1.055 * np.power(linear, 1 / 2.4) - 0.055)


def display(array, channels='rgb', exposure=0.0):
    """(height, width, 3) uint8 image, top row first, of the chosen view."""
    import numpy as np
    if channels not in CHANNELS:
        raise ValueError('channels must be one of: ' + ', '.join(CHANNELS))
    count = array.shape[2]
    array = np.nan_to_num(array, nan=0.0, posinf=1.0, neginf=0.0)
    gain = 2.0 ** float(exposure)
    has_alpha = count in (2, 4)
    colour = array[:, :, :3] if count >= 3 else np.repeat(array[:, :, :1], 3, axis=2)
    if channels == 'rgb':
        out = _srgb(colour * gain)
    elif channels in ('r', 'g', 'b'):
        if count < 3:
            raise ValueError('this layer has no %s channel (%d channel%s)' % (channels, count, '' if count == 1 else 's'))
        plane = array[:, :, 'rgb'.index(channels)]
        out = np.repeat(np.clip(plane * gain, 0, 1)[:, :, None], 3, axis=2)
    elif channels == 'alpha':
        if not has_alpha:
            raise ValueError('this layer has no alpha (%d channel%s)' % (count, '' if count == 1 else 's'))
        out = np.repeat(np.clip(array[:, :, -1], 0, 1)[:, :, None], 3, axis=2)
    else:   # rgba_checker: the colour over a grey checker by its alpha
        if not has_alpha:
            raise ValueError('rgba_checker needs alpha; this layer has %d channel%s' % (count, '' if count == 1 else 's'))
        height, width = array.shape[:2]
        ys, xs = np.mgrid[0:height, 0:width]
        board = np.where(((ys // CHECKER) + (xs // CHECKER)) % 2, 0.6, 0.4)[::-1][:, :, None]
        alpha = np.clip(array[:, :, -1:], 0, 1)
        out = _srgb(colour * gain) * alpha + board * (1 - alpha)
    return (np.clip(out[::-1], 0, 1) * 255 + 0.5).astype(np.uint8)


def encode_png(rgb):
    """PNG bytes of a (height, width, 3) uint8 array (standard library only)."""
    height, width = rgb.shape[:2]
    raw = b''.join(b'\x00' + rgb[row].tobytes() for row in range(height))

    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b''))


def encode_jpeg(rgb, quality=88):
    """JPEG bytes through Houdini's Qt, or None where Qt is not available."""
    try:
        from PySide6 import QtCore, QtGui
    except ImportError:
        return None
    height, width = rgb.shape[:2]
    data = rgb.tobytes()
    image = QtGui.QImage(data, width, height, width * 3, QtGui.QImage.Format_RGB888)
    buffer = QtCore.QBuffer()
    buffer.open(QtCore.QIODevice.WriteOnly)
    if not image.save(buffer, 'JPEG', quality):
        return None
    return bytes(buffer.data())


def _rect(rect):
    """[x0, y0, x1, y1] of a hou.BoundingRect (or a plain sequence in checks)."""
    if hasattr(rect, 'min') and hasattr(rect, 'max'):
        low, high = rect.min(), rect.max()
        return [round(float(low[0]), 3), round(float(low[1]), 3), round(float(high[0]), 3), round(float(high[1]), 3)]
    return [float(v) for v in rect]


def view(hou, path, output=0, frame=None, max_width=512, channels='rgb', exposure=0.0, image_format='jpeg'):
    """The COP output's image bytes and facts: (bytes, format, info)."""
    node = hou.node(path)
    if node is None or not isinstance(node, hou.CopNode):
        raise ValueError('%s is not a COP node.' % path)
    if not isinstance(max_width, int) or not 64 <= max_width <= 2048:
        raise ValueError('max_width must be between 64 and 2048')
    if image_format not in ('jpeg', 'png'):
        raise ValueError("image_format must be 'jpeg' or 'png'")
    names = list(node.outputNames())
    if isinstance(output, str):
        if output not in names:
            raise ValueError('%s has no output %r (outputs: %s)' % (path, output, ', '.join(names)))
        output = names.index(output)
    layer = node.layerAtFrame(frame, output) if frame is not None else node.layer(output)
    if layer is None:
        kinds = [str(t).split('.')[-1] for t in node.outputDataTypes()]
        raise ValueError('%s output %d is not an image layer (outputs: %s)' % (
            path, output, ', '.join('%s=%s' % pair for pair in zip(names, kinds))))
    width, height = layer.bufferResolution()
    storage = str(layer.storageType()).split('.')[-1]
    array = layer_array(layer.allBufferElements(), width, height, layer.channelCount(), storage)
    measured, bounds = stats(array)
    picture = display(downsample(array, max_width), channels, exposure)
    data = encode_jpeg(picture) if image_format == 'jpeg' else None
    used = 'jpeg' if data is not None else 'png'
    if data is None:
        data = encode_png(picture)
    info = {'path': node.path(), 'output': names[output] if output < len(names) else output, 'frame': frame,
            'resolution': [width, height], 'channels': layer.channelCount(), 'storage': storage,
            'data_window': _rect(layer.dataWindow()), 'display_window': _rect(layer.displayWindow()),
            'stats': measured, 'alpha_bounds': bounds, 'alpha_threshold': ALPHA_THRESHOLD,
            'image_size': [picture.shape[1], picture.shape[0]], 'view': channels, 'exposure': exposure,
            'orientation': 'top row first; bounds are [x0, y0, x1, y1] from the top left'}
    return data, used, info
