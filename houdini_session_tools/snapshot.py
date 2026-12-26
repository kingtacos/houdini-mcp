"""Whole-network snapshot as compact text (T48, 2026-10-12).

One read-only pass over every node under a path (not into locked assets): type,
flags, wiring with output ports, comment, non-default parameters (values,
expressions, references, keyframe counts), code, network boxes and sticky notes.
The MCP server (server.snapshot_network) pages it, writes it to a local file and
returns only a summary, so a whole setup can be read without flooding a
conversation or making a call per node.

Text format (one block per node, paths relative to the snapshot root):
    == FX/TAIL_RESAMPLE resample [display,bypassed]
      <- 0: FX/EDIT_PATH  1: FX/SPLIT:1          (input: source[:output port])
      # comment
      length = 0.05
      tx = `ch("../CONTROLS/scale")` (= 1.0)      (expression and its value; [py] = Python)
      scale -> FX/CONTROLS/scale                  (channel reference)
      snippet:
        | vector p = @P;                          (multi-line values)
    -- boxes in FX: NAME "label": member, member
    -- note in FX NAME: text
"""
import hashlib
import json

PAGE_CHARS = 400000          # well under the relay's 1 MB per result, as JSON
_PARM_PAGE = 500


def _walk(root):
    nodes, pending = [], [root]
    while pending:
        node = pending.pop(0)
        nodes.append(node)
        locked = getattr(node, 'isLockedHDA', None)
        if node.isNetwork() and not (locked and locked()):
            pending.extend(node.children())
    return nodes


def _custom_asset(ops, node):
    """A locked asset from outside Houdini's own install (native nodes such as
    attribwrangle are locked assets too; their internals are skipped silently)."""
    try:
        library = node.type().definition().libraryFilePath()
        hfs = ops.hou.getenv('HFS') or ''
        return not (hfs and library.startswith(hfs))
    except Exception:
        return True


def _relative(root_path, path):
    if path == root_path:
        return '.'
    if path.startswith(root_path + '/'):
        return path[len(root_path) + 1:]
    return path


def _value(value):
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, float):
        return repr(round(value, 6))
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, default=str, separators=(',', ':'))
    return str(value)


def _parameters(ops, node):
    from .inspection import inspect_parameters
    rows, offset = [], 0
    while offset is not None:
        page = inspect_parameters(ops.hou, node, None, True, False, _PARM_PAGE, offset)
        rows += page.get('parameters', [])
        offset = page.get('next_offset')
    return rows


def _parameter_lines(ops, node, root_path):
    lines = []
    for row in _parameters(ops, node):
        name = row['name']
        value = row.get('value', row.get('raw'))
        marks = []
        try:
            keys = len(node.parm(name).keyframes())
            if keys > 1:
                marks.append('%d keys' % keys)
        except Exception:
            pass
        if row.get('hidden'):
            marks.append('hidden')
        suffix = ('  (' + ', '.join(marks) + ')') if marks else ''
        if row.get('reference'):
            target = _relative(root_path, row['reference'])
            if '/' not in target:
                target = './' + target          # a parameter on the snapshot root
            lines.append('  %s -> %s%s' % (name, target, suffix))
        elif row.get('expression') is not None:
            language = ' [py]' if str(row.get('language', '')).lower().startswith('python') else ''
            lines.append('  %s = `%s`%s (= %s)%s' % (name, row['expression'], language, _value(value), suffix))
        elif isinstance(value, str) and '\n' in value:
            lines.append('  %s:%s' % (name, suffix))
            lines.extend('    | ' + line for line in value.rstrip('\n').split('\n'))
        elif value is None and any(key.endswith('_error') for key in row):
            lines.append('  %s = <error: %s>%s' % (name, row.get('value_error') or row.get('raw_error'), suffix))
        else:
            lines.append('  %s = %s%s' % (name, _value(value), suffix))
    return lines


def _block(ops, node, root_path):
    summary = ops.summary(node)
    flags = [flag for flag in ('display', 'render', 'bypassed') if summary.get(flag)]
    locked = getattr(node, 'isLockedHDA', None)
    if locked and locked() and node.isNetwork() and _custom_asset(ops, node):
        flags.append('locked asset: contents not listed')
    lines = ['== %s %s%s' % (_relative(root_path, node.path()), summary['type'],
                             (' [' + ','.join(flags) + ']') if flags else '')]
    inputs = ['%d: %s%s' % (c['input'], _relative(root_path, c['source']), ':%d' % c['output'] if c['output'] else '')
              for c in summary.get('inputs', [])]
    if inputs:
        lines.append('  <- ' + '  '.join(inputs))
    comment = node.comment()
    if comment:
        lines.extend('  # ' + line for line in comment.split('\n'))
    lines.extend(_parameter_lines(ops, node, root_path))
    if node.isNetwork():
        from .network_boxes import snapshot as boxes
        for box in boxes(node):
            members = ', '.join(_relative(root_path, member) for member in box['members'])
            lines.append('-- box in %s: %s %s: %s' % (_relative(root_path, node.path()), box['name'],
                                                       json.dumps(box['label']), members))
        for note in node.stickyNotes():
            lines.append('-- note in %s %s: %s' % (_relative(root_path, node.path()), note.name(),
                                                    note.text().replace('\n', ' / ')))
    return '\n'.join(lines)


def _revision(ops, nodes, root_path):
    """The subtree's revision: every node's own revision (stored definitions, so an
    upstream value changing is not an edit) and the node set."""
    digest = hashlib.sha256()
    for node in nodes:
        digest.update(('%s %s\n' % (_relative(root_path, node.path()), ops.revision(node))).encode())
    return digest.hexdigest()[:16]


def snapshot_network(ops, path, offset=0, max_chars=PAGE_CHARS, revision_only=False):
    root = ops.node(path)
    root_path = root.path()
    nodes = _walk(root)
    revision = _revision(ops, nodes, root_path)
    head = {'path': root_path, 'total': len(nodes), 'revision': revision,
            'scene': ops.hou.hipFile.basename()}
    if revision_only:
        return head
    # Pages share one rendering (made on the first page) so they fit together.
    cache = ops.__dict__.get('_snapshot_cache')
    if offset == 0 or not cache or cache[0] != (root_path, revision):
        cache = ((root_path, revision), [_block(ops, node, root_path) for node in nodes])
        ops.__dict__['_snapshot_cache'] = cache
    blocks = cache[1]
    offset = max(0, int(offset))
    page, size, index = [], 0, offset
    while index < len(blocks) and (not page or size + len(blocks[index]) + 1 <= max_chars):
        page.append(blocks[index])
        size += len(blocks[index]) + 1
        index += 1
    head.update(offset=offset, nodes=len(page), text='\n'.join(page) + ('\n' if page else ''),
                next_offset=index if index < len(blocks) else None)
    if head['next_offset'] is None:
        ops.__dict__.pop('_snapshot_cache', None)
    return head
