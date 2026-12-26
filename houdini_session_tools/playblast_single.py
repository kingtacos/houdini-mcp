"""Bounded single-output local playblast using existing native capture chunks."""
import asyncio
import math
import os
from pathlib import Path
import shutil
import threading
import time
import uuid

from .playblast_encoding import encode_movie

MAX_FRAMES = 1200


def capture_single(call, sop, camera, first, last, increment=1, width=960, height=540,
                   viewer=None, cancelled=None):
    if os.environ.get('HOUDINI_CONNECTION', 'local') != 'local':
        raise PermissionError('Studio screenshots and clips are prohibited')
    if any(not isinstance(value, int) or isinstance(value, bool)
           for value in (first, last, increment, width, height)):
        raise ValueError('Frames, increment and resolution must be integers')
    if not 0 <= first <= last <= 1000000 or increment < 1:
        raise ValueError('Use a nonnegative frame range and positive increment')
    frames = range(first, last + 1, increment)
    if len(frames) > MAX_FRAMES:
        raise ValueError('Capture at most 1200 frames; increase increment or shorten the range')
    if not 320 <= width <= 1920 or not 180 <= height <= 1080 or width % 2 or height % 2:
        raise ValueError('Use even dimensions: width 320–1920, height 180–1080')
    if any(not isinstance(path, str) or not path.startswith('/') or path == '/'
           for path in (sop, camera)):
        raise ValueError('Supply explicit absolute SOP and Camera OBJ paths')
    context = call('get_context')
    if context['connection'] != 'local':
        raise PermissionError('Studio screenshots and clips are prohibited')
    capture_id = uuid.uuid4().hex
    folder = None
    started = time.monotonic()
    capture_seconds = 0
    scene_fps = None

    def check_cancelled():
        if cancelled and cancelled():
            location = '; image sequences retained at ' + str(folder) if folder else ''
            raise InterruptedError('Playblast cancelled' + location)

    try:
        for offset in range(0, len(frames), 8):
            check_cancelled()
            chunk = frames[offset:offset + 8]
            # The same SOP as its peer changes no unrelated branch visibility.
            # Existing native capture restores frame/camera/selection/flags each chunk.
            metadata = call('capture_playblast_chunk', comparison=capture_id, side='left',
                            sop_path=sop, peer_path=sop, camera_path=camera,
                            first=chunk[0], last=chunk[-1], increment=increment,
                            width=width, height=height, viewer=viewer)
            folder = Path(metadata['folder'])
            capture_seconds += metadata['capture_seconds']
            fps = metadata['fps']
            if not isinstance(fps, (int, float)) or not math.isfinite(fps) or fps <= 0:
                raise RuntimeError('Capture returned an invalid scene frame rate')
            if scene_fps is not None and fps != scene_fps:
                raise RuntimeError('Scene frame rate changed during playblast')
            scene_fps = fps
        check_cancelled()
        for frame in frames:
            path = folder / ('frame.%04d.jpg' % frame)
            if not path.is_file() or not path.stat().st_size:
                raise RuntimeError('Capture produced an incomplete image sequence')
        still = folder.parent / 'playblast_still.jpg'
        shutil.copyfile(folder / ('frame.%04d.jpg' % frames[len(frames) // 2]), still)
        manifest = folder.parent / 'playblast_frames.txt'
        # Concat avoids copying/reindexing images when increment is greater than one.
        manifest.write_text(''.join("file '" + str(folder / ('frame.%04d.jpg' % frame)).replace("'", "'\\''")
                                    + "'\n" for frame in frames), encoding='utf-8')
        playback_fps = scene_fps / increment
        movie = folder.parent / 'playblast.mp4'
        encode_movie(metadata['ffmpeg'], ['-r', str(playback_fps), '-f', 'concat', '-safe', '0',
                                          '-i', str(manifest)], movie, len(frames),
                     folder.parent, cancelled=cancelled, timeout=300)
        check_cancelled()
        return {'capture': capture_id, 'video': str(movie), 'still': str(still),
                'sequence': str(folder), 'manifest': str(manifest),
                'frame_range': [first, last], 'increment': increment, 'frame_count': len(frames),
                'fps': playback_fps, 'scene_fps': scene_fps, 'resolution': [width, height],
                'sop': sop, 'camera': camera, 'viewer': metadata['viewer'],
                'capture_seconds': round(capture_seconds, 3),
                'seconds': round(time.monotonic() - started, 3), 'connection': 'local'}
    except InterruptedError:
        raise
    except Exception as error:
        if folder is None:
            # Native capture errors include their partial-file location when applicable.
            raise
        raise RuntimeError('Playblast failed; image sequences retained at ' + str(folder.parent)
                           + ': ' + str(error)) from error


async def capture_single_async(call, *args, **kwargs):
    """MCP cancellation stops after the current restored native chunk or encoder poll."""
    stop = threading.Event()
    worker = asyncio.create_task(asyncio.to_thread(capture_single, call, *args,
                                                  cancelled=stop.is_set, **kwargs))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        stop.set()
        # Drain exceptions after cancellation; the worker keeps its restoration finally.
        def completed(task):
            if not task.cancelled():
                task.exception()
        worker.add_done_callback(completed)
        raise
