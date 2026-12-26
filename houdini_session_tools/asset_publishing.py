"""Stage native asset packages for the GitHub publisher.

Uploads run on the Mac host. Preparation can receive a scoped connection delta
and verify its reconstructed native libraries through local Houdini.
Native libraries, instance settings, and two readable review files are published;
thousands of hotl-expanded working files stay local.
"""
import base64
import json
import re
import uuid
import tempfile
from pathlib import Path
from .assets import encoded, sha, validate_package


def download(tool_id, output_directory, repository, branch='main', github=None, target=None):
    """Fetch a pinned Git version onto this host. Never use the relay."""
    from urllib.parse import quote
    from .publishing import GitHub
    github = github or GitHub(repository)
    target = target or github.target(branch)
    entry = next((item for item in target['manifest']['tools'] if item['id'] == tool_id), None)
    if not entry or entry.get('kind') != 'hda':
        raise ValueError('No native HDA package published under this tool ID')
    destination = Path(output_directory)
    if not destination.is_absolute() or destination.exists():
        raise ValueError('Download into a new absolute directory')
    destination.parent.mkdir(parents=True, exist_ok=True)
    prefix = entry['path'].removesuffix('asset.json')
    if not prefix.startswith('assets/') or not prefix.endswith('/') or '..' in prefix.split('/'):
        raise ValueError('Invalid asset package root')
    with tempfile.TemporaryDirectory(prefix='.asset-download-', dir=str(destination.parent)) as temporary:
        folder = Path(temporary)
        for record in entry['files']:
            path = record['path']
            relative = path.removeprefix(prefix)
            if not path.startswith(prefix) or relative.startswith('/') or '..' in relative.split('/') or '\\' in relative:
                raise ValueError('Invalid asset download path')
            item = github.request('/contents/' + quote(path, safe='/') + '?ref=' + target['head'])
            if item.get('encoding') != 'base64':
                item = github.request('/git/blobs/' + item['sha'])
            data = base64.b64decode(item['content'])
            if sha(data) != record['sha256']:
                raise ValueError('Downloaded asset checksum mismatch')
            file = folder / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
        validate_package(str(folder), entry['sha256'])
        if destination.exists():
            raise ValueError('Download output appeared during transfer')
        folder.rename(destination)
    return {'directory':str(destination), 'manifest_sha256':entry['sha256'],
            'version':entry['version'], 'commit':target['head'], 'installed':False}


def prepare(directory, expected_sha256, repository, branch, tool_id, label, description,
            target=None, root=None):
    from .publishing import GitHub
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', tool_id):
        raise ValueError('Invalid tool ID')
    folder, manifest = validate_package(directory, expected_sha256)
    target = target or GitHub(repository).target(branch)
    if target['repository'] != repository or target['branch'] != branch:
        raise ValueError('Publication target mismatch')
    previous = next((item for item in target['manifest']['tools'] if item['id'] == tool_id), None)
    if previous and previous.get('kind') != 'hda':
        raise ValueError('Use a new tool ID instead of replacing a Python rig entry')
    if previous and manifest.get('base_version') != previous['version']:
        raise ValueError('Asset did not start from latest published version; load/review latest main first')
    review_paths = {'source/instance_network.py', 'source/definition_sections.json'}
    manifest['source_files'] = {name:digest for name,digest in manifest.get('source_files', {}).items()
                                if name in review_paths}
    version = sha(encoded({'root':manifest['root'], 'files':manifest['files'],
                           'source_files':manifest['source_files']}))[:12]
    prefix = 'assets/' + tool_id + '-' + version + '/'
    manifest.update(published_version=version, tool_id=tool_id)
    payloads = {prefix + name:(folder / name).read_bytes()
                for name in (set(manifest['files']) | set(manifest['source_files']))}
    manifest_bytes = encoded(manifest)
    payloads[prefix + 'asset.json'] = manifest_bytes
    entry = {'id':tool_id, 'kind':'hda', 'label':label, 'description':description,
             'version':version, 'path':prefix + 'asset.json', 'sha256':sha(manifest_bytes),
             'minimum_houdini_major':21, 'type_name':manifest['root']['type_name'],
             'definition_revision':sha(encoded(manifest['root'])),
             'files':[{'path':name, 'sha256':sha(data)} for name,data in sorted(payloads.items())]}
    library_manifest = dict(target['manifest'])
    library_manifest['tools'] = [item for item in library_manifest['tools'] if item['id'] != tool_id] + [entry]
    payloads['manifest.json'] = encoded(library_manifest)
    package = {'schema':1, 'target':target, 'entry':entry,
               'files':{name:base64.b64encode(data).decode('ascii') for name,data in payloads.items()}}
    runtime = Path(root or Path(__file__).resolve().parents[1]) / '.runtime' / 'asset_publications'
    runtime.mkdir(parents=True, exist_ok=True)
    artifact = uuid.uuid4().hex
    data = encoded(package)
    (runtime / (artifact + '.json')).write_bytes(data)
    return {'publisher':'Mac', 'artifact':artifact, 'sha256':sha(data), 'version':version, 'expected_head':target['head'],
            'files':len(payloads), 'bytes':len(data), 'published':False}


