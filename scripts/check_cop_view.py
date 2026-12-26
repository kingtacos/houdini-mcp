"""Offline checks for view_cop (T66): layer decoding, orientation, stats, downsampling, views, PNG and the
studio capture policy. Needs numpy: run with Houdini's Python, e.g.
/Applications/Houdini/Houdini21.0.700/Frameworks/Python.framework/Versions/3.11/bin/python3.11 scripts/check_cop_view.py"""
import struct
import sys
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools import capture_policy, cop_view      # noqa: E402


def buffer_of(array, dtype='<f4'):
    """A layer buffer as Houdini stores it: row 0 is the image bottom."""
    return np.ascontiguousarray(array[::-1]).astype(dtype).tobytes()


def picture():
    """8x4 RGBA, top-left origin: a red top row, an opaque 2x2 block at x 2-3, y 1-2 (from the top)."""
    a = np.zeros((4, 8, 4), np.float32)
    a[0, :, 0] = 1.0
    a[1:3, 2:4, :] = (0.2, 0.4, 0.6, 1.0)
    return a


class Decoding(unittest.TestCase):
    def test_float_and_fixed_storage(self):
        a = picture()
        back = cop_view.layer_array(buffer_of(a), 8, 4, 4, 'Float32')
        self.assertTrue(np.allclose(back[::-1], a))
        fixed = cop_view.layer_array(buffer_of(a * 255, 'u1'), 8, 4, 4, 'Fixed8')
        self.assertAlmostEqual(float(fixed.max()), 1.0)

    def test_wrong_size_is_refused(self):
        with self.assertRaises(ValueError):
            cop_view.layer_array(b'\0' * 16, 8, 4, 4, 'Float32')


class OrientationAndStats(unittest.TestCase):
    def test_top_row_comes_out_on_top(self):
        stored = cop_view.layer_array(buffer_of(picture()), 8, 4, 4, 'Float32')
        image = cop_view.display(stored, 'r')
        self.assertEqual(int(image[0, 0, 0]), 255)            # red top row first
        self.assertEqual(int(image[3, 0, 0]), 0)

    def test_alpha_bounds_from_the_top_left(self):
        stored = cop_view.layer_array(buffer_of(picture()), 8, 4, 4, 'Float32')
        measured, bounds = cop_view.stats(stored)
        self.assertEqual(bounds, [2, 1, 3, 2])
        self.assertEqual(measured['a']['max'], 1.0)
        self.assertEqual(measured['r']['max'], 1.0)

    def test_no_alpha_no_bounds_and_nonfinite_counted(self):
        a = np.zeros((2, 2, 3), np.float32)
        a[0, 0, 1] = np.nan
        measured, bounds = cop_view.stats(a)
        self.assertIsNone(bounds)
        self.assertEqual(measured['g_nonfinite'], 1)


class ViewsAndSize(unittest.TestCase):
    def test_downsample_keeps_aspect_and_averages(self):
        a = np.ones((1024, 1024, 4), np.float32)
        small = cop_view.downsample(a, 512)
        self.assertEqual(small.shape, (512, 512, 4))
        self.assertTrue(np.allclose(small, 1.0))
        self.assertEqual(cop_view.downsample(a, 2048).shape, (1024, 1024, 4))

    def test_views_and_their_refusals(self):
        rgba = picture()
        for view in cop_view.CHANNELS:
            self.assertEqual(cop_view.display(rgba, view).shape, (4, 8, 3))
        mono = np.zeros((4, 8, 1), np.float32)
        for view in ('alpha', 'rgba_checker', 'g'):
            with self.assertRaises(ValueError):
                cop_view.display(mono, view)
        self.assertEqual(cop_view.display(mono, 'rgb').shape, (4, 8, 3))

    def test_exposure_brightens(self):
        a = np.full((2, 2, 3), 0.1, np.float32)
        self.assertGreater(int(cop_view.display(a, 'rgb', 2)[0, 0, 0]), int(cop_view.display(a, 'rgb', 0)[0, 0, 0]))

    def test_png_is_a_valid_image(self):
        image = cop_view.display(picture(), 'rgb')
        data = cop_view.encode_png(image)
        self.assertTrue(data.startswith(b'\x89PNG\r\n\x1a\n'))
        width, height = struct.unpack('>II', data[16:24])
        self.assertEqual((width, height), (8, 4))
        start = data.index(b'IDAT') + 4
        length = struct.unpack('>I', data[start - 8:start - 4])[0]
        raw = zlib.decompress(data[start:start + length])
        self.assertEqual(len(raw), 4 * (1 + 8 * 3))


class FakeLayer:
    def __init__(self, array):
        self.array = array

    def bufferResolution(self):
        return self.array.shape[1], self.array.shape[0]

    def storageType(self):
        return 'imageLayerStorageType.Float32'

    def channelCount(self):
        return self.array.shape[2]

    def allBufferElements(self):
        return buffer_of(self.array)

    def dataWindow(self):            # Houdini returns a hou.BoundingRect: min()/max() corners
        return SimpleNamespace(min=lambda: (0.0, 0.0), max=lambda: (float(self.array.shape[1]), float(self.array.shape[0])))

    displayWindow = dataWindow


class View(unittest.TestCase):
    def hou(self, layer):
        class CopNode:
            def path(self):
                return '/obj/x/cop'

            def outputNames(self):
                return ['rgba', 'mask']

            def outputDataTypes(self):
                return ['RGBA', 'Geometry']

            def layer(self, index=0):
                return layer if index == 0 else None

            def layerAtFrame(self, frame, index=0):
                return layer if index == 0 else None
        node = CopNode()
        return SimpleNamespace(CopNode=CopNode, node=lambda path: node if path == '/obj/x/cop' else None)

    def test_view_returns_image_and_numbers(self):
        data, used, info = cop_view.view(self.hou(FakeLayer(picture())), '/obj/x/cop', 'rgba', image_format='png')
        self.assertEqual(used, 'png')
        self.assertTrue(data.startswith(b'\x89PNG'))
        self.assertEqual((info['resolution'], info['alpha_bounds'], info['output']), ([8, 4], [2, 1, 3, 2], 'rgba'))
        self.assertEqual(info['data_window'], [0.0, 0.0, 8.0, 4.0])

    def test_non_image_output_and_non_cop_are_refused(self):
        hou = self.hou(FakeLayer(picture()))
        with self.assertRaisesRegex(ValueError, 'not an image layer'):
            cop_view.view(hou, '/obj/x/cop', 1)
        with self.assertRaisesRegex(ValueError, 'not a COP'):
            cop_view.view(hou, '/obj/other')


class StudioPolicy(unittest.TestCase):
    def test_pcoip_only_on_studio(self):
        self.assertIn('view_cop', capture_policy.STILLS)
        relay = SimpleNamespace(is_studio=True, route='relay', reply_mode='limited')
        with self.assertRaises(PermissionError):
            capture_policy.check(relay, 'view_cop')
        capture_policy.check(SimpleNamespace(is_studio=True, route='pcoip', reply_mode='packed'), 'view_cop')
        capture_policy.check(SimpleNamespace(is_studio=False), 'view_cop')


if __name__ == '__main__':
    unittest.main(verbosity=1)
