"""Opt-in success summaries. Warnings, failures, identities and timings survive."""

def edits(response, enabled=False):
    if not enabled:
        return response
    result = response.get('result')
    if not isinstance(result, dict):
        return response
    # The caller has completed validation. Only redundant diff text is removed.
    trimmed = dict(result)
    if 'changes' in result:
        trimmed['changes'] = [{key:value for key,value in row.items() if key not in ('diff','diff_truncated')}
                              for row in result['changes']]
    trimmed['compact'] = True
    return dict(response, result=trimmed)


def comparison(response, enabled=False):
    if not enabled or not response['matches']:
        return response
    # Per-frame measurements remain accessible with compact=False. Retain all
    # warnings and the compared paths/frames, attributes/mode and tolerance.
    trimmed = dict(response)
    rows = response.get('frames', [])
    trimmed['frames'] = [row['frame'] for row in rows]
    trimmed['pairs'] = [{'left':row['left'], 'right':row['right']} for row in rows[0]['comparisons']] if rows else []
    trimmed['warnings'] = [dict(frame=frame['frame'], left=row['left'], right=row['right'], warnings=row['warnings'])
                           for frame in rows for row in frame['comparisons'] if row.get('warnings')]
    if response.get('comparison_mode') == 'hash':
        # The hashes are the proof of identical output; keep them when trimming.
        trimmed['hashes'] = [dict(frame=frame['frame'], left=row['left'], right=row['right'],
                                  hash=row.get('right_hash'))
                             for frame in rows for row in frame['comparisons']]
    trimmed['compact'] = True
    return trimmed


# Inspection trimming (F55). Runs in the MCP process, so it applies to local and
# studio connections alike. compact=False on the tool returns the bridge output unchanged.

def _relative(path, root):
    if isinstance(path, str) and root and path.startswith(root.rstrip('/') + '/'):
        return path[len(root.rstrip('/')) + 1:]
    return path


def _neutral(color):
    return (isinstance(color, (list, tuple)) and len(color) == 3
            and max(color) - min(color) < 1e-3)


def node_row(row, root=None, keep_position=True):
    """Drop default-looking fields; keep identity, wiring, true flags and diagnostics."""
    out = {'path': _relative(row.get('path'), root), 'type': row.get('type')}
    inputs = []
    for item in row.get('inputs') or []:
        entry = [item.get('input'), _relative(item.get('source'), root)]
        if item.get('output'):
            entry.append(item['output'])
        inputs.append(entry)
    if inputs:
        out['inputs'] = inputs
    color = row.get('color')
    if color is not None and not _neutral(color):
        out['color'] = [round(c, 3) for c in color]
    if keep_position and row.get('position') is not None:
        out['position'] = [round(v, 2) for v in row['position']]
    flags = [name for name in ('display', 'render', 'bypassed') if row.get(name)]
    if flags:
        out['flags'] = flags
    for key, value in row.items():
        if key in ('path', 'type', 'inputs', 'color', 'position', 'display', 'render', 'bypassed',
                   'missing_parameters', 'parameter_count', 'next_offset'):
            continue
        if value in (None, [], {}, ''):
            continue
        out[key] = value
    return out


def network(response, root, enabled=True):
    if not enabled or not isinstance(response, dict) or 'nodes' not in response:
        return response
    trimmed = dict(response)
    trimmed['root'] = root
    trimmed['nodes'] = [node_row(row, root) for row in response['nodes']]
    trimmed['boxes'] = [dict(box, members=[_relative(m, root) for m in box.get('members', [])])
                        for box in response.get('boxes', [])]
    trimmed['compact'] = True
    return trimmed


def nodes(response, requested=None, enabled=True):
    if not enabled or not isinstance(response, dict) or 'nodes' not in response:
        return response
    rows = response['nodes']
    trimmed = dict(response)
    trimmed['nodes'] = [node_row(row, keep_position=False) for row in rows]
    if requested is not None:
        # Names that exist on no requested node are reported once; names present on
        # only some nodes are simply absent from the others' parameter lists.
        missing = [name for name in requested
                   if all(name in (row.get('missing_parameters') or []) for row in rows)]
        if missing:
            trimmed['missing_everywhere'] = missing
        partial = [row['path'] for row in rows if row.get('next_offset') is not None]
        if partial:
            trimmed['truncated_parameters'] = partial
    trimmed['compact'] = True
    return trimmed
