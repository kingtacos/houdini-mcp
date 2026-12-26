"""A status light in each visible Network Editor; click it for the connection's details.

Houdini supplies Qt. No scene nodes, network shape layers or UI hooks are changed.
"""
from PySide6 import QtCore, QtGui, QtWidgets


class StatusDot(QtWidgets.QWidget):
    def __init__(self, parent, on_click=None):
        super().__init__(parent)
        self.on_click = on_click
        self.setObjectName('houdini_session_connection_dot')
        self.setFixedSize(14, 14)
        # Houdini's GPU-drawn window can cover a non-native Qt child even when
        # isVisible()/grab() succeed. Give the dot its own native child surface.
        self.setAttribute(QtCore.Qt.WA_NativeWindow)
        # X11 studio desktops may have no compositor, so a translucent native child
        # shows as a dark square there. Shape the native window to the dot instead
        # (an X shape mask needs no compositor): nothing outside the circle exists.
        self.shaped = QtWidgets.QApplication.platformName() == 'xcb'
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground, not self.shaped)
        # Clickable for its details (artist 2026-10-15); the shape mask keeps the area to the dot.
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setToolTip('Session Tools connection: click for details')
        self.setAttribute(QtCore.Qt.WA_NoSystemBackground, not self.shaped)
        self.setFocusPolicy(QtCore.Qt.NoFocus)
        if self.shaped:
            self.setMask(QtGui.QRegion(QtCore.QRect(1, 1, 12, 12), QtGui.QRegion.Ellipse))

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton and self.on_click is not None:
            self.on_click(self)
        event.accept()

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        if self.shaped:
            # The mask's edge pixels show this, not the desktop: the rim colour.
            painter.fillRect(self.rect(), QtGui.QColor('#173d27'))
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setPen(QtGui.QPen(QtGui.QColor('#173d27'), 1))
        painter.setBrush(QtGui.QColor('#46db78'))
        painter.drawEllipse(QtCore.QRectF(2, 2, 10, 10))


def overlay_parent(window, global_position):
    """On X11, put the native dot above the drawable, not beside it."""
    if QtWidgets.QApplication.platformName() == 'xcb':
        child = window.childAt(window.mapFromGlobal(global_position))
        while child is not None and child != window:
            if child.objectName() == 'RE_GLDrawable':
                return child
            child = child.parentWidget()
    return window


