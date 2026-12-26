"""Compare corresponding SOP geometry at a small set of explicit frames."""
import hashlib
import math

from .errors import error_details
from .sampling import temporary_state

DEFAULT_ATTRIBUTES = ['P', 'uv', 'N', 'up', 'orient', 'pscale', 'width', 'scale', 'v']


def topology(geometry):
    return [(prim.type().name(), prim.isClosed() if hasattr(prim, 'isClosed') else None,
             tuple(vertex.point().number() for vertex in prim.vertices())) for prim in geometry.prims()]


def schema(geometry):
    return {kind: {a.name(): (a.dataType().name(), a.size(), a.isArrayType()) for a in read()}
            for kind, read in [('point', geometry.pointAttribs), ('vertex', geometry.vertexAttribs),
                               ('primitive', geometry.primAttribs), ('detail', geometry.globalAttribs)]}


def values(geometry, kind, attribute):
    """Use bulk HOM reads for ordinary numeric attributes, including vertex UVs."""
    if kind != 'detail' and not attribute.isArrayType():
        prefix = {'point': 'point', 'vertex': 'vertex', 'primitive': 'prim'}[kind]
        suffix = {'Float': 'Float', 'Int': 'Int', 'String': 'String'}.get(attribute.dataType().name())
        if suffix:
            return getattr(geometry, prefix + suffix + 'AttribValues')(attribute.name())
    if kind == 'detail':
        return geometry.attribValue(attribute)
    elements = ((vertex for prim in geometry.prims() for vertex in prim.vertices()) if kind == 'vertex'
                else geometry.points() if kind == 'point' else geometry.prims())
    return tuple(element.attribValue(attribute) for element in elements)


def value_difference(left, right, tolerance):
    """Return the first differing component and the maximum absolute numeric difference."""
    first = None
    maximum = 0.0

    def visit(a, b, index=()):
        nonlocal first, maximum
        if isinstance(a, (tuple, list)) and isinstance(b, (tuple, list)):
            if len(a) != len(b):
                if first is None:
                    first = {'index': list(index), 'reason': 'length', 'left': len(a), 'right': len(b)}
                return
            for component, (av, bv) in enumerate(zip(a, b)):
                visit(av, bv, index + (component,))
        elif isinstance(a, (int, float)) and isinstance(b, (int, float)):
            finite = math.isfinite(a) and math.isfinite(b)
            difference = abs(a - b) if finite else 0.0
            maximum = max(maximum, difference)
            # IDs/integers compare exactly; tolerance applies to floating-point values.
            changed = a != b if isinstance(a, int) and isinstance(b, int) else difference > tolerance
            if not finite or changed:
                if first is None:
                    first = {'index': list(index), 'reason': 'value' if finite else 'nonfinite',
                             'left': a if math.isfinite(a) else str(a),
                             'right': b if math.isfinite(b) else str(b)}
        elif a != b and first is None:
            first = {'index': list(index), 'reason': 'value', 'left': a, 'right': b}

    visit(left, right)
    return first, maximum


def compare_geometry(left, right, attributes, tolerance):
    counts = lambda geo: {'points': geo.intrinsicValue('pointcount'),
                          'primitives': geo.intrinsicValue('primitivecount')}
    row = {'matches': True, 'counts': {'left': counts(left), 'right': counts(right)},
           'topology_changed': topology(left) != topology(right), 'changed_attributes': [],
           'max_numeric_difference': 0.0}
    differences = []
    if row['counts']['left'] != row['counts']['right'] or row['topology_changed']:
        row['matches'] = False
    left_schema, right_schema = schema(left), schema(right)
    for kind in left_schema:
        if left_schema[kind] != right_schema[kind]:
            row['matches'] = False
            differences.append({'class': kind, 'reason': 'schema',
                                'left': left_schema[kind], 'right': right_schema[kind]})
        for name in attributes:
            a, b = left_schema[kind].get(name), right_schema[kind].get(name)
            if a is None and b is None:
                continue
            if a != b:
                row['changed_attributes'].append(kind + ':' + name)
                continue
            find = {'point': 'findPointAttrib', 'vertex': 'findVertexAttrib',
                    'primitive': 'findPrimAttrib', 'detail': 'findGlobalAttrib'}[kind]
            first, maximum = value_difference(values(left, kind, getattr(left, find)(name)),
                                               values(right, kind, getattr(right, find)(name)), tolerance)
            row['max_numeric_difference'] = max(row['max_numeric_difference'], maximum)
            if first is not None:
                row['matches'] = False
                row['changed_attributes'].append(kind + ':' + name)
                differences.append(dict(first, **{'class': kind, 'attribute': name,
                                                 'max_difference': maximum}))
    return row, differences


def hash_digits(tolerance):
    """Decimal places for hash mode: tolerance 1e-4 rounds floats to 4 places (0 → 10 places)."""
    if tolerance <= 0:
        return 10
    return max(0, min(10, round(-math.log10(tolerance))))


def _feed(digest, value, digits):
    if isinstance(value, float):
        # Round, then add 0.0 so -0.0 and 0.0 hash the same.
        digest.update(repr(round(value, digits) + 0.0).encode() if math.isfinite(value) else repr(value).encode())
    elif isinstance(value, (tuple, list)):
        digest.update(b'(')
        for item in value:
            _feed(digest, item, digits)
            digest.update(b',')
        digest.update(b')')
    else:
        digest.update(repr(value).encode())


