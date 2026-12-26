"""Portable rig baselines and reviewable exports. No cooks or frame changes."""
import base64
import difflib
import hashlib
import json
import re
import uuid
import zlib

BASELINE_KEY = 'session_tools_rig_baseline'
VERSION_KEY = 'houdini_effects_library_version'
TOOL_KEY = 'houdini_effects_library_tool'


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def pack(value):
    return base64.b64encode(zlib.compress(encoded(value))).decode('ascii')


def unpack(value):
    result = json.loads(zlib.decompress(base64.b64decode(value)))
    if result.get('schema') != 1:
        raise ValueError('Unsupported rig baseline schema')
    return result


def snapshot(ops, path):
    root = ops.node(path)
    root_path = root.path()
    def relative(node):
        return '.' if node == root else node.path()[len(root_path) + 1:]
    def normalize(value):
        if isinstance(value, str):
            return re.sub(re.escape(root_path) + r'(?![A-Za-z0-9_])', '$RIG', value)
        if isinstance(value, dict):
            return {key: normalize(item) for key, item in value.items()}
        if isinstance(value, (tuple, list)):
            return [normalize(item) for item in value]
        return value
    nodes = {}
    for node in (root,) + tuple(root.allSubChildren(recurse_in_locked_nodes=False)):
        parms = {}
        for parm in node.parms():
            keys = [key.asCode() for key in parm.keyframes()]
            # Animated parameters must compare keys, not their value at today's frame.
            if keys:
                parms[parm.name()] = {'keys': keys}
            elif parm.parmTemplate().type() == ops.hou.parmTemplateType.Data:
                # Dictionary parameters have an empty rawValue; retain authored data.
                value = parm.eval()
                if not isinstance(value, dict):
                    raise ValueError('Unsupported data parameter: ' + parm.path())
                parms[parm.name()] = {'data': value}
            else:
                parms[parm.name()] = {'raw': parm.rawValue()}
        data = ops.summary(node)
        data.pop('path')
        if node == root:
            data.pop('position')  # Instance placement in /obj is not a rig edit.
        data['parameters'] = parms
        data['controls'] = node.parmTemplateGroup().asCode()
        data['comment'] = node.comment()
        data['user_data'] = {key: value for key, value in node.userDataDict().items()
                             if key not in (BASELINE_KEY, VERSION_KEY, TOOL_KEY)}
        data['boxes'] = [{'name': box.name(), 'comment': box.comment(),
                          'position': list(box.position()), 'size': list(box.size()),
                          'color': list(box.color().rgb()),
                          'members': sorted(item.name() for item in box.items())}
                         for box in (node.networkBoxes() if node.isNetwork() else ())]
        data['notes'] = [{'name': note.name(), 'text': note.text(),
                          'position': list(note.position()), 'size': list(note.size())}
                         for note in (node.stickyNotes() if node.isNetwork() else ())]
        nodes[relative(node)] = normalize(data)
    return {'schema': 1, 'tool_id': root.userData(TOOL_KEY),
            'version': root.userData(VERSION_KEY), 'nodes': nodes}


def changes(base, current, location=()):
    """Leaf edits keep independent controls mergeable; add/delete stays structural."""
    if isinstance(base, dict) and isinstance(current, dict):
        result = []
        for key in sorted(base.keys() | current.keys()):
            here = location + (key,)
            if key not in base:
                result.append({'location': here, 'kind': 'added', 'after': current[key]})
            elif key not in current:
                result.append({'location': here, 'kind': 'removed', 'before': base[key]})
            else:
                result.extend(changes(base[key], current[key], here))
        return result
    if base != current:
        return [{'location': location, 'kind': 'changed', 'before': base, 'after': current}]
    return []


def conflicts(artist, main):
    result = []
    for left in artist:
        for right in main:
            a, b = left['location'], right['location']
            overlap = a[:len(b)] == b or b[:len(a)] == a
            # Deleting a subnet also conflicts with a newly added descendant node.
            for removed, edited in ((left, right), (right, left)):
                place, other = removed['location'], edited['location']
                if removed['kind'] == 'removed' and len(place) == 2 and place[0] == 'nodes':
                    overlap |= len(other) >= 2 and other[0] == 'nodes' and other[1].startswith(place[1] + '/')
            same = a == b and left['kind'] == right['kind'] and left.get('after') == right.get('after')
            if overlap and not same:
                result.append({'artist': a, 'main': b})
    return result


