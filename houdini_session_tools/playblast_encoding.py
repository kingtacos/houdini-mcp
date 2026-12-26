"""Shared local hffmpeg encoding, outside embedded Houdini Python."""
import subprocess
import time
from pathlib import Path


def encode_movie(ffmpeg, inputs, movie, count, retained, cancelled=None, timeout=120):
    """Encode a numbered pattern or concat manifest; keep images on every failure."""
    movie, retained = Path(movie), Path(retained)
    command = [str(ffmpeg), '-hide_banner', '-y', *inputs, '-frames:v', str(count),
               '-c:v', 'libopenh264', '-b:v', '6000k', '-pix_fmt', 'yuv420p',
               '-movflags', '+faststart', str(movie)]
    process = None
    started = time.monotonic()
    try:
        if cancelled and cancelled():
            raise InterruptedError('Playblast cancelled; image sequences retained at ' + str(retained))
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        while True:
            if cancelled and cancelled():
                raise InterruptedError('Playblast cancelled; image sequences retained at ' + str(retained))
            if time.monotonic() - started >= timeout:
                raise TimeoutError('Encoding deadline exceeded')
            try:
                _, stderr = process.communicate(timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                continue
        if process.returncode or not movie.exists() or not movie.stat().st_size:
            raise RuntimeError('Video encoding failed; sequences retained at ' + str(retained) + ': ' + stderr[-2000:])
    except (OSError, TimeoutError) as error:
        if isinstance(error, InterruptedError):
            raise
        raise RuntimeError('Video encoding failed; image sequences retained at ' + str(retained)) from error
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
    return str(movie)
