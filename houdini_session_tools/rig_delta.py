"""Portable authored changes and disposable Mac rebuilds. No geometry/image transfer."""
import base64
import copy
import hashlib
import json
import zlib
from pathlib import Path
from . import rig

LIMIT = 32 * 1024 * 1024


def decode_packet(packet):
    blob = base64.b64decode(packet['data'], validate=True)
    if hashlib.sha256(blob).hexdigest() != packet['sha256']:
        raise ValueError('Delta checksum mismatch')
    decoder = zlib.decompressobj()
    raw = decoder.decompress(blob, LIMIT + 1)
    if len(raw) > LIMIT or not decoder.eof or decoder.unused_data:
        raise ValueError('Delta exceeds limit or is incomplete')
    value = json.loads(raw)
    if value.get('schema') != 1:
        raise ValueError('Unsupported delta schema')
    return value


def apply_changes(base, delta):
    if base['version'] != delta['base_version'] or rig.digest(base['nodes']) != delta['base_revision']:
        raise ValueError('Published baseline does not match the studio delta')
    target = copy.deepcopy(base)
    for row in delta['changes']:
        location = row['location']
        if len(location) < 2 or location[0] != 'nodes':
            raise ValueError('Delta must be scoped to rig nodes')
        path = location[1]
        if path != '.' and (path.startswith('/') or any(p in ('', '.', '..') for p in path.split('/'))):
            raise ValueError('Invalid relative node path')
        parent = target
        for key in location[:-1]:
            parent = parent[key]
        if row['kind'] == 'removed':
            del parent[location[-1]]
        elif row['kind'] in ('added', 'changed'):
            parent[location[-1]] = row['after']
        else:
            raise ValueError('Invalid change kind')
    if '.' not in target['nodes'] or rig.digest(target['nodes']) != delta['revision']:
        raise ValueError('Reconstructed delta revision mismatch')
    return target


def export_delta(ops, path, expected_revision):
    root = ops.node(path)
    stored = root.userData(rig.BASELINE_KEY)
    if not stored:
        raise ValueError('Rig needs its published baseline before exporting a delta')
    base, current = rig.unpack(stored), rig.snapshot(ops, path)
    revision = rig.digest(current['nodes'])
    if revision != expected_revision:
        raise ValueError('Rig changed since review; inspect again')
    delta = {'schema': 1, 'path': path, 'tool_id': current['tool_id'],
             'base_version': base['version'], 'base_revision': rig.digest(base['nodes']),
             'revision': revision, 'changes': [{k: v for k, v in row.items() if k != 'before'}
                  for row in rig.changes(base['nodes'], current['nodes'], ('nodes',))]}
    blob = zlib.compress(rig.encoded(delta))
    data = base64.b64encode(blob).decode('ascii')
    if len(data) > 700000:
        raise ValueError('Compressed delta exceeds single-message limit; narrow the rig or use a smaller publication')
    return {'data': data, 'sha256': hashlib.sha256(blob).hexdigest(),
            'bytes': len(data), 'changes': len(delta['changes']), 'base_version': base['version']}


def restore_parameters(hou, node, state, root_path):
    def restore(parm, value):
        if parm.isLocked():
            return
        if 'raw' in value and not parm.keyframes():
            raw = value['raw']
            raw = raw.replace('$RIG', root_path) if isinstance(raw, str) else raw
            if parm.rawValue() == raw:
                return
        if 'data' in value and not parm.keyframes() and parm.eval() == value['data']:
            return
        parm.deleteAllKeyframes()
        if 'keys' in value:
            for source in value['keys']:
                scope = {'hou': hou}
                exec(compile(source.replace('$RIG', root_path), '<rig-keyframe>', 'exec'), scope)
                keys = [v for v in scope.values() if isinstance(v, (hou.Keyframe, hou.StringKeyframe))]
                if len(keys) != 1:
                    raise ValueError('Expected one generated keyframe')
                parm.setKeyframe(keys[0])
        elif 'data' in value:
            parm.set(value['data'])
        else:
            raw = value['raw']
            kind = parm.parmTemplate().type()
            if kind in (hou.parmTemplateType.Button, hou.parmTemplateType.FolderSet):
                return
            if kind == hou.parmTemplateType.Data and raw == '':
                return  # Legacy baselines omitted dictionaries; the builder retained them.
            if kind == hou.parmTemplateType.Toggle:
                raw = {'on': 1, 'off': 0}.get(raw, raw)
            if kind in (hou.parmTemplateType.Float, hou.parmTemplateType.Int, hou.parmTemplateType.Toggle, hou.parmTemplateType.Folder):
                try:
                    raw = float(raw) if kind == hou.parmTemplateType.Float else int(raw)
                except (TypeError, ValueError) as error:
                    raise ValueError('Cannot restore numeric parameter: ' + parm.path()) from error
            elif isinstance(raw, str):
                raw = raw.replace('$RIG', root_path)
            try:
                parm.set(raw, follow_parm_reference=False)
            except Exception as error:
                raise ValueError('Cannot restore parameter: ' + parm.path()) from error
    # Counts must exist before restoring multiparm children and ramp knots.
    for name, value in state.items():
        parm = node.parm(name)
        if parm is not None and parm.isMultiParmParent():
            restore(parm, value)
    for name, value in state.items():
        parm = node.parm(name)
        if parm is not None and not parm.isMultiParmParent():
            restore(parm, value)