def compact_change(change):
    result = {'location': list(change['location']), 'kind': change['kind']}
    for side in ('before', 'after'):
        if side not in change:
            continue
        value = change[side]
        text = encoded(value).decode('utf-8')
        result[side] = value if len(text) <= 2000 else {'sha256': digest(value), 'characters': len(text)}
    before, after = change.get('before'), change.get('after')
    if isinstance(before, str) and isinstance(after, str):
        lines = list(difflib.unified_diff(before.splitlines(), after.splitlines(),
                                        fromfile='baseline', tofile='current', lineterm=''))
        result['diff'] = '\n'.join(lines)[:6000]
        result['diff_truncated'] = len('\n'.join(lines)) > 6000
    return result


def capture_baseline(ops, path, reference_path=None):
    value = snapshot(ops, reference_path or path)
    ops.node(path).setUserData(BASELINE_KEY, pack(value))
    return {'path': path, 'reference': reference_path or path, 'baseline_revision': digest(value['nodes']),
            'version': value['version'], 'nodes': len(value['nodes'])}


def review(ops, path, main_path=None, limit=40, offset=0, node_paths=None, categories=None):
    stored = ops.node(path).userData(BASELINE_KEY)
    if not stored:
        raise ValueError('No baseline. Capture one before editing, or supply a clean published reference to capture_rig_baseline.')
    base, current = unpack(stored), snapshot(ops, path)
    artist = changes(base['nodes'], current['nodes'], ('nodes',))
    main = changes(base['nodes'], snapshot(ops, main_path)['nodes'], ('nodes',)) if main_path else []
    allowed = {'parameters','controls','inputs','type','position','color','comment','user_data','boxes','notes','display','render','bypassed'}
    if categories and not set(categories) <= allowed:
        raise ValueError('Unknown review category')
    unfiltered_count = len(artist)
    def selected(row):
        place = row['location']
        node = place[1] if len(place) > 1 else '.'
        return (not node_paths or any(p == '.' or node == p or node.startswith(p.rstrip('/') + '/') for p in node_paths)) and \
               (not categories or len(place) == 2 or place[2] in categories)
    artist = [row for row in artist if selected(row)]
    main = [row for row in main if selected(row)]
    overlapping = conflicts(artist, main)
    limit, offset = min(max(limit, 1), 100), max(offset, 0)
    # Budget actual JSON bytes, including escaped Unicode, below the relay limit.
    rows, used = [], 0
    for change in artist[offset:offset + limit]:
        row = compact_change(change)
        size = len(json.dumps(row).encode())
        if used + size > 500000:
            break
        rows.append(row)
        used += size
    shown_conflicts, used = [], 0
    for conflict in overlapping[:100]:
        used += len(json.dumps(conflict).encode())
        if used > 100000:
            break
        shown_conflicts.append(conflict)
    next_offset = offset + len(rows)
    return {'path': path, 'baseline_version': base['version'], 'revision': digest(current['nodes']),
            'baseline_revision': digest(base['nodes']), 'changed': bool(artist),
            'total_changes': len(artist), 'unfiltered_changes': unfiltered_count, 'changes': rows,
            'next_offset': next_offset if next_offset < len(artist) else None,
            'main_changes': len(main), 'total_conflicts': len(overlapping),
            'conflicts': shown_conflicts, 'conflicts_truncated': len(overlapping) > len(shown_conflicts),
            'note': 'Review only; nothing has been merged or overwritten.'}


