"""Focused graph reads and combined, validated edits. No image capture."""


def inspect_focus(ops, root, names=None, query=None, neighbors=1, include_source=True):
    parent = ops.node(root)
    nodes = (parent,) + tuple(parent.allSubChildren(recurse_in_locked_nodes=False))
    by_path = {node.path(): node for node in nodes}
    if not names and not query:
        raise ValueError('Specify node names/relative paths or a name query')
    selected = set()
    missing = []
    for name in names or []:
        matches = [node for node in nodes if node.name() == name or node.path() == root.rstrip('/') + '/' + name]
        if not matches:
            missing.append(name)
        selected.update(matches)
    if query:
        words = query.lower().split()
        selected.update(node for node in nodes if all(word in node.name().lower() for word in words))
    for _ in range(min(max(int(neighbors), 0), 2)):
        selected.update(other for node in tuple(selected) for other in node.inputs() + node.outputs()
                        if other is not None and other.path() in by_path)
    if len(selected) > 40:
        raise ValueError('Focus exceeds 40 nodes; narrow the names/query or neighbors')
    rows = []
    for node in sorted(selected, key=lambda n: n.path()):
        row = ops.summary(node)
        row['revision'] = ops.revision(node)
        node.updateParmStates()
        from .inspection import parameter_row
        row['controls'] = [parameter_row(ops.hou, p) for p in node.spareParms()
                           if p.name() != 'snippet' and p.parmTemplate().type() != ops.hou.parmTemplateType.FolderSet]
        if include_source and node.parm('snippet'):
            row['code'] = node.parm('snippet').rawValue()
        rows.append(row)
    import json
    if len(json.dumps(rows).encode()) > 650000:
        raise ValueError('Focus exceeds response budget; omit source or narrow the request')
    return {'root': root, 'nodes': rows, 'missing': missing, 'forced_cook': False}





