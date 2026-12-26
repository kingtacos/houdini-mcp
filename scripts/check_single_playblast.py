"""Focused single-output capture fixtures; --live performs a short local MCP capture."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from houdini_session_tools.playblast_single import capture_single, capture_single_async
from houdini_session_tools.playblast_encoding import encode_movie


def fixtures():
    calls = []
    def forbidden(*args, **kwargs):
        raise AssertionError('Invalid capture dispatched')
    with patch.dict(os.environ, {'HOUDINI_CONNECTION': 'studio'}):
        try:
            capture_single(forbidden, '/sop', '/cam', 1, 2)
        except PermissionError:
            pass
        else:
            raise AssertionError('Host studio guard failed')
    with patch.dict(os.environ, {'HOUDINI_CONNECTION': 'local'}):
        for options in ({'first': -1}, {'last': 1201}, {'first': True}, {'width': 321},
                        {'increment': 0}, {'sop': 'relative'}, {'height': 1082}):
            arguments = dict(sop='/sop', camera='/cam', first=1, last=2)
            arguments.update(options)
            try:
                capture_single(forbidden, **arguments)
            except ValueError:
                pass
            else:
                raise AssertionError('Invalid input accepted: ' + str(options))
        try:
            capture_single(lambda *a, **k: {'connection': 'studio'}, '/sop', '/cam', 1, 2)
        except PermissionError:
            pass
        else:
            raise AssertionError('Connected scene studio guard failed')
        with tempfile.TemporaryDirectory() as scratch:
            folder = Path(scratch) / "test ' quoted" / 'left'
            folder.mkdir(parents=True)
            def call(method, **arguments):
                if method == 'get_context':
                    return {'connection': 'local'}
                assert method == 'capture_playblast_chunk'
                assert arguments['sop_path'] == arguments['peer_path'] == '/sop'
                frames = list(range(arguments['first'], arguments['last'] + 1, arguments['increment']))
                assert len(frames) <= 8
                calls.append(frames)
                for frame in frames:
                    (folder / ('frame.%04d.jpg' % frame)).write_bytes(b'image fixture')
                return {'folder': str(folder), 'capture_seconds': .1, 'fps': 24,
                        'viewer': 'viewer1', 'ffmpeg': 'hffmpeg'}
            def encode(ffmpeg, inputs, movie, count, retained, **kwargs):
                assert count == 280
                assert inputs[:6] == ['-r', '12.0', '-f', 'concat', '-safe', '0']
                manifest = Path(inputs[-1]).read_text()
                assert "'\\''" in manifest and len(manifest.splitlines()) == 280
                Path(movie).write_bytes(b'movie fixture')
            with patch('houdini_session_tools.playblast_single.encode_movie', encode):
                result = capture_single(call, '/sop', '/cam', 1, 559, increment=2)
            assert len(calls) == 35 and [frame for chunk in calls for frame in chunk] == list(range(1, 560, 2))
            assert result['frame_count'] == 280 and result['frame_range'] == [1, 559]
            assert Path(result['still']).read_bytes() == b'image fixture'
            calls.clear()
            def stop_after_chunk():
                return bool(calls)
            try:
                capture_single(call, '/sop', '/cam', 1, 20, cancelled=stop_after_chunk)
            except InterruptedError as error:
                assert str(folder) in str(error)
            else:
                raise AssertionError('Cancellation ignored')
            assert len(calls) == 1
            with patch('houdini_session_tools.playblast_single.encode_movie', side_effect=RuntimeError('encoder fixture failure')):
                try:
                    capture_single(call, '/sop', '/cam', 1, 2)
                except RuntimeError as error:
                    assert 'encoder fixture failure' in str(error) and str(folder.parent) in str(error)
                else:
                    raise AssertionError('Encoding failure hidden')
            assert (folder / 'frame.0001.jpg').exists()
            # The extracted helper is also used by comparisons. Preserve encoder flags
            # and terminate a running encoder after cancellation without deleting frames.
            class Encoder:
                returncode = None
                def __init__(self, command, **kwargs):
                    assert '-c:v' in command and 'libopenh264' in command
                    self.terminated = False
                def communicate(self, timeout=None):
                    if not self.terminated:
                        raise subprocess.TimeoutExpired('hffmpeg', timeout)
                    self.returncode = -15
                    return '', ''
                def poll(self):
                    return self.returncode
                def terminate(self):
                    self.terminated = True
            encoder = None
            def create(*args, **kwargs):
                nonlocal encoder
                encoder = Encoder(*args, **kwargs)
                return encoder
            checks = 0
            def cancellation():
                nonlocal checks
                checks += 1
                return checks > 2
            with patch('houdini_session_tools.playblast_encoding.subprocess.Popen', create):
                try:
                    encode_movie('hffmpeg', [], folder.parent/'cancelled.mp4', 2, folder,
                                 cancelled=cancellation)
                except InterruptedError:
                    pass
                else:
                    raise AssertionError('Encoder cancellation ignored')
            assert encoder.terminated and (folder / 'frame.0001.jpg').exists()
    print('PASS: guards, 280-frame increment/chunking, retained images, encoder cancellation')


async def cancellation_fixture():
    entered, finished = threading.Event(), threading.Event()
    def blocked(call, *args, cancelled=None, **kwargs):
        entered.set()
        while not cancelled():
            finished.wait(.01)
        finished.set()
        raise InterruptedError('fixture cancelled')
    with patch('houdini_session_tools.playblast_single.capture_single', blocked):
        task = asyncio.create_task(capture_single_async(None))
        await asyncio.to_thread(entered.wait, 2)
        assert entered.is_set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert await asyncio.to_thread(finished.wait, 2)
    print('PASS: async cancellation reaches capture worker')


def comparison_fixture():
    """The shared encoder extraction preserves the existing two-output workflow."""
    from PIL import Image
    from houdini_session_tools.playblast_comparison import capture_comparison
    with tempfile.TemporaryDirectory() as scratch, patch.dict(os.environ, {'HOUDINI_CONNECTION': 'local'}):
        def call(method, **arguments):
            if method == 'get_context':
                return {'connection': 'local'}
            folder = Path(scratch) / arguments['side']
            folder.mkdir(exist_ok=True)
            for frame in range(arguments['first'], arguments['last'] + 1):
                Image.new('RGB', (320, 180), (30, 60, 90)).save(folder/('frame.%04d.jpg' % frame))
            return {'folder': str(folder), 'fps': 24, 'ffmpeg': 'hffmpeg', 'capture_seconds': .1}
        def encode(ffmpeg, inputs, movie, count, retained, **kwargs):
            assert ffmpeg == 'hffmpeg' and count == 3
            assert inputs[:4] == ['-framerate', '24.0', '-start_number', '1']
            Path(movie).write_bytes(b'comparison video fixture')
        with patch('houdini_session_tools.playblast_comparison.encode_movie', encode):
            result = capture_comparison(call, '/left', '/right', '/cam', 1, 3, width=320, height=180)
        assert result['frames'] == [1, 2, 3] and result['resolution'] == [640, 236]
        assert Path(result['still']).stat().st_size and Path(result['video']).stat().st_size
    print('PASS: existing labeled comparison workflow with shared encoder')


SNAPSHOT = '''
view=next(p for p in hou.ui.paneTabs() if p.type()==hou.paneTabType.SceneViewer and p.isCurrentTab())
v=view.curViewport()
result={'frame':hou.frame(),'selected':[n.path() for n in hou.selectedNodes()],
        'viewer':view.pwd().path(),'camera':v.camera().path() if v.camera() else None,
        'lock':v.isCameraLockedToView(),'mode':str(hou.updateModeSetting()),
        'view_transform':list(v.viewTransform().asTuple()),
        'camera_transform':list(hou.node(CAMERA).worldTransform().asTuple()),
        'flags':{n.path():[n.isDisplayFlagSet(),n.isRenderFlagSet() if hasattr(n,'isRenderFlagSet') else None]
                 for n in hou.node('/obj').allSubChildren() if hasattr(n,'isDisplayFlagSet')},
        'flipbook':view.flipbookSettings().output()}
'''


async def live(sop, camera, output):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from houdini_session_tools.client import call_connection
    def python(code, read_only=True):
        return call_connection('local', 'execute_python', code=code, read_only=read_only)['result']['result']
    snapshot = SNAPSHOT.replace('CAMERA', repr(camera))
    before = python(snapshot)
    parameters = StdioServerParameters(command=sys.executable, args=[str(ROOT / 'scripts/run_server.py')])
    async with stdio_client(parameters) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            assert 'capture_playblast' in {tool.name for tool in (await session.list_tools()).tools}
            response = await session.call_tool('capture_playblast', {'sop': sop, 'camera': camera,
                                               'first': 24, 'last': 28, 'increment': 2,
                                               'width': 640, 'height': 360})
            assert not response.isError, response
            metadata = response.structuredContent or json.loads(next(item.text for item in response.content if item.type == 'text'))
            after = python(snapshot)
            differences = {key: [before[key], after[key]] for key in before if before[key] != after[key]}
            assert not differences, differences
            assert metadata['frame_count'] == 3 and metadata['increment'] == 2
            assert metadata['resolution'] == [640, 360]
            for key in ('video', 'still'):
                assert Path(metadata[key]).stat().st_size > 0
            invalid = await session.call_tool('capture_playblast', {'sop': '/missing', 'camera': camera,
                                              'first': 24, 'last': 24})
            assert invalid.isError and python(snapshot) == before
    # Inject a native flipbook failure and verify the actual existing restoration path.
    failure = '''
from unittest.mock import patch
from houdini_session_tools import playblast,bridge
pane=next(p for p in hou.ui.paneTabs() if p.type()==hou.paneTabType.SceneViewer and p.isCurrentTab())
class FailingViewer:
    def __getattr__(self,name):return getattr(pane,name)
    def flipbook(self,*args,**kwargs):raise RuntimeError('Intentional single flipbook failure')
with patch.object(playblast,'scene_viewers',return_value=[FailingViewer()]):
    try:
        playblast.capture_chunk(bridge._bridge.operations,'e'*32,'left',SOP,SOP,CAMERA,24,24)
    except RuntimeError as error:
        assert str(error)=='Intentional single flipbook failure'
    else:raise AssertionError('Forced failure did not occur')
result=True
'''.replace('SOP', repr(sop)).replace('CAMERA', repr(camera))
    python(failure, False)
    assert python(snapshot) == before, 'Failure changed artist state'
    studio = StdioServerParameters(command=sys.executable, args=[str(ROOT / 'scripts/run_server.py'), '--studio'])
    async with stdio_client(studio) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            assert 'capture_playblast' not in {tool.name for tool in (await session.list_tools()).tools}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(metadata, indent=2) + '\n')
    print('PASS: real local MCP capture/video/still, success/failure restoration, studio catalog')
    print(json.dumps(metadata))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--sop', help='SOP to capture (required with --live)')
    parser.add_argument('--camera', help='camera object (required with --live)')
    parser.add_argument('--output', type=Path, default=ROOT/'.runtime/single-playblast-check.json')
    arguments = parser.parse_args()
    if arguments.live and not (arguments.sop and arguments.camera):
        parser.error('--live needs --sop and --camera from the open local scene')
    fixtures()
    comparison_fixture()
    asyncio.run(cancellation_fixture())
    if arguments.live:
        asyncio.run(live(arguments.sop, arguments.camera, arguments.output))