def restore_nodes(ops, root, target, affected):
    """Houdini-generated templates/keyframes are replayed as code, never as instructions."""
    nodes, root_path = target['nodes'], root.path()
    def lookup(path):
        return root if path == '.' else root.node(path)
    existing = {'.': root}
    existing.update({n.path()[len(root_path)+1:]: n for n in root.allSubChildren(recurse_in_locked_nodes=False)})
    for path in sorted(set(existing)-set(nodes), key=lambda p: p.count('/'), reverse=True):
        if path != '.' and lookup(path) is not None:
            lookup(path).destroy()
    for path in sorted(nodes, key=lambda p: (p.count('/'), p)):
        state = nodes[path]
        node = lookup(path)
        if node is not None and node.type().name() != state['type']:
            if path == '.':
                raise ValueError('Changing the rig root type needs a fresh publication')
            node.destroy(); node = None
        if node is None:
            parent_path, _, name = path.rpartition('/')
            parent = root if not parent_path else lookup(parent_path)
            node = parent.createNode(state['type'], name, run_init_scripts=False, exact_type_name=True)
            affected.add(path)
        if path not in affected:
            continue
        scope = {'hou': ops.hou}
        exec(compile(state['controls'].replace('$RIG', root_path), '<rig-controls>', 'exec'), scope)
        groups = [value for value in scope.values() if isinstance(value, ops.hou.ParmTemplateGroup)]
        if len(groups) != 1:
            raise ValueError('Expected one generated parameter template group')
        node.setParmTemplateGroup(groups[0])
        restore_parameters(ops.hou, node, state['parameters'], root_path)
        if 'position' in state:
            node.setPosition(ops.hou.Vector2(state['position']))
        node.setColor(ops.hou.Color(state['color']))
        node.setComment(state.get('comment', ''))
        for key in node.userDataDict():
            if key not in (rig.BASELINE_KEY, rig.VERSION_KEY, rig.TOOL_KEY) and key not in state['user_data']:
                node.destroyUserData(key)
        for key, value in state['user_data'].items():
            node.setUserData(key, value.replace('$RIG', root_path))
    # Connect after creation so added nodes may reference one another.
    for path in sorted(affected):
        if path not in nodes:
            continue
        node, state = lookup(path), nodes[path]
        for connection in node.inputConnections():
            node.setInput(connection.inputIndex(), None)
        for connection in state['inputs']:
            source_path = connection['source'].replace('$RIG', root_path)
            source = ops.hou.node(source_path)
            if source is None:
                # Indirect subnet inputs are items, not nodes.
                parent_path = source_path.rpartition('/')[0]
                parent = ops.hou.node(parent_path)
                source = next((item for item in parent.indirectInputs() if item.path() == source_path), None) if parent else None
            if source is None:
                raise ValueError('Missing referenced input: ' + source_path)
            node.setInput(connection['input'], source, connection['output'])
        for flag, method in [('display','setDisplayFlag'),('render','setRenderFlag'),('bypassed','bypass')]:
            if flag in state:
                getattr(node, method)(state[flag])
        if node.isNetwork():
            for box in node.networkBoxes(): box.destroy()
            for item in state['boxes']:
                box=node.createNetworkBox(item['name']); box.setComment(item['comment'])
                box.setPosition(ops.hou.Vector2(item['position'])); box.setSize(ops.hou.Vector2(item['size']))
                box.setColor(ops.hou.Color(item['color']))
                for name in item['members']:
                    member=node.node(name)
                    if member is not None: box.addItem(member)
            for note in node.stickyNotes(): note.destroy()
            for item in state['notes']:
                note=node.createStickyNote(item['name']);note.setText(item['text'])
                note.setPosition(ops.hou.Vector2(item['position']));note.setSize(ops.hou.Vector2(item['size']))
    # Some native shader inputs regenerate their output-name tables on connection.
    # Reapply values after all wiring; unchanged multiparm counts are left alone.
    for path in sorted(affected):
        if path in nodes:
            restore_parameters(ops.hou, lookup(path), nodes[path]['parameters'], root_path)


