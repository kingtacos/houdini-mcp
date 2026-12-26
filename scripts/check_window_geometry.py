"""Offline checks for window_geometry: stale top-level windows get their window handle's geometry back,
everything else is left alone. No Houdini or Qt. Run: python3 scripts/check_window_geometry.py"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools import window_geometry      # noqa: E402


class Rect(tuple):
    def x(self): return self[0]
    def y(self): return self[1]
    def width(self): return self[2]
    def height(self): return self[3]


class Handle:
    def __init__(self, rect, visible=True): self.rect, self.visible = rect, visible
    def geometry(self): return self.rect
    def isVisible(self): return self.visible


class Widget:
    def __init__(self, name, widget, window, visible=True, kind='WindowType.Window', is_window=True):
        self.name, self.rect, self.handle = name, Rect(widget), Handle(Rect(window)) if window else None
        self.visible, self.kind, self.is_window, self.set = visible, kind, is_window, []

    def isVisible(self): return self.visible
    def isWindow(self): return self.is_window
    def windowType(self): return self.kind
    def windowHandle(self): return self.handle
    def geometry(self): return self.rect
    def objectName(self): return self.name

    def setGeometry(self, rect):
        self.set.append(rect)
        self.rect = rect


class App:
    def __init__(self, widgets): self.widgets = widgets
    def topLevelWidgets(self): return self.widgets


class Resync(unittest.TestCase):
    def test_stale_main_window_gets_the_window_geometry(self):
        main = Widget('houdini', (4, -863, 3200, 1668), (0, 54, 3200, 1668))     # measured on studio
        fixed = window_geometry.resync(App([main]))
        self.assertEqual(main.rect, (0, 54, 3200, 1668))
        self.assertEqual(fixed, [{'window': 'houdini', 'was': [4, -863, 3200, 1668], 'now': [0, 54, 3200, 1668]}])

    def test_agreeing_hidden_popup_and_handleless_windows_are_left_alone(self):
        widgets = [Widget('ok', (0, 54, 10, 10), (0, 54, 10, 10)),
                   Widget('hidden', (0, 0, 10, 10), (5, 5, 10, 10), visible=False),
                   Widget('menu', (0, 0, 10, 10), (5, 5, 10, 10), kind='WindowType.Popup'),
                   Widget('tip', (0, 0, 10, 10), (5, 5, 10, 10), kind='WindowType.ToolTip'),
                   Widget('child', (0, 0, 10, 10), (5, 5, 10, 10), is_window=False),
                   Widget('nohandle', (0, 0, 10, 10), None),
                   Widget('offscreen', (0, 0, 0, 0), (0, 0, 640, 480))]   # studio's hidden helpers
        widgets[-1].handle.visible = False
        self.assertEqual(window_geometry.resync(App(widgets)), [])
        self.assertTrue(all(not w.set for w in widgets))

    def test_floating_panel_is_fixed_too(self):
        panel = Widget('floating', (100, -800, 600, 400), (100, 100, 600, 400))
        window_geometry.resync(App([Widget('main', (0, 54, 9, 9), (0, 54, 9, 9)), panel]))
        self.assertEqual(panel.rect, (100, 100, 600, 400))


if __name__ == '__main__':
    unittest.main(verbosity=1)
