"""Read and search wrangle source. Source edits go through Operations.edit."""

from .inspection import parameter_row


class SnippetCookError(RuntimeError):
    def __init__(self, diagnostics):
        super().__init__('Snippet validation failed; see diagnostics')
        self.diagnostics = diagnostics


def snippet_parm(operations, path):
    node = operations.node(path)
    parm = node.parm('snippet')
    if parm is None:
        raise ValueError('Node has no snippet parameter: ' + path)
    return node, parm


def inspect_snippets(operations, paths, include_controls=True):
    if not 1 <= len(paths) <= 30 or len(set(paths)) != len(paths):
        raise ValueError('Supply 1–30 distinct wrangle paths')
    rows = []
    for path in paths:
        node, parm = snippet_parm(operations, path)
        row = {'path': path, 'revision': operations.revision(node),
               'code': parm.rawValue(), 'inputs': operations.connections(node)}
        if include_controls:
            node.updateParmStates()
            controls = [p for p in node.spareParms() if p.name() != 'snippet'
                        and p.parmTemplate().type() != operations.hou.parmTemplateType.FolderSet]
            if node.parm('class') is not None:
                controls.insert(0, node.parm('class'))
            row['controls'] = [parameter_row(operations.hou, p) for p in controls]
        rows.append(row)
    # Keep large source requests below the local/remote response limits.
    if sum(len(row['code'].encode('utf-8')) for row in rows) > 500000:
        raise ValueError('Source exceeds 500 KB; request fewer snippets')
    return {'nodes': rows}


def search_snippets(operations, root, query, context_lines=2, limit=20, offset=0, scan_limit=500):
    """Literal search, no cook. Paginate nodes and keep each matched excerpt bounded."""
    if not isinstance(query, str) or not 1 <= len(query) <= 256:
        raise ValueError('Supply a literal query of 1–256 characters')
    if not 0 <= context_lines <= 10 or not 1 <= limit <= 30 or not 1 <= scan_limit <= 1000 or offset < 0:
        raise ValueError('Invalid search context/limit/offset')
    parent = operations.node(root)
    nodes = (parent,) + tuple(parent.allSubChildren(recurse_in_locked_nodes=False))
    rows, read_bytes, scanned = [], 0, 0
    response_bytes = 0
    skipped = []
    cursor = offset
    for node in nodes[offset:offset + scan_limit]:
        cursor += 1
        scanned += 1
        parm = node.parm('snippet')
        if parm is None:
            continue
        source = parm.rawValue()
        size = len(source.encode('utf-8'))
        if size > 500000:
            skipped.append({'path':node.path(), 'reason':'source exceeds 500 KB; inspect separately'})
            continue
        read_bytes += size
        if read_bytes > 500000:
            cursor -= 1
            break
        count = source.count(query)
        if not count:
            continue
        lines = source.splitlines()
        position, excerpts = 0, []
        while len(excerpts) < 5:
            found = source.find(query, position)
            if found < 0:
                break
            line = source.count('\n', 0, found)
            last = line + query.count('\n')
            first, end = max(0, line - context_lines), min(len(lines), last + context_lines + 1)
            excerpts.append({'match_line':line + 1, 'first_line':first + 1,
                             'text':'\n'.join(lines[first:end])[:4000]})
            position = found + len(query)
        node_class = node.parm('class')
        rows.append({'path':node.path(), 'revision':operations.revision(node),
                     'class':node_class.evalAsString() if node_class else None,
                     'occurrences':count, 'excerpts':excerpts,
                     'excerpts_truncated':count > len(excerpts) or any(len(x['text']) == 4000 for x in excerpts)})
        import json
        response_bytes += len(json.dumps(rows[-1]).encode('utf-8'))
        if response_bytes > 500000:
            rows.pop()
            cursor -= 1
            break
        if len(rows) >= limit:
            break
    return {'root':root, 'query':query, 'nodes':rows, 'scanned_nodes':scanned,
            'next_offset':cursor if cursor < len(nodes) else None, 'forced_cook':False,
            'source_budget_bytes':500000, 'skipped':skipped}
