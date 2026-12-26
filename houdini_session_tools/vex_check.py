"""Compile-only VEX checks (F57, F67). Embedded bridge: standard library + hou only.

Each wrangle is copied into a temporary, hidden geometry object with no inputs and
cooked there, so VEX compiles but runs over empty geometry. The artist's node and its
upstream network never cook. Undo is disabled for the scratch object, which is
always destroyed. Only VEX compile diagnostics are reported.

An item is {path} or {path, code} for an existing wrangle. For a wrangle that does not
exist yet (created later in the same edit) pass {path, type, code, parms}: the node is
created in the scratch object from the requested SOP type, its other parameters (such as
the run-over class) are applied, and the proposed code is compiled there.
"""
import uuid

COMPILE_MARKERS = ('Invalid source', 'Error:', 'Syntax error')
LIMIT = 30


def _compile_errors(messages):
    return [m for m in messages if any(marker in m for marker in COMPILE_MARKERS)]


def _apply_parms(operations, node, parms):
    """Best effort: parameter problems are reported by the real edit, not by the compile check."""
    from .parameter_values import parameter_value
    hou = operations.hou
    for name, value in (parms or {}).items():
        if name == 'snippet':
            continue
        try:
            if isinstance(value, list):
                target = node.parmTuple(name)
                if target is not None:
                    target.set(tuple(value))
            else:
                target = node.parm(name)
                if target is not None:
                    target.set(parameter_value(hou, target, value))
        except (ValueError, TypeError, hou.Error):
            continue


def _cook_errors(operations, copy):
    hou = operations.hou
    try:
        copy.cook(force=True)
    except hou.OperationFailed:
        pass
    return _compile_errors(list(copy.errors()))


def check(operations, items):
    """items: [{'path', 'code'?, 'type'?, 'parms'?}] → per-path compile results."""
    hou = operations.hou
    if not 1 <= len(items) <= LIMIT:
        raise ValueError('Supply 1–%d wrangles to check' % LIMIT)
    rows = []
    sop_types = hou.sopNodeTypeCategory().nodeTypes()
    with hou.undos.disabler():
        scratch = hou.node('/obj').createNode('geo', '__session_tools_vex_check_' + uuid.uuid4().hex[:8],
                                              run_init_scripts=False)
        try:
            scratch.setDisplayFlag(False)
            scratch.setRenderFlag(False) if hasattr(scratch, 'setRenderFlag') else None
            for item in items:
                code = item.get('code')
                if item.get('type'):
                    # A wrangle created in the same batch: build it here from the requested type.
                    row = {'path': item['path'], 'pending': True}
                    node_type = sop_types.get(item['type'])
                    if node_type is None:
                        row.update(checked=False, reason='Only SOP wrangle types can be compiled in isolation: '
                                   + item['type'])
                        rows.append(row)
                        continue
                    copy = scratch.createNode(item['type'], 'pending')
                    if copy.parm('snippet') is None:
                        row.update(checked=False, reason='Node type has no snippet parameter: ' + item['type'])
                        rows.append(row)
                        continue
                    _apply_parms(operations, copy, item.get('parms'))
                    if code is not None:
                        copy.parm('snippet').set(code)
                    errors = _cook_errors(operations, copy)
                    row.update(checked=True, ok=not errors, errors=errors)
                    if code is not None:
                        row['source'] = 'proposed'
                    rows.append(row)
                    continue
                node = operations.node(item['path'])
                row = {'path': node.path()}
                if node.parm('snippet') is None:
                    row.update(checked=False, reason='Node has no snippet parameter')
                elif node.type().category() != hou.sopNodeTypeCategory():
                    # POP/DOP wrangles need a solver context to compile; not checked here.
                    row.update(checked=False, reason='Only SOP wrangles can be compiled in isolation')
                else:
                    from .hda_lock import locked_ancestor
                    outer = locked_ancestor(node)
                    copy = hou.copyNodesTo((node,), scratch)[0]
                    if outer is not None and not outer.isLockedHDA():
                        # F107: copying out of a locked asset can unlock it, and undo is off here.
                        # It was locked, so its contents equal the definition: relocking restores it.
                        outer.matchCurrentDefinition()
                        row['relocked'] = outer.path()
                    for index in range(len(copy.inputs())):
                        copy.setInput(index, None)
                    # Other parameters edited in the same batch (for example the run-over class).
                    _apply_parms(operations, copy, item.get('parms'))
                    if code is not None:
                        copy.parm('snippet').deleteAllKeyframes()
                        copy.parm('snippet').set(code)
                    errors = _cook_errors(operations, copy)
                    row.update(checked=True, ok=not errors, errors=errors)
                    if code is not None:
                        row['source'] = 'proposed'
                rows.append(row)
        finally:
            scratch.destroy()
    return {'nodes': rows, 'ok': all(r.get('ok', True) for r in rows),
            'forced_cook': False, 'method': 'isolated scratch compile; artist nodes not cooked'}
