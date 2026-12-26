"""Protect parameter values, including multiparm instances, around interface edits (F66).

Houdini's undo of a template-group replacement can bring the interface back without the
multiparm instances or values that existed before. Callers snapshot the nodes they are about
to reshape; after a rollback the snapshot is compared with the live node, missing instances
are restored (counts first, then values) and anything that could not be restored is reported.
Animated parameters are compared but never rewritten.
"""
from .revisions import short, key_state

MAX_PROTECTED = 10


def _multiparm_counts(hou, templates):
    for template in templates:
        if template.type() != hou.parmTemplateType.Folder:
            continue
        if 'Multiparm' in template.folderType().name() and '#' not in template.name():
            yield template.name()
        yield from _multiparm_counts(hou, template.parmTemplates())


def _state(parm):
    keys = parm.keyframes()
    if keys:
        return {'animated': short([key_state(key) for key in keys])}
    expression = None
    try:
        expression = parm.expression()
    except Exception:
        pass
    if expression is not None:
        return {'expression': expression, 'language': str(parm.expressionLanguage())}
    value = parm.eval()
    if isinstance(value, str):
        value = parm.unexpandedString()
    elif hasattr(value, 'keys') and hasattr(value, 'basis'):
        # Ramp objects never compare equal; compare their content and restore the object.
        return {'value': ('ramp', tuple(str(b) for b in value.basis()), tuple(value.keys()),
                          tuple(value.values())), 'ramp': value}
    return {'value': value}


def snapshot(hou, node):
    counts = list(_multiparm_counts(hou, node.parmTemplateGroup().entries()))
    return {'path': node.path(), 'counts': counts, 'parms': {parm.name(): _state(parm) for parm in node.parms()}}


def _apply(hou, parm, state):
    if 'animated' in state:
        return False
    if 'expression' in state:
        language = hou.exprLanguage.Python if state['language'].endswith('Python') else hou.exprLanguage.Hscript
        parm.setExpression(state['expression'], language)
    else:
        parm.set(state.get('ramp', state['value']))
    return True


def _comparable(state):
    return {key: value for key, value in (state or {}).items() if key != 'ramp'}


def differences(hou, node, saved):
    """Parameter names whose live state differs from the snapshot (missing parameters included)."""
    live = {parm.name(): _comparable(_state(parm)) for parm in node.parms()}
    return sorted(name for name, state in saved['parms'].items() if live.get(name) != _comparable(state))


def restore(hou, saved):
    """Verify one snapshot against the live node; restore what can be restored."""
    node = hou.node(saved['path'])
    if node is None:
        return {'path': saved['path'], 'restored': [], 'unrestored': ['node missing']}
    before = differences(hou, node, saved)
    if not before:
        return {'path': saved['path'], 'restored': [], 'unrestored': []}
    with hou.undos.disabler():
        # Instance counts first, so the instance parameters exist before their values return.
        for name in saved['counts']:
            parm = node.parm(name)
            wanted = saved['parms'].get(name, {})
            if parm is not None and 'value' in wanted and _comparable(_state(parm)) != _comparable(wanted):
                parm.set(wanted.get('ramp', wanted['value']))
        for _ in range(3):
            for name in differences(hou, node, saved):
                parm = node.parm(name)
                if parm is not None:
                    try:
                        _apply(hou, parm, saved['parms'][name])
                    except Exception:
                        pass  # reported as unrestored by the final comparison
    after = differences(hou, node, saved)
    return {'path': saved['path'], 'restored': sorted(set(before) - set(after)), 'unrestored': after}


def snapshots(operations, paths, strict=False):
    """Snapshot up to MAX_PROTECTED nodes. Explicit requests (strict) fail beyond the cap;
    automatic protection of an edit's own nodes quietly covers the first ones."""
    paths = list(dict.fromkeys(paths))
    if len(paths) > MAX_PROTECTED:
        if strict:
            raise ValueError('Protect at most %d nodes' % MAX_PROTECTED)
        paths = paths[:MAX_PROTECTED]
    return {path: snapshot(operations.hou, operations.node(path)) for path in paths}


def restore_all(operations, saved):
    """Restore after a rolled-back failure; only nodes that needed attention are reported."""
    reports = []
    for state in saved.values():
        try:
            report = restore(operations.hou, state)
        except Exception as error:
            report = {'path': state['path'], 'restored': [], 'unrestored': ['restore failed: %s' % error]}
        if report['restored'] or report['unrestored']:
            reports.append(report)
    return reports


def annotate(error, reports):
    """Attach the restore outcome to a failure so the caller sees the real post-rollback state."""
    if not reports:
        return
    error.interface_restore = reports
    parts = []
    for report in reports:
        parts.append('%s: restored %d parameter(s)%s' % (
            report['path'], len(report['restored']),
            ', could not restore ' + ', '.join(report['unrestored'][:8]) if report['unrestored'] else ''))
    error.args = ((str(error.args[0]) if error.args else type(error).__name__)
                  + '; parameters after rollback: ' + ' | '.join(parts),) + tuple(error.args[1:])