def publish(artifact, expected_sha256, message, root=None, github=None):
    from .publishing import GitHub, publish_package
    if not re.fullmatch(r'[0-9a-f]{32}', artifact) or not message.strip():
        raise ValueError('Supply a staged asset artifact and publication message')
    file = Path(root or Path(__file__).resolve().parents[1]) / '.runtime' / 'asset_publications' / (artifact + '.json')
    data = file.read_bytes()
    if sha(data) != expected_sha256:
        raise ValueError('Prepared asset changed; prepare again')
    package = json.loads(data)
    return publish_package(package, github or GitHub(package['target']['repository']), message)



def receive(call_connection, connection, transfer):
    """Read a prepared transfer packet chunk by chunk, checking order and checksums."""
    from . import asset_transfer
    if not 0 < transfer['bytes'] <= asset_transfer.PACKET_LIMIT or transfer['chunks'] != (transfer['bytes'] + asset_transfer.CHUNK - 1) // asset_transfer.CHUNK:
        raise ValueError('Invalid native asset transfer size')
    parts = []
    for index in range(transfer['chunks']):
        chunk = call_connection(connection, 'read_asset_transfer', transfer=transfer['transfer'], index=index)
        data = base64.b64decode(chunk['data'], validate=True)
        expected_length = min(asset_transfer.CHUNK, transfer['bytes'] - index * asset_transfer.CHUNK)
        if chunk['index'] != index or len(data) != expected_length or sha(data) != chunk['sha256']:
            raise ValueError('Native asset chunk checksum/order mismatch')
        parts.append(data)
    return b''.join(parts)


def copy_from_connection(directory, expected_sha256, output_directory, connection='studio',
                         verify_native=True, call_connection=None):
    """F72: copy an exported package from a connection to a new Mac directory.

    Every file travels; no Git baseline, no publication and no install. Checksums are always
    verified; verify_native also reads the libraries' definitions through local Houdini.
    """
    from . import asset_transfer
    if call_connection is None:
        from .client import call_connection
    destination = Path(output_directory).expanduser()
    if not destination.is_absolute() or destination.exists():
        raise ValueError('Copy into a new absolute directory')
    transfer = None
    try:
        transfer = call_connection(connection, 'begin_asset_transfer', directory=directory,
                                   expected_sha256=expected_sha256, baseline={'full': True})
        packet = receive(call_connection, connection, transfer)
        rebuilt = asset_transfer.reconstruct(packet, transfer['sha256'], None, None,
                                             str(destination), full=True)
    finally:
        if transfer is not None:
            try:
                call_connection(connection, 'discard_asset_transfer', transfer=transfer['transfer'])
            except Exception:
                pass  # Expiry removes abandoned packets; preserve the original error.
    result = dict(rebuilt, source_connection=connection, installed=False,
                  transfer={key: transfer[key] for key in ('bytes', 'chunks', 'package_bytes')})
    if verify_native:
        try:
            call_connection('local', 'verify_asset_package', directory=rebuilt['directory'],
                            expected_sha256=rebuilt['manifest_sha256'])
            result['native_verified'] = True
        except Exception as error:
            from .errors import error_details
            result['native_verified'] = False
            result['native_verification_error'] = getattr(error, 'details', None) or error_details(error)
    return result


