"""Named numeric measurements on SOP geometry at chosen frames (no images).

Each measure is one of:
  {"name", "count": "points"|"primitives"|"vertices", "where"?}
  {"name", "stats": attribute, "class"?, "component"?, "where"?}   min/max/mean/count
  {"name", "group_by": attribute, "class"?, "where"?}               value -> count
  {"name", "bounds": true, "where"?}                                 point P min/max
  {"name", "detail": attribute}                                      detail value
  {"name", "samples": attribute, "class"?, "limit"?, "where"?}       first values (≤20)
  {"name", "schema": true}                                           attributes by class
  {"name", "hash": true, "digits"?}                                  geometry + attribute hashes
"where" is a list of [attribute, op, value] conditions on the measure's class, all of which
must hold. ops: < <= > >= == != in between. Geometry is read with Houdini's normal (unforced)
cook at each frame; frame, parameters and update mode are restored afterwards.
"""
import math
import time

POINT_LIMIT = 5_000_000
OPS = {'<': lambda a, b: a < b, '<=': lambda a, b: a <= b, '>': lambda a, b: a > b,
       '>=': lambda a, b: a >= b, '==': lambda a, b: a == b, '!=': lambda a, b: a != b,
       'in': lambda a, b: a in b, 'between': lambda a, b: b[0] <= a <= b[1]}
CLASSES = ('point', 'primitive')


def _round(value):
    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)
        return float('%.6g' % value)
    if isinstance(value, (list, tuple)):
        return [_round(v) for v in value]
    return value


def _values(hou, geo, cls, name):
    """Per-element values of a point/primitive attribute, tuples for vectors."""
    attrib = geo.findPointAttrib(name) if cls == 'point' else geo.findPrimAttrib(name)
    if attrib is None:
        raise ValueError('missing %s attribute %s' % (cls, name))
    kind, size = attrib.dataType(), attrib.size()
    prefix = 'point' if cls == 'point' else 'prim'
    if kind == hou.attribData.Float:
        flat = getattr(geo, prefix + 'FloatAttribValues')(name)
    elif kind == hou.attribData.Int:
        flat = getattr(geo, prefix + 'IntAttribValues')(name)
    elif kind == hou.attribData.String:
        flat = getattr(geo, prefix + 'StringAttribValues')(name)
    else:
        raise ValueError('unsupported attribute type for %s' % name)
    if size == 1 or kind == hou.attribData.String:
        return list(flat)
    return [tuple(flat[i:i + size]) for i in range(0, len(flat), size)]


def _mask(hou, geo, cls, where, cache):
    if not where:
        return None
    mask = None
    for condition in where:
        if not isinstance(condition, (list, tuple)) or len(condition) != 3 or condition[1] not in OPS:
            raise ValueError('where entries are [attribute, op, value] with op in ' + ' '.join(OPS))
        name, op, wanted = condition
        key = (cls, name)
        if key not in cache:
            cache[key] = _values(hou, geo, cls, name)
        test = OPS[op]
        if op in ('in', 'between') and not isinstance(wanted, (list, tuple)):
            raise ValueError('%s needs a list value' % op)
        hits = [test(value, wanted) for value in cache[key]]
        mask = hits if mask is None else [a and b for a, b in zip(mask, hits)]
    return mask


def _apply(values, mask):
    return values if mask is None else [v for v, keep in zip(values, mask) if keep]


