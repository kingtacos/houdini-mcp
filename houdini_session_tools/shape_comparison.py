"""Bounded surface checks for intentional topology changes. Not render equivalence."""
import math


def validate_options(mode, samples, group_attribute):
    if mode not in ('exact', 'shape', 'hash'):
        raise ValueError('comparison_mode must be exact, shape or hash')
    if not isinstance(samples, int) or isinstance(samples, bool) or not 8 <= samples <= 256:
        raise ValueError('shape_samples must be between 8 and 256 per element/direction')
    if group_attribute is not None and (not isinstance(group_attribute, str) or not group_attribute):
        raise ValueError('group_attribute must be a primitive string attribute or None')


def elements(hou, geometry, attribute):
    if geometry.intrinsicValue('pointcount') > 1000000 or geometry.intrinsicValue('primitivecount') > 1000000:
        raise ValueError('Shape comparison exceeds one million points/primitives per input')
    if attribute is None:
        if geometry.intrinsicValue('primitivecount'):
            referenced = {vertex.point().number() for primitive in geometry.prims() for vertex in primitive.vertices()}
            if len(referenced) != geometry.intrinsicValue('pointcount'):
                raise ValueError('Mixed loose points and surfaces are unsupported; compare separate outputs')
        return {'<all>': geometry}
    if geometry.intrinsicValue('pointcount') == 0 and geometry.intrinsicValue('primitivecount') == 0:
        return {}
    definition = geometry.findPrimAttrib(attribute)
    if definition is None or definition.dataType() != hou.attribData.String or definition.size() != 1 or definition.isArrayType():
        raise ValueError('Shape grouping requires a scalar primitive string attribute: ' + attribute)
    groups = {}
    referenced = set()
    for primitive in geometry.prims():
        groups.setdefault(primitive.attribValue(attribute), []).append(primitive)
        referenced.update(vertex.point().number() for vertex in primitive.vertices())
    if len(groups) > 64:
        raise ValueError('Shape comparison supports at most 64 element groups')
    if len(referenced) != geometry.intrinsicValue('pointcount'):
        raise ValueError('Primitive grouping leaves unassigned points; use group_attribute=None')
    result = {}
    for name, primitives in groups.items():
        subset = hou.Geometry()
        selection = hou.Selection(tuple(primitives))
        subset.copy(geometry, prims=selection)
        result[name] = subset
    return result


def evenly_spaced(items, limit):
    count = len(items)
    if count <= limit:
        return list(items)
    return [items[i * (count - 1) // (limit - 1)] for i in range(limit)] if limit > 1 else [items[count // 2]]


def positions(geometry, limit):
    points, primitives = geometry.points(), geometry.prims()
    if any(not math.isfinite(value) for point in points for value in point.position()):
        raise ValueError('Shape geometry contains nonfinite point positions')
    if primitives:
        surface_points = {vertex.point().number(): vertex.point() for primitive in primitives
                          if primitive.type().name() in ('Polygon', 'Mesh') for vertex in primitive.vertices()}
        # Parametric primitive control points may be inside/off their surface.
        candidates = list(surface_points.values())
    else:
        candidates = points
    samples = [point.position() for point in evenly_spaced(candidates, limit // 2 if primitives else limit)]
    if primitives:
        for index, primitive in enumerate(evenly_spaced(primitives, limit - len(samples))):
            # Irrational-step coordinates are deterministic and stay inside [0,1].
            u, v = ((index + .5) * .61803398875) % 1, ((index + .5) * .41421356237) % 1
            try:
                samples.append(primitive.positionAtInterior(u, v))
            except Exception as error:
                raise ValueError('Cannot surface-sample primitive type ' + primitive.type().name()) from error
        # Small meshes need interior checks too, rather than only one sample per face.
        while len(samples) < limit:
            index = len(samples)
            primitive = primitives[index % len(primitives)]
            samples.append(primitive.positionAtInterior(((index + .5) * .61803398875) % 1,
                                                       ((index + .5) * .41421356237) % 1))
    if any(not math.isfinite(value) for point in samples for value in point):
        raise ValueError('Surface sampling returned a nonfinite position')
    return samples


def directed_distance(source_positions, target):
    distances = []
    for position in source_positions:
        if target.intrinsicValue('primitivecount'):
            primitive, _, _, distance = target.nearestPrim(position)
            if primitive is None:
                raise ValueError('Surface query returned no primitive')
        else:
            point = target.nearestPoint(position)
            if point is None:
                raise ValueError('Point query returned no point')
            distance = (point.position() - position).length()
        if not math.isfinite(distance):
            raise ValueError('Distance query returned a nonfinite distance')
        distances.append(distance)
    return {'samples': len(distances), 'maximum': max(distances, default=0),
            'mean': sum(distances) / len(distances) if distances else 0}


def compare_shape(hou, left, right, tolerance, group_attribute='path', samples=128):
    from .comparison import schema, topology
    a, b = elements(hou, left, group_attribute), elements(hou, right, group_attribute)
    if len(a.keys() | b.keys()) * samples > 8192:
        raise ValueError('Shape comparison exceeds 8192 samples per direction')
    rows, differences = [], []
    for name in sorted(a.keys() | b.keys()):
        row = {'element': name, 'matches': False}
        if name not in a or name not in b:
            row['reason'] = 'missing element'
            row['present'] = 'left' if name in a else 'right'
        else:
            source, target = a[name], b[name]
            ap, bp = positions(source, samples), positions(target, samples)
            row['counts'] = {side: {'points': geometry.intrinsicValue('pointcount'),
                                   'primitives': geometry.intrinsicValue('primitivecount')}
                             for side, geometry in [('left', source), ('right', target)]}
            if not ap and not bp:
                row.update(matches=True, bounds_difference=0, left_to_right={'samples': 0, 'maximum': 0, 'mean': 0},
                           right_to_left={'samples': 0, 'maximum': 0, 'mean': 0})
            elif not ap or not bp:
                row['reason'] = 'empty element'
            else:
                bounds_a, bounds_b = source.boundingBox(), target.boundingBox()
                delta = max(abs(x - y) for x, y in zip(tuple(bounds_a.minvec()) + tuple(bounds_a.maxvec()),
                                                       tuple(bounds_b.minvec()) + tuple(bounds_b.maxvec())))
                row.update(bounds_difference=delta, left_to_right=directed_distance(ap, target),
                           right_to_left=directed_distance(bp, source))
                row['matches'] = max(delta, row['left_to_right']['maximum'], row['right_to_left']['maximum']) <= tolerance
        if not row['matches']:
            differences.append({'element': name, 'reason': row.get('reason', 'sampled shape exceeds tolerance')})
        rows.append(row)
    maximum = max((max(row.get('bounds_difference', 0), row.get('left_to_right', {}).get('maximum', 0),
                       row.get('right_to_left', {}).get('maximum', 0)) for row in rows), default=0)
    return {'matches': all(row['matches'] for row in rows), 'match_scope': 'bounded sampled shape only',
            'comparison_mode': 'shape', 'group_attribute': group_attribute, 'elements': rows,
            'topology_changed': topology(left) != topology(right), 'schema_changed': schema(left) != schema(right),
            'attribute_values_compared': False, 'max_numeric_difference': maximum,
            'sampling_limit': 'Finite samples may miss small features; no attribute or render equivalence claim.'}, differences
