"""Bounded file-delta checks without Houdini, network or studio connections."""
import base64
import json
import random
import sys
import tempfile
import zlib
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools import assets, asset_transfer as transfer


def package(folder, version, data, dependency):
    (folder / 'libraries').mkdir(parents=True)
    (folder / 'source').mkdir()
    files = {'libraries/asset.hda':data, 'libraries/dependency-0.hda':dependency,
             'instance.json':b'{"radius":2}'}
    for name, content in files.items():
        (folder / name).write_bytes(content)
    # Fake bytes test the transport only; native definition checks run in check_assets.
    definition = {'category':'Object', 'type_name':'test::asset::1.0'}
    manifest = {'schema':1,'kind':'houdini-asset-package','root':definition,
        'libraries':[{'path':'libraries/dependency-0.hda','definition':{'type_name':'dep'}},
                     {'path':'libraries/asset.hda','definition':definition}],
        'base_version':version, 'published_version':version, 'instance':'instance.json',
        'files':{name:assets.sha(content) for name,content in files.items()}, 'source_files':{}}
    (folder / 'asset.json').write_bytes(assets.encoded(manifest))
    return assets.sha((folder / 'asset.json').read_bytes())


def run():
    report = {}
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary); ops = SimpleNamespace(root=root, is_studio=True)
        base = root / 'base'; changed = root / 'changed'
        base_sha = package(base, 'published', b'original', b'same-dependency')
        data = random.Random(1).randbytes(900000)
        changed_sha = package(changed, 'published', data, b'same-dependency')
        inventory = transfer.inventory(str(base), base_sha)
        started = transfer.begin(ops, str(changed), changed_sha, inventory)
        parts = [transfer.read(ops, started['transfer'], index) for index in range(started['chunks'])]
        blob = b''.join(base64.b64decode(part['data']) for part in parts)
        output = root / 'rebuilt'
        rebuilt = transfer.reconstruct(blob, started['sha256'], str(base), base_sha, str(output))
        assert (output / 'libraries/asset.hda').read_bytes() == data
        assert started['chunks'] > 1 and started['reused_files'] == 2
        assert all(len(part['data']) < 700000 for part in parts)
        report['chunked_exact_reconstruction'] = True
        def rejects(function):
            try:
                function()
            except (ValueError, KeyError):
                return True
            raise AssertionError('Guard failed')
        report['tamper_guard'] = rejects(lambda:transfer.reconstruct(blob + b'x', started['sha256'], str(base), base_sha, str(root / 'bad')))
        report['stale_base_guard'] = rejects(lambda:transfer.reconstruct(blob, started['sha256'], None, None, str(root / 'bad')))
        report['chunk_index_guard'] = rejects(lambda:transfer.read(ops, started['transfer'], started['chunks']))
        delta = json.loads(zlib.decompress(blob)); delta['files']['../escape'] = assets.sha(data)
        malformed = zlib.compress(assets.encoded(delta))
        report['path_guard'] = rejects(lambda:transfer.reconstruct(malformed, assets.sha(malformed), str(base), base_sha, str(root / 'bad')))
        report['no_partial_output'] = not (root / 'bad').exists()
        transfer.discard(ops, started['transfer'])
        report['packet_cleanup'] = not transfer.transfer_file(ops, started['transfer']).exists()
        first_sha = package(root / 'first', None, b'new-asset', b'dependency')
        first_blob, counts = transfer.build_delta(str(root / 'first'), first_sha, transfer.inventory())
        first = transfer.reconstruct(first_blob, assets.sha(first_blob), None, None, str(root / 'first-rebuilt'))
        report['first_publication_no_baseline'] = counts['reused_files'] == 0 and first['published'] is False
        print(json.dumps(report, indent=2))


if __name__ == '__main__':
    run()
