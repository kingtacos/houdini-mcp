"""Scoped native-package file deltas. No network, credentials or scene capture.

Unchanged files are reused from the pinned Git package on the Mac. Changed native
libraries travel intact, compressed and chunked; we never rebuild HDA metadata
from node snippets. Working hotl expansions are excluded.
"""
import base64
import copy
import json
import re
import shutil
import tempfile
import time
import uuid
import zlib
from pathlib import Path, PurePosixPath
from .assets import encoded, sha, validate_package

LIMIT = 64 * 1024 * 1024
PACKET_LIMIT = 96 * 1024 * 1024
CHUNK = 256 * 1024
REVIEW = {'source/definition_sections.json', 'source/instance_network.py'}


def package_files(directory, expected_sha256):
    folder, manifest = validate_package(directory, expected_sha256)
    manifest = copy.deepcopy(manifest)
    manifest['source_files'] = {name:digest for name,digest in manifest.get('source_files', {}).items()
                                if name in REVIEW}
    names = set(manifest['files']) | set(manifest['source_files'])
    payloads = {name:(folder / name).read_bytes() for name in names}
    payloads['asset.json'] = encoded(manifest)
    if sum(map(len, payloads.values())) > LIMIT:
        raise ValueError('Native asset transfer exceeds 64 MB; narrow the asset package')
    return manifest, payloads


def inventory(directory=None, expected_sha256=None):
    if directory is None:
        return {'version':None, 'files':{}}
    manifest, files = package_files(directory, expected_sha256)
    return {'version':manifest.get('published_version'),
            'files':{name:sha(data) for name,data in files.items()}}


def build_delta(directory, expected_sha256, baseline):
    manifest, files = package_files(directory, expected_sha256)
    if baseline.get('full'):
        # F72: a plain copy carries every file and needs no published baseline.
        baseline = {'version': manifest.get('base_version'), 'files': {}}
    if manifest.get('base_version') != baseline['version']:
        raise ValueError('Asset baseline is not latest published version; load/review latest first')
    known = set(baseline['files'].values())
    blobs = {sha(data):base64.b64encode(data).decode('ascii')
             for data in files.values() if sha(data) not in known}
    delta = {'schema':1, 'base':baseline, 'manifest_sha256':sha(files['asset.json']),
             'files':{name:sha(data) for name,data in files.items()}, 'blobs':blobs}
    raw = encoded(delta)
    if len(raw) > PACKET_LIMIT:
        raise ValueError('Asset delta exceeds transfer limit')
    compressed = zlib.compress(raw)
    return compressed, {'manifest_sha256':delta['manifest_sha256'],
        'changed_files':sum(digest not in known for digest in delta['files'].values()),
        'reused_files':sum(digest in known for digest in delta['files'].values()),
        'package_bytes':sum(map(len, files.values()))}


def transfer_file(ops, transfer):
    if not re.fullmatch(r'[0-9a-f]{32}', transfer):
        raise ValueError('Invalid asset transfer ID')
    return ops.root / '.runtime' / 'asset_transfers' / (transfer + '.bin')


