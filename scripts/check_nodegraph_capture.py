"""Focused capture scheduling checks; --live uses a real local MCP and UI state."""
import argparse
import asyncio
import base64
import json
from pathlib import Path
import queue
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def fixtures():
    from houdini_session_tools.bridge import Bridge, Job
    from houdini_session_tools.client import call_connection
    from houdini_session_tools.nodegraph_capture import capture_steps
    from houdini_session_tools.operations import Operations
    ops = Operations(None, ROOT)
    ops.is_studio = True
    for action in (lambda: next(capture_steps(ops)),
                   lambda: ops.dispatch('capture_nodegraph', {}),
                   lambda: call_connection('studio', 'capture_nodegraph')):
        try:
            action()
        except PermissionError:
            pass
        else:
            raise AssertionError('Studio capture must fail before HOM or transport')

    # Scheduling must keep later jobs out of the temporary view. Cancellation
    # closes the generator, which runs its view-restoration finally block.
    bridge = Bridge.__new__(Bridge)
    bridge.operations = SimpleNamespace(is_studio=False)
    bridge.jobs = queue.Queue()
    bridge.processing = False
    bridge.deferred_capture = bridge.deferred_save = None
    restored = []

    def steps(*args, **kwargs):
        try:
            yield
            return {'path': 'fixture.png'}
        finally:
            restored.append(True)

    capture = Job({'method': 'capture_nodegraph'})
    later = Job({'method': 'get_context'})
    bridge.jobs.put(capture)
    bridge.jobs.put(later)
    with patch('houdini_session_tools.nodegraph_capture.capture_steps', steps):
        bridge.process_jobs()
    assert bridge.jobs.qsize() == 1 and not capture.done.is_set()
    bridge.processing = True
    bridge.process_jobs()
    assert not capture.done.is_set() and bridge.jobs.qsize() == 1
    bridge.processing = False
    job, iterator, started = bridge.deferred_capture
    bridge.deferred_capture = (job, iterator, started - 1)
    bridge.process_jobs()
    assert capture.response['ok'] and restored == [True]
    assert bridge.jobs.qsize() == 1
    cancelled = Job({'method': 'capture_nodegraph'})
    iterator = steps()
    next(iterator)
    cancelled.cancelled = True
    bridge.deferred_capture = (cancelled, iterator, time.monotonic() - 1)
    bridge.process_jobs()
    assert cancelled.done.is_set() and not cancelled.response['ok']
    assert restored == [True, True] and bridge.jobs.qsize() == 1
    print('PASS: studio guards, queued-job barrier, reentrancy, cancellation cleanup')


SNAPSHOT = '''
panes=[]
for p in hou.ui.paneTabs():
    if p.type()==hou.paneTabType.NetworkEditor:
        b=p.visibleBounds()
        panes.append([p.name(),p.pwd().path(),list(b.min()),list(b.max()),
                      p.pane().isMaximized(),p.getPref('showparmdialog'),p.getPref('showparmdialogmax')])
views=[]
for p in hou.ui.paneTabs():
    if p.type()==hou.paneTabType.SceneViewer:
        v=p.curViewport()
        views.append([p.name(),p.pwd().path(),v.camera().path() if v.camera() else None,
                      v.isCameraLockedToView(),list(v.viewTransform().asTuple())])
flags=[]
for n in hou.node('/obj').allSubChildren():
    if hasattr(n,'isDisplayFlagSet'):
        flags.append([n.path(),n.isDisplayFlagSet(),
                      n.isRenderFlagSet() if hasattr(n,'isRenderFlagSet') else None])
result={'frame':hou.frame(),'mode':str(hou.updateModeSetting()),
        'selection':[n.path() for n in hou.selectedNodes()],
        'unsaved':hou.hipFile.hasUnsavedChanges(),'undo':list(hou.undos.undoLabels()),
        'panes':panes,'views':views,'flags':flags}
'''


async def live(path, output):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from houdini_session_tools.client import call_connection

    def python(code, read_only=True):
        return call_connection('local', 'execute_python', code=code, read_only=read_only)['result']['result']

    python('from houdini_session_tools import nodegraph_capture\nimport importlib\nimportlib.reload(nodegraph_capture)\nresult=True', False)
    before = python(SNAPSHOT)
    parameters = StdioServerParameters(command=sys.executable,
                                      args=[str(ROOT / 'scripts/run_server.py')])
    async with stdio_client(parameters) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            tools = {item.name: item for item in (await session.list_tools()).tools}
            assert 'capture_nodegraph' in tools
            response = await session.call_tool('capture_nodegraph', {'path': path})
            assert not response.isError, response
            metadata = json.loads(next(item.text for item in response.content if item.type == 'text'))
            picture = next(item for item in response.content if item.type == 'image')
            assert metadata['network'] == path and 0 < metadata['width'] <= 2400
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(base64.b64decode(picture.data))
            assert output.stat().st_size > 10000
            assert python(SNAPSHOT) == before, 'Capture changed artist state'
            invalid = await session.call_tool('capture_nodegraph', {'path': '/not_a_network'})
            assert invalid.isError and python(SNAPSHOT) == before

    # Preparation yields to Houdini's event loop: artist edits must retain undo.
    yielded = python("from houdini_session_tools import nodegraph_capture\n"
                     "import importlib\nimportlib.reload(nodegraph_capture)\n"
                     "from houdini_session_tools.operations import Operations\n"
                     "from pathlib import Path\n"
                     f"steps=nodegraph_capture.capture_steps(Operations(hou,Path({str(ROOT)!r})),path={path!r})\n"
                     "try:\n    next(steps)\n    result=hou.undos.areEnabled()\n"
                     "finally:\n    steps.close()", False)
    assert yielded is True, 'Undo disabled across the repaint yield'
    # execute_python adds its own undo label; closing the generator preserves UI state.
    after_yield = python(SNAPSHOT)
    assert {k:v for k,v in after_yield.items() if k!='undo'} == {k:v for k,v in before.items() if k!='undo'}

    # One controlled native-backend failure checks the actual finally path.
    setup = '''
from houdini_session_tools import nodegraph_capture
nodegraph_capture._saved_capture_backend=nodegraph_capture.capture_window
def _capture_test_failure(*args,**kwargs):
    raise RuntimeError('Deliberate capture test failure')
nodegraph_capture.capture_window=_capture_test_failure
result=True
'''
    python(setup, False)
    failure_before = python(SNAPSHOT)
    try:
        try:
            call_connection('local', 'capture_nodegraph', path=path)
        except RuntimeError as error:
            assert 'Deliberate capture test failure' in str(error), error
        else:
            raise AssertionError('Injected failure did not run')
        assert python(SNAPSHOT) == failure_before, 'Failure changed artist state'
    finally:
        python('from houdini_session_tools import nodegraph_capture\n'
               'nodegraph_capture.capture_window=nodegraph_capture._saved_capture_backend\n'
               'del nodegraph_capture._saved_capture_backend\nresult=True', False)

    studio = StdioServerParameters(command=sys.executable,
                                  args=[str(ROOT / 'scripts/run_server.py'), '--studio'])
    async with stdio_client(studio) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            assert 'capture_nodegraph' not in {item.name for item in (await session.list_tools()).tools}
    print('PASS: real MCP image, invalid path, success/failure artist restoration, studio catalog')
    print('Screenshot:', output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--live', metavar='NETWORK')
    parser.add_argument('--output', type=Path, default=ROOT / '.runtime/nodegraph-check.png')
    args = parser.parse_args()
    fixtures()
    if args.live:
        asyncio.run(live(args.live, args.output))
