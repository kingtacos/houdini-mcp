"""Node revisions from stored definitions only (F68).

A revision hashes what an artist or tool can edit: metadata, comment, interface, boxes and
each parameter's raw value or keyframes. Expressions contribute their text, never the value
they currently evaluate to, so a referenced channel changing does not look like an edit.
The per-part hashes are remembered so a rejected guard can name what changed.
"""
import hashlib
import json
from collections import OrderedDict

REMEMBERED = 400


def short(value):
    return hashlib.blake2b(json.dumps(value, default=str, sort_keys=True).encode(), digest_size=6).hexdigest()


def key_state(key):
    """Stored definition of one keyframe. Expression keys never include a value."""
    def get(name):
        try:
            return getattr(key, name)()
        except Exception:
            return None
    expression = get('expression')
    if expression is not None:
        return ['expression', get('time'), expression, str(get('expressionLanguage'))]
    value = get('value')
    if value is None:
        # Unrecognised keyframe type: fall back to its generated code.
        return ['code', key.asCode()]
    return ['key', get('time'), value, get('inSlope'), get('slope'), get('inAccel'), get('accel'),
            str(get('interpolation'))]


def parm_state(parm):
    keys = parm.keyframes()
    if keys:
        return ['keys', [key_state(key) for key in keys]]
    return ['raw', parm.rawValue()]


def parts(operations, node):
    from .network_boxes import snapshot
    return {'metadata': short(operations.summary(node)), 'comment': short(node.comment()),
            'interface': short(node.parmTemplateGroup().asDialogScript()),
            'boxes': short(snapshot(node)),
            'parms': {parm.name(): short(parm_state(parm)) for parm in node.parms()}}


def revision(operations, node):
    state = parts(operations, node)
    digest = hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()[:16]
    memory = operations.__dict__.setdefault('_revision_parts', OrderedDict())
    memory[(node.path(), digest)] = state
    memory.move_to_end((node.path(), digest))
    while len(memory) > REMEMBERED:
        memory.popitem(last=False)
    return digest


def describe_change(operations, node, expected):
    """Name what differs between the inspected revision and the live node, when remembered."""
    old = operations.__dict__.get('_revision_parts', {}).get((node.path(), expected))
    if old is None:
        return 'inspected state no longer remembered'
    live = parts(operations, node)
    changed = [name for name in ('metadata', 'comment', 'interface', 'boxes') if old[name] != live[name]]
    names = sorted(name for name in set(old['parms']) | set(live['parms'])
                   if old['parms'].get(name) != live['parms'].get(name))
    if names:
        changed.append('parameters ' + ', '.join(names[:12]) + (' …' if len(names) > 12 else ''))
    return '; '.join(changed) or 'no stored difference found'