def _measure(hou, geo, measure, cache):
    cls = measure.get('class', 'point')
    if cls not in CLASSES:
        raise ValueError('class must be point or primitive')
    if 'count' in measure:
        kind = measure['count']
        if kind == 'vertices':
            if measure.get('where'):
                raise ValueError('vertex counts do not take where')
            return geo.intrinsicValue('vertexcount')
        if kind not in ('points', 'primitives'):
            raise ValueError('count is points, primitives or vertices')
        count_cls = 'point' if kind == 'points' else 'primitive'
        mask = _mask(hou, geo, count_cls, measure.get('where'), cache)
        total = geo.intrinsicValue('pointcount' if count_cls == 'point' else 'primitivecount')
        return total if mask is None else sum(mask)
    if 'schema' in measure:
        return {kind: sorted(a.name() for a in read()) for kind, read in
                [('point', geo.pointAttribs), ('vertex', geo.vertexAttribs),
                 ('primitive', geo.primAttribs), ('detail', geo.globalAttribs)]}
    if 'hash' in measure:
        # Replaces geometry baselines: equal hashes before/after an edit prove identical output.
        from .comparison import attribute_hashes, geometry_hash
        digits = measure.get('digits', 4)
        if type(digits) is not int or not 0 <= digits <= 10:
            raise ValueError('digits must be 0–10')
        hashes = attribute_hashes(geo, digits)
        return {'geometry': geometry_hash(hashes), 'attributes': hashes}
    if 'samples' in measure:
        limit = measure.get('limit', 5)
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError('limit must be 1–20')
        name = measure['samples']
        key = (cls, name)
        if key not in cache:
            cache[key] = _values(hou, geo, cls, name)
        return [_round(value) for value in _apply(cache[key], _mask(hou, geo, cls, measure.get('where'), cache))[:limit]]
    if 'detail' in measure:
        attrib = geo.findGlobalAttrib(measure['detail'])
        if attrib is None:
            raise ValueError('missing detail attribute ' + measure['detail'])
        return _round(geo.attribValue(measure['detail']))
    if 'bounds' in measure:
        mask = _mask(hou, geo, 'point', measure.get('where'), cache)
        if ('point', 'P') not in cache:
            cache[('point', 'P')] = _values(hou, geo, 'point', 'P')
        points = _apply(cache[('point', 'P')], mask)
        if not points:
            return None
        return {'min': _round([min(p[i] for p in points) for i in range(3)]),
                'max': _round([max(p[i] for p in points) for i in range(3)])}
    if 'stats' in measure or 'group_by' in measure:
        name = measure.get('stats') or measure.get('group_by')
        key = (cls, name)
        if key not in cache:
            cache[key] = _values(hou, geo, cls, name)
        values = _apply(cache[key], _mask(hou, geo, cls, measure.get('where'), cache))
        if 'group_by' in measure:
            counts = {}
            for value in values:
                label = str(_round(value))
                counts[label] = counts.get(label, 0) + 1
            ordered = sorted(counts.items(), key=lambda item: -item[1])
            result = dict(ordered[:12])
            if len(ordered) > 12:
                result['…other'] = sum(count for _, count in ordered[12:])
            return result
        if not values:
            return {'count': 0}
        if isinstance(values[0], str):
            raise ValueError('stats need a numeric attribute; use group_by for strings')
        if isinstance(values[0], tuple):
            component = measure.get('component')
            values = ([v[component] for v in values] if component is not None
                      else [math.sqrt(sum(c * c for c in v)) for v in values])
        return {'count': len(values), 'min': _round(min(values)), 'max': _round(max(values)),
                'mean': _round(sum(values) / len(values))}
    raise ValueError('measure needs count, stats, group_by, bounds, detail, samples, schema or hash')


def probe(operations, paths, frames, measures, overrides=None):
    hou = operations.hou
    if not 1 <= len(paths) <= 5 or not 1 <= len(frames) <= 30 or not 1 <= len(measures) <= 20:
        raise ValueError('Supply 1–5 SOP paths, 1–30 frames and 1–20 measures')
    if any(not isinstance(f, (int, float)) or not math.isfinite(f) for f in frames):
        raise ValueError('Frames must be finite numbers')
    names = [m.get('name') or 'm%d' % i for i, m in enumerate(measures, 1)]
    if len(set(names)) != len(names):
        raise ValueError('Measure names must be unique')
    nodes = [operations.node(path) for path in paths]
    from .sampling import temporary_state
    rows = []
    started = time.monotonic()
    with temporary_state(hou, overrides):
        for frame in frames:
            hou.setFrame(frame)
            for node in nodes:
                row = {'frame': frame, 'path': node.path()}
                try:
                    geo = node.geometry()
                    if geo is None:
                        raise ValueError('node has no geometry')
                    if geo.intrinsicValue('pointcount') > POINT_LIMIT:
                        raise ValueError('more than %d points' % POINT_LIMIT)
                    cache, values = {}, {}
                    for name, measure in zip(names, measures):
                        try:
                            values[name] = _measure(hou, geo, measure, cache)
                        except (ValueError, hou.Error) as error:
                            values[name] = {'error': str(error)}
                    row['values'] = values
                    if node.errors():
                        row['errors'] = list(node.errors())[:3]
                    if node.warnings():
                        row['warnings'] = list(node.warnings())[:3]
                except (ValueError, hou.Error) as error:
                    row['error'] = str(error)
                rows.append(row)
    return {'rows': rows, 'seconds': round(time.monotonic() - started, 3)}


def changes(before, after):
    """Measures whose value differs between two probe results of the same request."""
    changed = []
    for old, new in zip(before['rows'], after['rows']):
        for name, value in new.get('values', {}).items():
            if old.get('values', {}).get(name) != value:
                changed.append({'frame': new['frame'], 'path': new['path'], 'measure': name,
                                'before': old.get('values', {}).get(name), 'after': value})
    return changed