def prepare_from_connection(directory, expected_sha256, repository, branch, tool_id,
                            label, description='', connection='local', root=None,
                            github=None, call_connection=None):
    """Receive a scoped file delta, reconstruct/verify on Mac, then stage locally."""
    from . import asset_transfer
    if call_connection is None:
        from .client import call_connection
    from .publishing import GitHub
    github = github or GitHub(repository)
    target = github.target(branch)
    previous = next((item for item in target['manifest']['tools'] if item['id'] == tool_id), None)
    if previous and previous.get('kind') != 'hda':
        raise ValueError('Use a new tool ID instead of replacing a Python rig entry')
    runtime = Path(root or Path(__file__).resolve().parents[1]) / '.runtime' / 'asset_rebuilds'
    runtime.mkdir(parents=True, exist_ok=True)
    directory_on_mac = runtime / uuid.uuid4().hex
    transfer = None
    try:
        with tempfile.TemporaryDirectory(prefix='.asset-base-', dir=str(runtime)) as temporary:
            baseline_directory, baseline_sha = None, None
            if previous:
                fetched = download(tool_id, str(Path(temporary) / 'base'), repository,
                                   branch, github=github, target=target)
                baseline_directory, baseline_sha = fetched['directory'], fetched['manifest_sha256']
            baseline = asset_transfer.inventory(baseline_directory, baseline_sha)
            transfer = call_connection(connection, 'begin_asset_transfer', directory=directory,
                                      expected_sha256=expected_sha256, baseline=baseline)
            packet = receive(call_connection, connection, transfer)
            rebuilt = asset_transfer.reconstruct(packet, transfer['sha256'],
                baseline_directory, baseline_sha, str(directory_on_mac))
        # Reads native definitions only. Does not install, execute scripts or edit a scene.
        call_connection('local', 'verify_asset_package', directory=rebuilt['directory'],
                        expected_sha256=rebuilt['manifest_sha256'])
        prepared = prepare(rebuilt['directory'], rebuilt['manifest_sha256'], repository, branch,
                           tool_id, label, description, target=target, root=root)
        prepared.update(publisher='Mac', source_connection=connection,
                        reconstructed_directory=rebuilt['directory'],
                        manifest_sha256=rebuilt['manifest_sha256'],
                        transfer={key:transfer[key] for key in ('bytes','chunks','changed_files','reused_files','package_bytes')})
        return prepared
    except Exception:
        import shutil
        shutil.rmtree(directory_on_mac, ignore_errors=True)
        raise
    finally:
        if transfer is not None:
            try:
                call_connection(connection, 'discard_asset_transfer', transfer=transfer['transfer'])
            except Exception:
                pass  # Expiry removes abandoned packets; preserve the original error.


def start_on_mac(artifact, expected_sha256, message, root=None, github=None):
    """Upload the exact reviewed artifact from this MCP host, never from Houdini."""
    import threading
    from .publishing import write_status
    if not re.fullmatch(r'[0-9a-f]{32}', artifact) or not message.strip():
        raise ValueError('Supply a prepared asset and message')
    folder = Path(root or Path(__file__).resolve().parents[1]) / '.runtime' / 'asset_publications'
    payload = (folder / (artifact + '.json')).read_bytes()
    if sha(payload) != expected_sha256:
        raise ValueError('Prepared asset changed; prepare again')
    status = folder / (artifact + '.status.json')
    if status.exists():
        previous = publication_status(artifact, root)
        if previous['status'] in ('running', 'published'):
            return previous
    package = json.loads(payload)
    initial = {'publication':artifact, 'status':'running', 'publisher':'Mac',
               'repository':package['target']['repository'], 'version':package['entry']['version']}
    write_status(status, initial)
    def run():
        try:
            result = publish(artifact, expected_sha256, message, root=root, github=github)
            write_status(status, dict(initial, **result, status='published'))
        except Exception as error:
            from .errors import error_details
            write_status(status, dict(initial, status='failed', error=error_details(error, 'publish_asset_package')))
    threading.Thread(target=run, name='Mac Asset Publisher ' + artifact, daemon=True).start()
    return initial


def publication_status(artifact, root=None):
    import threading
    if not re.fullmatch(r'[0-9a-f]{32}', artifact):
        raise ValueError('Invalid asset publication ID')
    file = Path(root or Path(__file__).resolve().parents[1]) / '.runtime' / 'asset_publications' / (artifact + '.status.json')
    state = json.loads(file.read_text())
    if state['status'] == 'running' and not any(t.name == 'Mac Asset Publisher ' + artifact for t in threading.enumerate()):
        state.update(status='failed', error='Publisher interrupted; inspect GitHub before preparing again')
        from .publishing import write_status
        write_status(file, state)
    return state
