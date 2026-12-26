"""Prepare via a studio delta; upload from this MCP host only after explicit approval."""
import base64
import hashlib
import json
import threading
import uuid
from pathlib import Path
from .client import call_connection
from .publishing import GitHub, credentials, publish_package, write_status
from . import rig
from .rig_delta import decode_packet


def runtime():
    return Path(__file__).resolve().parents[1] / '.runtime' / 'mac_publications'


def record_file(artifact):
    if len(artifact) != 32 or any(c not in '0123456789abcdef' for c in artifact):
        raise ValueError('Invalid Mac publication ID')
    return runtime() / (artifact + '.json')


def prepare_on_mac(path, expected_revision, repository, branch, tool_id, label=None, description=None):
    if not tool_id:
        raise ValueError('tool_id is required: name the library entry this publish updates')
    github = GitHub(repository)
    target = github.target(branch)
    entry = next((item for item in target['manifest']['tools'] if item['id'] == tool_id), None)
    if entry is None:
        raise ValueError('Mac diff publication needs an existing published rig')
    packet = call_connection('studio', 'export_rig_delta', path=path, expected_revision=expected_revision)
    delta = decode_packet(packet)
    if delta['base_version'] != entry['version'] or delta['tool_id'] != tool_id:
        raise ValueError('Studio rig baseline is not the current published tool version')
    directory = runtime() / uuid.uuid4().hex
    directory.mkdir(parents=True, mode=0o700)
    try:
        packet_file = directory / 'delta.json'
        packet_file.write_text(json.dumps(packet))
        data = github.request('/contents/' + entry['path'] + '?ref=' + target['head'])
        if data.get('encoding') != 'base64':
            data = github.request('/git/blobs/' + data['sha'])
        builder = base64.b64decode(data['content'], validate=False)
        if hashlib.sha256(builder).hexdigest() != entry['sha256']:
            raise ValueError('Published base builder checksum mismatch')
        builder_file = directory / 'base.py'
        builder_file.write_bytes(builder)
        prepared = call_connection('local', 'rebuild_rig_delta', packet_file=str(packet_file),
            builder_file=str(builder_file), target=target, tool_id=tool_id,
            label=label or entry['label'], description=description if description is not None else entry.get('description',''))
        # Prepared artifacts are on this Mac, not the studio. No studio GitHub credentials required.
        source_file = Path(__file__).resolve().parents[1] / '.runtime/rig_exports' / (prepared['artifact']+'.json')
        if not source_file.is_file():
            raise ValueError('Local bridge must use the same tools checkout as the MCP host')
        record = dict(prepared, package_file=str(source_file), publisher='Mac')
        record_file(prepared['artifact']).write_text(json.dumps(record))
        return prepared
    finally:
        import shutil
        shutil.rmtree(directory)


def start_on_mac(artifact, expected_sha256, message, local_path=None, expected_local_revision=None,
                 instance_parameters=None):
    if not message.strip():
        raise ValueError('Supply a commit message')
    record = json.loads(record_file(artifact).read_text())
    status_file = record_file(artifact).with_suffix('.status.json')
    if status_file.exists():
        status = json.loads(status_file.read_text())
        if status['status'] in ('running', 'published'):
            return status
    payload = Path(record['package_file']).read_bytes()
    if hashlib.sha256(payload).hexdigest() != expected_sha256:
        raise ValueError('Prepared export checksum mismatch')
    # Offline publishing is explicit: verify the reviewed artifact against a local rig.
    if local_path is not None:
        if not expected_local_revision:
            raise ValueError('Offline publication requires the current local rig revision')
        call_connection('local', 'verify_mac_artifact', artifact=artifact, path=local_path,
                        expected_revision=expected_local_revision, instance_parameters=instance_parameters)
    else:
        if expected_local_revision or instance_parameters:
            raise ValueError('Local verification options require local_path')
        call_connection('studio', 'export_rig_delta', path=record['source_path'],
                        expected_revision=record['source_revision'])
    package = json.loads(payload)
    github = GitHub(package['target']['repository'], credentials())
    state = {'publication':artifact,'status':'running','publisher':'Mac','version':package['entry']['version'],
             'baseline_deferred': True, 'verification': 'local' if local_path else 'studio'}
    write_status(status_file,state)
    def run():
        try:
            result = publish_package(package,github,message)
            state.update(result,status='published')
            write_status(status_file,state)
        except Exception as error:
            from .errors import error_details
            state.update(status='failed',error=error_details(error,'publish_rig_from_mac'))
            write_status(status_file,state)
    threading.Thread(target=run,name='Mac Rig Publisher '+artifact,daemon=True).start()
    return state