def begin(ops, directory, expected_sha256, baseline):
    data, result = build_delta(directory, expected_sha256, baseline)
    folder = ops.root / '.runtime' / 'asset_transfers'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    for old in folder.glob('*.bin'):
        if time.time() - old.stat().st_mtime > 6 * 3600:
            old.unlink()
    transfer = uuid.uuid4().hex
    file = transfer_file(ops, transfer)
    with file.open('xb') as stream:
        stream.write(data)
    file.chmod(0o600)
    return dict(result, transfer=transfer, sha256=sha(data), bytes=len(data),
                chunks=(len(data) + CHUNK - 1) // CHUNK)


def read(ops, transfer, index):
    file = transfer_file(ops, transfer)
    if time.time() - file.stat().st_mtime > 6 * 3600:
        file.unlink()
        raise ValueError('Asset transfer expired; prepare again')
    if type(index) is not int or not 0 <= index < (file.stat().st_size + CHUNK - 1) // CHUNK:
        raise ValueError('Invalid asset transfer chunk')
    with file.open('rb') as stream:
        stream.seek(index * CHUNK)
        data = stream.read(CHUNK)
    return {'index':index, 'data':base64.b64encode(data).decode('ascii'), 'sha256':sha(data)}


def discard(ops, transfer):
    transfer_file(ops, transfer).unlink(missing_ok=True)
    return {'discarded':True}


def reconstruct(data, expected_sha256, baseline_directory, baseline_sha256, output_directory, full=False):
    if len(data) > PACKET_LIMIT or sha(data) != expected_sha256:
        raise ValueError('Asset transfer checksum/size mismatch')
    decoder = zlib.decompressobj()
    raw = decoder.decompress(data, PACKET_LIMIT + 1)
    if len(raw) > PACKET_LIMIT or not decoder.eof or decoder.unused_data:
        raise ValueError('Asset transfer is incomplete or exceeds limit')
    delta = json.loads(raw)
    if full:
        # A plain copy reuses nothing: every file must travel in the packet itself.
        if delta.get('schema') != 1 or delta['base'].get('files') != {} or baseline_directory is not None:
            raise ValueError('A full copy carries every file and has no baseline')
    elif delta.get('schema') != 1 or delta['base'] != inventory(baseline_directory, baseline_sha256):
        raise ValueError('Pinned asset baseline differs from transfer')
    reused = {}
    if baseline_directory is not None:
        _, base_files = package_files(baseline_directory, baseline_sha256)
        reused = {sha(content):content for content in base_files.values()}
    destination = Path(output_directory)
    if not destination.is_absolute() or destination.exists():
        raise ValueError('Reconstruct into a new absolute directory')
    if not 1 <= len(delta['files']) <= 20000 or len(delta['blobs']) > len(delta['files']):
        raise ValueError('Asset transfer exceeds file limits')
    if set(delta['blobs']) - set(delta['files'].values()):
        raise ValueError('Unexpected asset transfer blobs')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.asset-rebuild-', dir=str(destination.parent)) as temporary:
        folder = Path(temporary)
        total = 0
        for name, digest in delta['files'].items():
            path = PurePosixPath(name)
            if not path.parts or path.is_absolute() or any(p in ('.','..') for p in path.parts) or '\\' in name:
                raise ValueError('Invalid asset transfer path')
            if name != 'asset.json' and not (name.startswith('libraries/') or name == 'instance.json' or name in REVIEW):
                raise ValueError('Unexpected file outside native asset package')
            content = (base64.b64decode(delta['blobs'][digest], validate=True)
                       if digest in delta['blobs'] else reused.get(digest))
            if content is None or sha(content) != digest:
                raise ValueError('Missing or altered native asset file')
            total += len(content)
            if total > LIMIT:
                raise ValueError('Reconstructed package exceeds limit')
            file = folder / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(content)
        _, manifest = validate_package(str(folder), delta['manifest_sha256'])
        declared = set(manifest['files']) | set(manifest.get('source_files', {})) | {'asset.json'}
        if set(delta['files']) != declared or manifest.get('base_version') != delta['base']['version']:
            raise ValueError('Transferred manifest does not match reviewed file delta')
        if destination.exists():
            raise ValueError('Reconstruction output appeared during transfer')
        folder.rename(destination)
    return {'directory':str(destination), 'manifest_sha256':delta['manifest_sha256'],
            'revision':sha(encoded(manifest['root'])), 'published':False}


def verify_native(ops, directory, expected_sha256):
    if getattr(ops, 'is_studio', False):
        raise PermissionError('Publication reconstruction verification runs on the Mac only')
    from .assets import definition_state
    folder, manifest = validate_package(directory, expected_sha256)
    for record in manifest['libraries']:
        definitions = ops.hou.hda.definitionsInFile(str(folder / record['path']))
        if len(definitions) != 1 or definition_state(definitions[0]) != record['definition']:
            raise ValueError('Reconstructed library differs from its definition manifest')
    return {'valid':True, 'revision':sha(encoded(manifest['root'])),
            'libraries':len(manifest['libraries']), 'installed':False}