def rebuild_delta(ops, packet_file, builder_file, target, tool_id, label, description):
    if getattr(ops, 'is_studio', False):
        raise PermissionError('Rebuild/export for Mac publication must run on the local connection')
    packet = json.loads(Path(packet_file).read_text())
    delta = decode_packet(packet)
    before = (ops.hou.frame(), ops.hou.updateModeSetting(), tuple(ops.hou.selectedNodes()))
    container = None
    try:
        with ops.hou.undos.disabler():
            ops.hou.setUpdateMode(ops.hou.updateMode.Manual)
            import uuid
            container = ops.hou.node('/obj').createNode('subnet', '__mac_publish_'+uuid.uuid4().hex[:8], run_init_scripts=False)
            container.setDisplayFlag(False)
            scope={'__name__':'published_base'}
            exec(compile(Path(builder_file).read_bytes(), '<published-base>', 'exec'), scope)
            root = scope['build'](container)
            base = rig.unpack(root.userData(rig.BASELINE_KEY))
            desired = apply_changes(base, delta)
            affected = {row['location'][1] for row in delta['changes']}
            restore_nodes(ops, root, desired, affected)
            actual = rig.snapshot(ops, root.path())
            # Verify authored changes before staging; platform-only initialization differences are reported.
            differences = rig.changes(desired['nodes'], actual['nodes'], ('nodes',))
            def meaningful(row):
                place = row['location']
                if len(place) < 3 or place[1] not in affected:
                    return False
                if place[2] not in ('parameters', 'inputs', 'type'):
                    return False
                if place[2] == 'parameters' and len(place) > 3:
                    node = root if place[1] == '.' else root.node(place[1])
                    parm = node.parm(place[3]) if node else None
                    if parm is not None and parm.parmTemplate().type() == ops.hou.parmTemplateType.FolderSet:
                        return False  # Selected UI tab does not alter the rig.
                    import re
                    if parm is None and re.fullmatch(r'(folder|stdswitcher|switcher)\d+', place[3]):
                        return False  # Native folder sets can be renamed by HOM.
                return True
            critical = [row for row in differences if meaningful(row)]
            if critical:
                places = [{k: str(v)[:180] for k,v in row.items()} for row in critical[:8]]
                raise ValueError('Mac rebuild did not reproduce authored settings: '+repr(places))
            prepared = rig.stage(ops, root.path(), target, tool_id, label, description, rig.digest(actual['nodes']))
            prepared.update(source_path=delta['path'], source_revision=delta['revision'],
                            source_base_version=delta['base_version'], delta_bytes=packet['bytes'],
                            rebuild_metadata_differences=len(differences), publisher='Mac')
            return prepared
    finally:
        with ops.hou.undos.disabler():
            if container is not None: container.destroy()
            ops.hou.setFrame(before[0]); ops.hou.setUpdateMode(before[1])
            for node in ops.hou.selectedNodes(): node.setSelected(False)
            for node in before[2]: node.setSelected(True)


def confirm_publication(ops, path, baseline):
    state=rig.unpack(baseline)
    root=ops.node(path)
    root.setUserData(rig.BASELINE_KEY, baseline)
    root.setUserData(rig.VERSION_KEY, state['version'])
    root.setUserData(rig.TOOL_KEY, state['tool_id'])
    return {'baseline_attached':True,'version':state['version']}
