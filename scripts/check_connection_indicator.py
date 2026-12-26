"""Local GUI checks for connection status, panes, lifecycle and artist state."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CHECK = '''
from types import SimpleNamespace
from PySide6 import QtCore, QtWidgets
from houdini_session_tools import bridge, connection_indicator, remote
import threading
import time
b = bridge._bridge
light = b.indicator
assert len(light.dots) > 0
initial_panes = set(light.dots)
pane = next(p for p in hou.ui.paneTabs() if p.type()==hou.paneTabType.NetworkEditor and p.isCurrentTab())
dot = light.dots[pane.name()]
assert dot.isVisible()
assert dot.testAttribute(QtCore.Qt.WA_NativeWindow)
assert dot.testAttribute(QtCore.Qt.WA_TranslucentBackground) != dot.shaped
assert dot.mask().isEmpty() != dot.shaped
assert not dot.testAttribute(QtCore.Qt.WA_TransparentForMouseEvents)   # click for details
# A click opens the details popup (a snapshot of the relay state, no tokens) and nothing else.
from PySide6 import QtGui as _QtGui
_press = _QtGui.QMouseEvent(QtCore.QEvent.MouseButtonPress, QtCore.QPointF(7, 7), QtCore.QPointF(dot.mapToGlobal(QtCore.QPoint(7, 7))),
                            QtCore.Qt.LeftButton, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier)
QtCore.QCoreApplication.sendEvent(dot, _press)
_popup = light.popup
assert _popup.isVisible() and _popup.text
assert ('PCoIP relay' in _popup.text) if b.operations.is_studio else ('Local connection' in _popup.text)
assert b.token not in _popup.text
_popup.close()
assert dot.focusPolicy() == QtCore.Qt.NoFocus
image=dot.grab().toImage()
assert image.pixelColor(image.width()//2,image.height()//2).green() > 180
def artist_state():
    return (hou.frame(),hou.hipFile.path(),hou.hipFile.hasUnsavedChanges(),
            [n.path() for n in hou.selectedNodes()],str(pane.visibleBounds()),pane.pwd().path(),
            hou.updateModeSetting(),
            [(n.path(),n.isDisplayFlagSet())
             for n in hou.node('/obj').children() if isinstance(n,hou.ObjNode)])
before = artist_state()

# Linux routing can be checked without touching Houdini's native panes.
from unittest.mock import patch
drawable = SimpleNamespace(objectName=lambda:'RE_GLDrawable')
leaf = SimpleNamespace(objectName=lambda:'child',parentWidget=lambda:drawable)
fake_window = SimpleNamespace(mapFromGlobal=lambda point:pane.qtScreenGeometry().topLeft(),
                              childAt=lambda point:leaf)
with patch.object(QtWidgets.QApplication, 'platformName', return_value='xcb'):
    assert connection_indicator.overlay_parent(fake_window, QtCore.QPoint()) is drawable
    linux_dot = connection_indicator.StatusDot(None)
    assert linux_dot.shaped and not linux_dot.mask().isEmpty()
    assert linux_dot.mask().boundingRect() == QtCore.QRect(1, 1, 12, 12)
    assert not linux_dot.testAttribute(QtCore.Qt.WA_TranslucentBackground)
    linux_dot.deleteLater()
    fake_window.childAt=lambda point:None
    assert connection_indicator.overlay_parent(fake_window, QtCore.QPoint()) is fake_window

# Verify status semantics without a studio connection, network or scene mutation.
old_agent = remote._agent
try:
    alive = SimpleNamespace(is_alive=lambda:True)
    dummy = SimpleNamespace(operations=SimpleNamespace(is_studio=True),thread=alive)
    remote._agent = SimpleNamespace(bridge=dummy,thread=alive,
                                    stopped=__import__('threading').Event(),status='Connected')
    assert connection_indicator.connection_active(dummy)
    remote._agent.status = 'Connecting'
    assert not connection_indicator.connection_active(dummy)
    remote._agent.status = 'Connected'
    remote._agent.stopped.set()
    assert not connection_indicator.connection_active(dummy)
    remote._agent = None
    assert not connection_indicator.connection_active(dummy)
    dummy.operations.is_studio = False
    assert connection_indicator.connection_active(dummy)
    dummy.thread = SimpleNamespace(is_alive=lambda:False)
    assert not connection_indicator.connection_active(dummy)

    # The PCoIP relay lights the dot on its own (backup relay off), and only while it can answer.
    from houdini_session_tools import pcoip_agent
    dummy.operations.is_studio = True
    dummy.thread = alive
    remote._agent = None
    recorder = SimpleNamespace(alive=lambda: True)
    pcoip = SimpleNamespace(bridge=dummy, stopped=threading.Event(), threads=[alive, alive],
                            session_probe=lambda: (1,), session=(1,), recorder=recorder)
    running = pcoip_agent._running()
    running.append(pcoip)
    try:
        assert connection_indicator.connection_active(dummy)
        pcoip.session, pcoip.recorder = None, None          # no PCoIP session: recorder stopped
        assert not connection_indicator.connection_active(dummy)
        pcoip.session, pcoip.recorder = (1,), SimpleNamespace(alive=lambda: False)
        assert not connection_indicator.connection_active(dummy)
        pcoip.recorder = recorder
        pcoip.threads = [alive, SimpleNamespace(is_alive=lambda: False)]
        assert not connection_indicator.connection_active(dummy)
        pcoip.threads = [alive]
        pcoip.stopped.set()
        assert not connection_indicator.connection_active(dummy)
        pcoip.stopped.clear()
        pcoip.bridge = object()                             # an agent feeding another bridge
        assert not connection_indicator.connection_active(dummy)
    finally:
        running.remove(pcoip)
    dummy.thread = SimpleNamespace(is_alive=lambda:False)

    # Exercise the actual expiry branch with no real relay or studio connection.
    def forbidden_request(*args, **kwargs):
        raise AssertionError('Expiry fixture must not contact a relay')
    agent = remote.RemoteAgent.__new__(remote.RemoteAgent)
    agent.bridge = dummy
    agent.thread = alive
    agent.stopped = threading.Event()
    agent.status = 'Connected'
    agent.idle_seconds = agent.maximum_seconds = 6 * 3600
    agent.last_command_at = time.monotonic()
    agent.started_at = agent.last_command_at - agent.maximum_seconds - 1
    agent.relay = SimpleNamespace(request=forbidden_request)
    remote._agent = agent
    dummy.operations.is_studio = True
    remote.RemoteAgent.run(agent)
    assert agent.stopped.is_set() and 'timeout' in agent.status
    assert not connection_indicator.connection_active(dummy)
finally:
    remote._agent = old_agent

# Positions follow layout events (no fast polling): the canvas is watched, its layout-ending
# events schedule one coalesced refresh, other events do nothing; the timer is a slow fallback.
from PySide6 import QtGui
assert light.timer.interval() == light.FALLBACK_MS >= 2000
canvas = dot.parentWidget()
assert id(canvas) in light.watched
scheduled = []
real_schedule = light.watcher.schedule
light.watcher.schedule = lambda: scheduled.append(1)
try:
    QtCore.QCoreApplication.sendEvent(canvas, QtGui.QResizeEvent(canvas.size(), canvas.size()))
    assert scheduled == [1]
    QtCore.QCoreApplication.sendEvent(canvas, QtCore.QEvent(QtCore.QEvent.Leave))
    assert scheduled == [1]
finally:
    light.watcher.schedule = real_schedule
light.pending = False
light.schedule(); light.schedule()
assert light.pending                     # two events, one pending refresh
end = time.monotonic() + 1
while light.pending and time.monotonic() < end:
    QtWidgets.QApplication.processEvents()
assert not light.pending and light.dots[pane.name()] is dot
# Repeated refresh must reuse the dot, rather than stack new widgets.
for _ in range(20):light.refresh()
assert light.dots[pane.name()] is dot
# Exercise pane discovery/layout in plain Qt windows, without native pane changes.
window = QtWidgets.QWidget()
other_window = QtWidgets.QWidget()
class FixturePane:
    current = True
    kind = hou.paneTabType.NetworkEditor
    parent = window
    rect = QtCore.QRect(80, 120, 300, 200)
    def name(self): return 'fixture_pane'
    def type(self): return self.kind
    def isCurrentTab(self): return self.current
    def pane(self): return object()
    def qtParentWindow(self): return self.parent
    def qtScreenGeometry(self): return self.rect
    def size(self): return (self.rect.width()*2, self.rect.height()*2)
    def screenBounds(self):
        return SimpleNamespace(size=lambda:(self.rect.width()*2,self.rect.height()*2-100))
fixture = FixturePane()
fixture_panes = [fixture]
fake_hou = SimpleNamespace(
    ui=SimpleNamespace(paneTabs=lambda:fixture_panes),
    paneTabType=hou.paneTabType, ObjectWasDeleted=hou.ObjectWasDeleted)
fake_bridge = SimpleNamespace(hou=fake_hou, operations=SimpleNamespace(is_studio=False),
                              thread=SimpleNamespace(is_alive=lambda:True))
fixture_light = connection_indicator.ConnectionIndicator(fake_bridge)
try:
    fd = fixture_light.dots[fixture.name()]
    origin = window.mapFromGlobal(fixture.rect.topLeft())
    assert fd.x()==origin.x()+12
    assert fd.y()==origin.y()+50+12
    fixture.rect = QtCore.QRect(40, 80, 500, 300)
    fixture_light.refresh()
    assert fixture_light.dots[fixture.name()] is fd
    origin = window.mapFromGlobal(fixture.rect.topLeft())
    assert fd.x()==origin.x()+12
    fixture.parent = other_window
    fixture_light.refresh()
    assert fixture_light.dots[fixture.name()].parentWidget() is other_window
    fixture.kind = hou.paneTabType.Parm
    fixture_light.refresh()
    assert not fixture_light.dots
    fixture.kind = hou.paneTabType.NetworkEditor
    fixture.current = False
    fixture_light.refresh()
    assert not fixture_light.dots
    fixture.current = True
    fixture_light.refresh()
    assert len(fixture_light.dots)==1
    fixture_panes.clear()
    fixture_light.refresh()
    assert not fixture_light.dots
finally:
    fixture_light.stop()
    window.deleteLater()
    other_window.deleteLater()
assert set(light.dots)==initial_panes
light.stop()
assert not light.dots and not light.timer.isActive() and not light.watched
light.stop()
light.refresh()
assert not light.dots
b.indicator=connection_indicator.ConnectionIndicator(b)
assert set(b.indicator.dots)==initial_panes
assert before==artist_state()
result={'passed':['local dot paint','click for details','layout events','remote status/stop/expiry',
                  'no duplicate overlays','Qt fixture resize/reparent',
                  'Qt fixture tab change/close','idempotent stop/late callback/recreate','unchanged artist scene']}
'''

if __name__ == '__main__':
    from houdini_session_tools.client import call_connection
    response = call_connection('local','execute_python',code=CHECK,
                               label='Check connection indicator', preserve_context=True)
    # The client raises bridge failures and returns the operation payload directly.
    print(response['result'])
