"""Keep Houdini's window geometry in step with the window system after a screen change.

Measured on studio Houdini 21.0.700 (PCoIP hub, artist-approved 2026-10-29): after the X resolution changed
(1920×1080 → 3200×1760), Qt's screen was right but the main window's QWidget geometry stayed stale
(4, -863) while its QWindow and the real X window were at (0, 54). Houdini places popups from the widget
geometry, so menus opened ~900 px off. Setting the widget geometry from its window handle fixed it live,
with the window still maximized and no flicker.

install() connects these to one debounced timer: every screen's geometryChanged (and screens added/removed);
the main window's own handle moving or resizing (xChanged/yChanged/widthChanged/heightChanged), since the window
manager can move the real window without any screen signal (2026-10-30: stale again at y -900 with the watch
never having fired); coming back to Houdini (applicationStateChanged to Active); and once at install, in case
Houdini started already stale. When it fires, each visible top-level native window whose widget geometry differs
from its window handle's gets it back. Windows that already agree are left alone, so this does nothing on
unaffected machines.
"""
SETTLE_MS = 500           # lets the window manager finish re-maximizing first
VERSION = 2               # an update adds what a running Houdini's older install lacks
SKIP_TYPES = ('Popup', 'ToolTip', 'SplashScreen', 'Desktop')
_state = globals().get('_state', {'installed': False, 'last': None})


def stale_windows(widgets):
    """[(widget, window geometry)] for visible top-level windows whose widget geometry is stale."""
    stale = []
    for widget in widgets:
        if not widget.isVisible() or not widget.isWindow():
            continue
        if str(widget.windowType()).split('.')[-1] in SKIP_TYPES:
            continue
        handle = widget.windowHandle()
        if handle is None or not handle.isVisible():   # off-screen helpers (studio: four 0x0 QWidgets)
            continue
        actual = handle.geometry()
        if widget.geometry() != actual:
            stale.append((widget, actual))
    return stale


def resync(app):
    fixed = []
    for widget, actual in stale_windows(app.topLevelWidgets()):
        before = widget.geometry()
        widget.setGeometry(actual)
        fixed.append({'window': widget.objectName() or type(widget).__name__,
                      'was': [before.x(), before.y(), before.width(), before.height()],
                      'now': [actual.x(), actual.y(), actual.width(), actual.height()]})
    _state['last'] = fixed
    return fixed


def install(hou_module=None):
    """Connect once per Houdini session; safe to call again (reinstall, module reload)."""
    if hou_module is None:
        import hou as hou_module
    if not hou_module.isUIAvailable():
        return {'installed': False, 'reason': 'Houdini UI is unavailable'}
    from PySide6 import QtCore, QtWidgets
    app = QtWidgets.QApplication.instance()
    if app is None:
        return {'installed': False, 'reason': 'no QApplication'}
    done = app.property('session_tools_window_geometry') or 0
    if done is True:                                     # the first version stored True
        done = 1
    if done >= VERSION:
        return {'installed': True, 'already': True}
    timer = _state.get('timer')
    if timer is None:
        timer = QtCore.QTimer(app)
        timer.setSingleShot(True)
        timer.setInterval(SETTLE_MS)
        timer.timeout.connect(lambda: resync(app))
        _state['timer'] = timer

    def poke(*_):
        timer.start()

    if done < 1:
        for screen in app.screens():
            screen.geometryChanged.connect(poke)
        app.screenAdded.connect(lambda screen: (screen.geometryChanged.connect(poke), timer.start()))
        app.screenRemoved.connect(poke)
    handle = hou_module.qt.mainWindow().windowHandle()
    if handle is not None:
        for signal in (handle.xChanged, handle.yChanged, handle.widthChanged, handle.heightChanged):
            signal.connect(poke)
    app.applicationStateChanged.connect(lambda state: state == QtCore.Qt.ApplicationActive and timer.start())
    timer.start()                                        # Houdini may have started already stale
    app.setProperty('session_tools_window_geometry', VERSION)
    _state['installed'] = True
    return {'installed': True, 'version': VERSION, 'screens': len(app.screens())}


def status():
    return dict(_state)
