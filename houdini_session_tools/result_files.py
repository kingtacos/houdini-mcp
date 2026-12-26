"""execute_python results on the Mac (T51): small ones inline, large ones or arrays as files.

Over PCoIP replies arrive whole, with numeric arrays as Packed blocks (packed.py). A tool
result must be JSON and should stay small, so a result with arrays or more than
INLINE_CHARACTERS of JSON goes to .runtime/results/<connection>/<time>-<id>/:
result.json (each array replaced by {"npy": file, "dtype", "shape"}), one .npy per array
and output.txt when the printed output is long. The reply names the folder and files.
"""
import json
import time
import uuid
from pathlib import Path

from .packed import Packed, contains_packed, to_plain

INLINE_CHARACTERS = 40000
INLINE_OUTPUT = 12000
RESULTS = Path(__file__).resolve().parents[1] / '.runtime' / 'results'


def deliver(value, result_file=None, connection='studio', root=None):
    """value: execute_python's tool result ({'result': {'output', 'result'}, 'target', 'timings'})."""
    payload = value.get('result') if isinstance(value, dict) else None
    if not isinstance(payload, dict) or 'result' not in payload:
        return to_plain(value) if contains_packed(value) else value
    if result_file is False:
        return to_plain(value)
    arrays = contains_packed(payload['result'])
    text = json.dumps(to_plain(payload['result']), default=str)
    output = payload.get('output') or ''
    if not (result_file or arrays or len(text) > INLINE_CHARACTERS or len(output) > INLINE_OUTPUT):
        return value
    folder = Path(root or RESULTS) / connection / ('%s-%s' % (time.strftime('%Y%m%d-%H%M%S'), uuid.uuid4().hex[:6]))
    folder.mkdir(parents=True, exist_ok=True)
    files = []

    def strip(item, depth=0):
        if isinstance(item, Packed):
            name = 'array_%d.npy' % len(files)
            item.save_npy(folder / name)
            files.append(dict(item.summary(), npy=str(folder / name)))
            return {'npy': name, 'dtype': item.dtype, 'shape': list(item.shape)}
        if depth > 64:
            return item
        if isinstance(item, dict):
            return {k: strip(v, depth + 1) for k, v in item.items()}
        if isinstance(item, (list, tuple)):
            return [strip(v, depth + 1) for v in item]
        return item

    body = json.dumps(strip(payload['result']), default=str, indent=1)
    (folder / 'result.json').write_text(body)
    delivered = {'result_file': str(folder / 'result.json'), 'result_characters': len(body), 'arrays': files,
                 'result_preview': body[:1500]}
    if len(output) > INLINE_OUTPUT:
        (folder / 'output.txt').write_text(output)
        delivered['output'] = output[:INLINE_OUTPUT]
        delivered['output_file'] = str(folder / 'output.txt')
        delivered['output_characters'] = len(output)
    else:
        delivered['output'] = output
    out = {key: item for key, item in value.items() if key != 'result'}
    out['result'] = delivered
    return out


def selftest():
    import array, tempfile
    points = array.array('f', range(12))
    value = {'result': {'output': 'x' * 20000, 'result': {'pts': Packed(points.tobytes(), '<f4', (6, 2)), 'n': 6}},
             'timings': {'roundtrip_seconds': 1.0}}
    with tempfile.TemporaryDirectory() as root:
        out = deliver(value, root=root)
        got = out['result']
        saved = json.loads(Path(got['result_file']).read_text())
        assert saved == {'pts': {'npy': 'array_0.npy', 'dtype': '<f4', 'shape': [6, 2]}, 'n': 6}, saved
        assert Path(got['arrays'][0]['npy']).stat().st_size == 128 + 48
        assert len(got['output']) == INLINE_OUTPUT and Path(got['output_file']).read_text() == 'x' * 20000
        assert out['timings'] == {'roundtrip_seconds': 1.0}
        small = {'result': {'output': '', 'result': [1, 2, 3]}}
        assert deliver(small, root=root) is small
        assert deliver(value, result_file=False, root=root)['result']['result']['pts'][5] == [10.0, 11.0]
    print('ok')


if __name__ == '__main__':
    selftest()