def attribute_hashes(geometry, digits):
    """One short hash per attribute (every class) plus topology, with floats rounded."""
    hashes = {}
    digest = hashlib.sha1()
    _feed(digest, topology(geometry), digits)
    hashes['topology'] = digest.hexdigest()[:16]
    for kind, read in [('point', geometry.pointAttribs), ('vertex', geometry.vertexAttribs),
                       ('primitive', geometry.primAttribs), ('detail', geometry.globalAttribs)]:
        for attribute in read():
            digest = hashlib.sha1()
            digest.update(repr((attribute.dataType().name(), attribute.size(), attribute.isArrayType())).encode())
            _feed(digest, values(geometry, kind, attribute), digits)
            hashes[kind + ':' + attribute.name()] = digest.hexdigest()[:16]
    return hashes


def geometry_hash(hashes):
    digest = hashlib.sha1()
    for key in sorted(hashes):
        digest.update((key + '=' + hashes[key] + ';').encode())
    return digest.hexdigest()[:16]


def compare_hashes(left, right, tolerance):
    """T42: hash every attribute on both sides and name the ones that differ."""
    digits = hash_digits(tolerance)
    a, b = attribute_hashes(left, digits), attribute_hashes(right, digits)
    counts = lambda geo: {'points': geo.intrinsicValue('pointcount'),
                          'primitives': geo.intrinsicValue('primitivecount')}
    differences = []
    for key in sorted(set(a) | set(b)):
        if a.get(key) == b.get(key):
            continue
        kind, _, name = key.partition(':')
        reason = 'missing_left' if key not in a else 'missing_right' if key not in b else 'hash'
        differences.append({'class': kind, 'attribute': name or None, 'reason': reason})
    row = {'matches': not differences, 'counts': {'left': counts(left), 'right': counts(right)},
           'topology_changed': a['topology'] != b['topology'],
           'changed_attributes': [d['class'] + (':' + d['attribute'] if d['attribute'] else '') for d in differences
                                  if d['class'] != 'topology'],
           'hash_digits': digits, 'left_hash': geometry_hash(a), 'right_hash': geometry_hash(b)}
    return row, differences


def compare_selected(hou, left, right, attributes, tolerance, comparison_mode, group_attribute, shape_samples):
    if comparison_mode == 'hash':
        return compare_hashes(left, right, tolerance)
    if comparison_mode == 'shape':
        from .shape_comparison import compare_shape
        return compare_shape(hou, left, right, tolerance, group_attribute, shape_samples)
    return compare_geometry(left, right, attributes, tolerance)


def compare_frames(operations, pairs, frames, attributes=None, tolerance=1e-6,
                   overrides=None, max_differences=20, comparison_mode='exact',
                   group_attribute='path', shape_samples=128):
    from .shape_comparison import validate_options
    validate_options(comparison_mode, shape_samples, group_attribute)
    if not 1 <= len(pairs) <= 5 or not 1 <= len(frames) <= 30:
        raise ValueError('Supply 1–5 geometry pairs and 1–30 frames')
    if any(not isinstance(frame, (int, float)) or not math.isfinite(frame) for frame in frames):
        raise ValueError('Frames must be finite numbers')
    if not isinstance(tolerance, (int, float)) or not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError('Tolerance must be finite and nonnegative')
    if not isinstance(max_differences, int) or not 0 <= max_differences <= 100:
        raise ValueError('max_differences must be between 0 and 100')
    attributes = DEFAULT_ATTRIBUTES if attributes is None else attributes
    if len(attributes) > 50 or any(not isinstance(name, str) for name in attributes):
        raise ValueError('Supply at most 50 attribute names')
    paths = list(dict.fromkeys(path for pair in pairs for path in (pair['left'], pair['right'])))
    for path in paths:
        operations.node(path)
    original_frame = operations.hou.frame()
    rows, differences = [], []
    matches = True
    maximum = 0.0
    with temporary_state(operations.hou, overrides):
        for frame in frames:
            operations.hou.setFrame(frame)
            snapshots = {}
            for path in paths:
                try:
                    node = operations.node(path)
                    node.cook(force=True)
                    errors, warnings = list(node.errors()), list(node.warnings())
                    if errors:
                        snapshots[path] = {'errors': errors, 'warnings': warnings}
                    else:
                        geometry = node.geometry()
                        if geometry is None:
                            raise ValueError('Node has no SOP geometry: ' + path)
                        snapshots[path] = {'geometry': geometry.freeze(), 'warnings': warnings}
                except Exception as error:
                    snapshots[path] = {'error': error_details(error, 'compare_frames')}
            comparisons = []
            for pair in pairs:
                a, b = snapshots[pair['left']], snapshots[pair['right']]
                if 'geometry' not in a or 'geometry' not in b:
                    row, details = {'matches': False, 'diagnostics': {
                        side: {key: value for key, value in snapshot.items() if key != 'geometry'}
                        for side, snapshot in [('left', a), ('right', b)]}}, []
                else:
                    row, details = compare_selected(operations.hou, a['geometry'], b['geometry'], attributes, tolerance,
                                                    comparison_mode, group_attribute, shape_samples)
                    if a['warnings'] or b['warnings']:
                        row['warnings'] = {'left': a['warnings'], 'right': b['warnings']}
                row.update(left=pair['left'], right=pair['right'])
                matches = matches and row['matches']
                maximum = max(maximum, row.get('max_numeric_difference', 0))
                for detail in details:
                    if len(differences) < max_differences:
                        differences.append(dict(detail, frame=frame, left_path=pair['left'], right_path=pair['right']))
                comparisons.append(row)
            rows.append({'frame': frame, 'comparisons': comparisons})
    return {'matches': matches, 'comparisons': len(pairs) * len(frames), 'tolerance': tolerance,
            'max_numeric_difference': maximum, 'comparison_mode': comparison_mode,
            'attributes_checked': (attributes if comparison_mode == 'exact' else
                                   'all' if comparison_mode == 'hash' else []), 'frames': rows,
            'differences': differences, 'restored_frame': original_frame,
            'restored_parameters': list(overrides or {})}