def builder(ops, path, tool_id, version, baseline):
    source = ops.node(path).asCode(brief=True, recurse=True, save_keys_in_frames=True,
                                   save_box_membership=True, function_name='recreate_network')
    # Baselines contain $RIG paths so copied instances compare independently of their names.
    return ('import hou\n\n' + source + '\n' +
            'TOOL_VERSION = ' + repr(version) + '\n' +
            'RIG_BASELINE = ' + repr(pack(baseline)) + '\n\n' +
            'def build(parent=None):\n'
            '    parent = parent or hou.node("/obj")\n'
            '    before = set(parent.children())\n'
            '    try:\n'
            '        with hou.undos.group("Create Published Rig"):\n'
            '            recreate_network(parent)\n'
            '            created = set(parent.children()) - before\n'
            '            if len(created) != 1:\n'
            '                raise RuntimeError("Expected one published rig root")\n'
            '            node = created.pop()\n'
            '            node.setName(' + repr(tool_id) + ', unique_name=True)\n'
            '            node.setUserData(' + repr(TOOL_KEY) + ', ' + repr(tool_id) + ')\n'
            '            node.setUserData(' + repr(VERSION_KEY) + ', TOOL_VERSION)\n'
            '            node.setUserData(' + repr(BASELINE_KEY) + ', RIG_BASELINE)\n'
            '            return node\n'
            '    except Exception:\n'
            '        for created in set(parent.children()) - before:\n'
            '            created.destroy()\n'
            '        raise\n\n'
            'if __name__ == "__main__":\n'
            '    build()\n')


def stage(ops, path, target, tool_id, label, description, expected_revision):
    state = snapshot(ops, path)
    revision = digest(state['nodes'])
    if revision != expected_revision:
        raise ValueError('Rig changed since review; review again before preparing it')
    existing = next((item for item in target['manifest']['tools'] if item['id'] == tool_id), None)
    baseline = ops.node(path).userData(BASELINE_KEY)
    if existing and (not baseline or unpack(baseline)['version'] != existing['version']):
        raise ValueError('The baseline is not the current published version. Load latest main, review against it, '
                         'merge your changes, then capture the clean main reference as your baseline.')
    for node in (ops.node(path),) + tuple(ops.node(path).allSubChildren(recurse_in_locked_nodes=False)):
        if hasattr(node, 'isHardLocked') and node.isHardLocked():
            raise ValueError('Locked geometry is not included in a Python rig export: ' + node.path())
    version = revision[:12]
    state.update(tool_id=tool_id, version=version)
    source = builder(ops, path, tool_id, version, state).encode('utf-8')
    compile(source, '<published-rig>', 'exec')
    builder_path = 'tools/' + tool_id + '-' + version + '.py'
    snapshot_path = 'snapshots/' + tool_id + '-' + version + '.json'
    entry = dict(existing or {})
    entry.update(id=tool_id, label=label, description=description, path=builder_path,
                 version=version, sha256=hashlib.sha256(source).hexdigest(), snapshot=snapshot_path,
                 minimum_houdini_major=21, exported_with=ops.hou.applicationVersionString())
    manifest = dict(target['manifest'])
    manifest['tools'] = [item for item in manifest['tools'] if item['id'] != tool_id] + [entry]
    files = {builder_path: source, snapshot_path: encoded(state), 'manifest.json': encoded(manifest)}
    package = {'schema': 1, 'target': target, 'entry': entry, 'path': path, 'revision': revision,
               'files': {name: base64.b64encode(data).decode('ascii') for name, data in files.items()}}
    artifact = uuid.uuid4().hex
    folder = ops.root / '.runtime' / 'rig_exports'
    folder.mkdir(parents=True, exist_ok=True)
    payload = encoded(package)
    (folder / (artifact + '.json')).write_bytes(payload)
    return {'artifact': artifact, 'sha256': hashlib.sha256(payload).hexdigest(), 'bytes': len(payload),
            'path': path, 'revision': revision, 'version': version, 'repository': target['repository'],
            'branch': target['branch'], 'expected_head': target['head'],
            'files': [{'path': name, 'bytes': len(data)} for name, data in files.items()],
            'note': 'Prepared only. Publish requires explicit user authorization; no HIP or caches included.'}


def artifact_file(ops, artifact):
    if not re.fullmatch(r'[0-9a-f]{32}', artifact):
        raise ValueError('Invalid rig artifact ID')
    return ops.root / '.runtime' / 'rig_exports' / (artifact + '.json')


def validate_artifact(ops, artifact):
    package = json.loads(artifact_file(ops, artifact).read_bytes())
    current = snapshot(ops, package['path'])
    if digest(current['nodes']) != package['revision']:
        raise ValueError('Rig changed after preparation; review and prepare again')
    return {'valid': True, 'revision': package['revision']}