def status_on_mac(publication, attach_studio=False):
    record=json.loads(record_file(publication).read_text())
    file=record_file(publication).with_suffix('.status.json')
    state=json.loads(file.read_text()) if file.exists() else {'publication':publication,'status':'prepared','publisher':'Mac'}
    if state['status']=='running' and not any(t.name=='Mac Rig Publisher '+publication for t in threading.enumerate()):
        state.update(status='failed',error={'type':'InterruptedPublication','message':'Publisher stopped; check GitHub before retrying'})
        write_status(file,state)
    if attach_studio and state['status']=='published' and not state.get('baseline_attached'):
        package=json.loads(Path(record['package_file']).read_text())
        snapshot=json.loads(base64.b64decode(package['files'][package['entry']['snapshot']]))
        try:
            call_connection('studio','confirm_mac_publication',path=record['source_path'],baseline=rig.pack(snapshot))
            state['baseline_attached']=True
            state['baseline_deferred']=False
            state.pop('warning',None)
        except Exception as error:
            state['warning']='Published; studio baseline attachment pending: '+str(error)
        write_status(file,state)
    return state


def verify_local_artifact(ops, artifact, path, expected_revision, instance_parameters=None):
    """Compare authored geometry settings/wiring, allowing explicit instance overrides only."""
    if getattr(ops, 'is_studio', False):
        raise PermissionError('Offline artifact verification must run locally')
    package = json.loads(rig.artifact_file(ops, artifact).read_bytes())
    desired = json.loads(base64.b64decode(package['files'][package['entry']['snapshot']]))
    current = rig.snapshot(ops, path)
    revision = rig.digest(current['nodes'])
    if revision != expected_revision:
        raise ValueError('Local rig changed since inspection')
    allowed = set(instance_parameters or [])
    for item in allowed:
        relative, _, name = item.rpartition('/')
        if relative not in current['nodes'] or name not in current['nodes'][relative]['parameters']:
            raise ValueError('Unknown instance parameter: ' + item)
    differences = rig.changes(desired['nodes'], current['nodes'], ('nodes',))
    critical = []
    import re
    for row in differences:
        place = row['location']
        if len(place) <= 2:
            critical.append(row)  # Node creation/deletion always matters.
            continue
        field = place[2]
        if field == 'parameters' and len(place) > 3:
            relative, name = place[1], place[3]
            node = ops.node(path) if relative == '.' else ops.node(path + '/' + relative)
            parm = node.parm(name)
            if relative + '/' + name in allowed:
                continue
            if parm is not None and parm.parmTemplate().type() == ops.hou.parmTemplateType.FolderSet:
                continue
            if parm is None and re.fullmatch(r'(folder|stdswitcher|switcher)\d+', name):
                continue
        elif field == 'user_data' and len(place) > 3 and place[3] == '___Version___':
            continue  # Houdini's platform initialization marker.
        elif field not in ('inputs', 'type', 'bypassed', 'render', 'parameters', 'controls', 'user_data'):
            continue  # Layout, labels and viewport display are instance metadata.
        if field == 'controls':
            # Native folder aliases vary on rebuild; verify templates without UI-only names.
            normalize = lambda code: re.sub(r'(folder|stdswitcher|switcher)\d+', 'native_folder', code)
            if normalize(row.get('before', '')) == normalize(row.get('after', '')):
                continue
        critical.append(row)
    if critical:
        locations = ['/'.join(row['location']) for row in critical[:12]]
        raise ValueError('Local rig does not match reviewed artifact: ' + repr(locations))
    return {'valid': True, 'revision': revision, 'version': package['entry']['version'],
            'instance_parameters': sorted(allowed), 'metadata_differences': len(differences)}