def _duration(seconds):
    seconds = int(max(0, seconds))
    return '%d:%02d:%02d' % (seconds // 3600, seconds % 3600 // 60, seconds % 60)


def status_lines(bridge, now=None):
    """What the light's details show: the PCoIP relay agent's and the backup relay's own state
    (no tokens), or the local bridge."""
    import time
    now = time.monotonic() if now is None else now
    if not getattr(bridge.operations, 'is_studio', False):
        return ['Local connection: ' + ('running' if bridge.thread.is_alive() else 'stopped'),
                'Queued requests: %d' % bridge.jobs.qsize()]
    lines = []
    from .pcoip_agent import _running
    agents = [agent for agent in _running() if agent.bridge is bridge]
    if not agents:
        lines.append('PCoIP relay: not running (Session Tools → Start PCoIP Relay)')
    for agent in agents:
        st = agent.status()
        state = 'connected' if pcoip_active(bridge) else ('no PCoIP session' if not st['session'] else
                 'reconnect PCoIP (its audio was stuck and was restarted)' if st.get('needs_reconnect') else 'not answering')
        counts = st['counts']
        lines += ['PCoIP relay: %s' % state,
                  '  up %s, agent %s, route %s' % (_duration(st['uptime_seconds']), st['agent'], st['route']),
                  '  session %s (restarts %d), recorder %s' % (st['session'] or 'none', st['session_restarts'],
                                                               'running' if st['recording'] else 'stopped'),
                  '  commands %d, responses %d, errors %d' % (counts['commands'], counts['responses'], counts['errors']),
                  '  queued: %d commands, %d responses' % (st['queued_commands'], st['queued_responses']),
                  '  frames %d, CRC failures %d, messages %d, gaps %d, repeats %d' % (
                      st['frames'], st['crc_failures'], st['messages'], st['gaps'], st['repeats']),
                  '  restarts: recorder %d, player %d, underruns %d' % (
                      st['record_restarts'], st['play_restarts'], st['play_underruns']),
                  '  replays %d, bad token %d, undecodable %d' % (
                      counts['replays'], counts['bad_token'], counts['undecodable'])]
        if st['last_error']:
            lines.append('  last error: ' + st['last_error'])
    from . import remote
    agent = remote._agent
    if agent is None or agent.bridge is not bridge or agent.stopped.is_set():
        lines.append('Backup relay: off' + (' (%s)' % agent.status if agent is not None and agent.status else ''))
    else:
        left = min(agent.started_at + agent.maximum_seconds, agent.last_command_at + agent.idle_seconds) - now
        lines += ['Backup relay: %s' % agent.status,
                  '  up %s, last command %s ago, times out in %s' % (
                      _duration(now - agent.started_at), _duration(now - agent.last_command_at), _duration(left))]
    return lines


class DetailsPopup(QtWidgets.QFrame):
    """The light's details: a popup that closes on any click outside it, with Copy."""

    def __init__(self, lines, parent=None):
        super().__init__(parent, QtCore.Qt.Popup)
        self.setObjectName('houdini_session_connection_details')
        self.setFrameShape(QtWidgets.QFrame.StyledPanel)
        layout = QtWidgets.QVBoxLayout(self)
        self.text = '\n'.join(lines)
        label = QtWidgets.QLabel(self.text)
        label.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        layout.addWidget(label)
        copy = QtWidgets.QPushButton('Copy')
        copy.clicked.connect(lambda: QtWidgets.QApplication.clipboard().setText(self.text))
        row = QtWidgets.QHBoxLayout()
        row.addStretch()
        row.addWidget(copy)
        layout.addLayout(row)


def watched_widgets(window):
    """The window and its canvases: where layout-ending events arrive."""
    return [window] + window.findChildren(QtWidgets.QWidget, 'RE_GLDrawable')


def pcoip_active(bridge):
    """The PCoIP relay feeds this bridge: its agent is running with every loop alive, a PCoIP
    session is up and the microphone recorder runs (it only does while a session does)."""
    from .pcoip_agent import _running
    for agent in _running():
        recorder = agent.recorder
        if (agent.bridge is bridge and not agent.stopped.is_set()
                and all(thread.is_alive() for thread in agent.threads)
                and (agent.session_probe is None or agent.session is not None)
                and recorder is not None and getattr(recorder, 'alive', lambda: True)()
                and not getattr(agent, 'needs_reconnect', None)):       # F93: a dead session is not connected
            return True
    return False


def relay_active(bridge):
    # A studio listener can outlive Stop or its six-hour limit.
    from . import remote
    agent = remote._agent
    return bool(agent and agent.bridge is bridge and agent.thread.is_alive()
                and not agent.stopped.is_set() and agent.status == 'Connected')


def connection_active(bridge):
    """Green when commands can reach this Houdini: locally its bridge thread; in the studio the
    PCoIP relay or the backup relay."""
    if not getattr(bridge.operations, 'is_studio', False):
        return bridge.thread.is_alive()
    return pcoip_active(bridge) or relay_active(bridge)


class LayoutWatcher(QtCore.QObject):
    """Event filter on the windows and canvases that hold Network Editors. Houdini draws every
    pane into one canvas and sends Qt no event when a pane moves inside it, so the dots follow
    the events that end a layout change: a mouse release (divider drags, tab clicks), a key
    release (maximise, layout hotkeys) and resizes. It only schedules a refresh."""

    EVENTS = (QtCore.QEvent.MouseButtonRelease, QtCore.QEvent.KeyRelease, QtCore.QEvent.Resize,
              QtCore.QEvent.Show)

    def __init__(self, schedule):
        super().__init__()
        self.schedule = schedule

    def eventFilter(self, watched, event):
        if event.type() in self.EVENTS:
            self.schedule()
        return False


class ConnectionIndicator:
    # Event-driven positions; the timer is only a slow fallback for the on/off state and for
    # changes no event reports (artist 2026-10-15: no polling several times a second).
    FALLBACK_MS = 3000
    # After the event and once more when Houdini has finished laying the panes out.
    SETTLE_MS = (30, 300)

    def __init__(self, bridge):
        self.bridge = bridge
        self.dots = {}
        self.watched = {}
        self.stopped = False
        self.pending = False
        self.watcher = LayoutWatcher(self.schedule)
        self.timer = QtCore.QTimer()
        self.timer.setInterval(self.FALLBACK_MS)
        self.timer.timeout.connect(self.refresh)
        self.refresh()
        self.timer.start()

    def schedule(self):
        if self.stopped or self.pending:
            return
        self.pending = True
        QtCore.QTimer.singleShot(self.SETTLE_MS[0], self._settle)
        QtCore.QTimer.singleShot(self.SETTLE_MS[1], self.refresh)

    def _settle(self):
        self.pending = False
        self.refresh()

    def watch(self, widgets):
        """Filter these widgets' events (once each); forget ones Qt has deleted."""
        for key, widget in list(self.watched.items()):
            try:
                widget.objectName()
            except RuntimeError:
                del self.watched[key]
        for widget in widgets:
            if widget is not None and id(widget) not in self.watched:
                widget.installEventFilter(self.watcher)
                self.watched[id(widget)] = widget

    def refresh(self):
        # A queued timer callback must not recreate widgets after shutdown.
        if self.stopped:
            return
        active = connection_active(self.bridge)
        panes = {}
        if active:
            for pane in self.bridge.hou.ui.paneTabs():
                if (pane.type() == self.bridge.hou.paneTabType.NetworkEditor
                        and (pane.isCurrentTab() or pane.pane() is None)):
                    panes[pane.name()] = pane
        for name in list(self.dots):
            if name not in panes:
                self.remove(name)
        for name, pane in panes.items():
            try:
                window = pane.qtParentWindow()
                rect = pane.qtScreenGeometry()
                # HOM canvas dimensions are physical pixels; Qt uses logical pixels.
                scale = rect.width() / max(1, pane.size()[0])
                toolbar = (pane.size()[1] - pane.screenBounds().size()[1]) * scale
                global_position = rect.topLeft() + QtCore.QPoint(12, round(toolbar) + 12)
                parent = overlay_parent(window, global_position)
                self.watch(watched_widgets(window))
                dot = self.dots.get(name)
                if dot is not None and dot.parentWidget() != parent:
                    self.remove(name)
                    dot = None
                if dot is None:
                    dot = StatusDot(parent, self.show_details)
                    self.dots[name] = dot
                dot.move(parent.mapFromGlobal(global_position))
                dot.show()
                dot.raise_()
            except (RuntimeError, self.bridge.hou.ObjectWasDeleted):
                # Pane/window teardown can invalidate a Qt wrapper between ticks.
                self.remove(name)

    def show_details(self, dot):
        try:
            lines = status_lines(self.bridge)
        except Exception as error:   # the details must never break the light
            lines = ['Could not read the connection state: %s: %s' % (type(error).__name__, error)]
        popup = DetailsPopup(lines, dot.window())
        popup.adjustSize()
        popup.move(dot.mapToGlobal(QtCore.QPoint(0, dot.height() + 4)))
        popup.show()
        self.popup = popup
        return popup

    def remove(self, name):
        dot = self.dots.pop(name)
        try:
            dot.hide()
            dot.deleteLater()
        except RuntimeError:
            pass  # Its parent window already destroyed it.

    def stop(self):
        if self.stopped:
            return
        self.stopped = True
        self.timer.stop()
        self.timer.timeout.disconnect(self.refresh)
        for widget in self.watched.values():
            try:
                widget.removeEventFilter(self.watcher)
            except RuntimeError:
                pass
        self.watched.clear()
        for name in list(self.dots):
            self.remove(name)
        self.timer.deleteLater()
