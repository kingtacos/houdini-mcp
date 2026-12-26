"""Opt-in attribute summaries, with bounded value and direction distributions."""
import collections
import math

UNIQUE_LIMIT = 4096


class Distribution:
    def __init__(self):
        self.counts = collections.Counter()
        self.truncated = False

    def add(self, value):
        if value in self.counts or len(self.counts) < UNIQUE_LIMIT:
            self.counts[value] += 1
        else:
            self.truncated = True

    def summary(self):
        return {"unique_count": len(self.counts), "unique_count_is_lower_bound": self.truncated,
                "most_common": [{"value": value, "count": count}
                                for value, count in self.counts.most_common(5)],
                "distribution_truncated": self.truncated}


def summarize_values(values, size, numeric):
    """Numeric extrema ignore nonfinite components; counts always cover every element."""
    distribution, directions = Distribution(), Distribution()
    count = zeros = nonfinite = direction_count = 0
    minimum, maximum = [None] * size, [None] * size
    norm_min = norm_max = None
    for value in values:
        components = tuple(value) if size > 1 else (value,)
        count += 1
        if not numeric:
            distribution.add(components if size > 1 else value)
            continue
        finite = all(math.isfinite(component) for component in components)
        nonfinite += int(not finite)
        zeros += int(all(component == 0 for component in components))
        canonical = tuple(component if math.isfinite(component) else str(component) for component in components)
        distribution.add(canonical if size > 1 else canonical[0])
        for index, component in enumerate(components):
            if math.isfinite(component):
                minimum[index] = component if minimum[index] is None else min(minimum[index], component)
                maximum[index] = component if maximum[index] is None else max(maximum[index], component)
        if size > 1 and finite:
            norm = math.hypot(*components)
            norm_min = norm if norm_min is None else min(norm_min, norm)
            norm_max = norm if norm_max is None else max(norm_max, norm)
            if size == 3 and norm > 0:
                directions.add(tuple(round(component / norm, 6) for component in components))
                direction_count += 1
    result = {"count": count, **distribution.summary()}
    if numeric:
        result.update(min=minimum[0] if size == 1 else minimum,
                      max=maximum[0] if size == 1 else maximum,
                      zero_count=zeros, nonfinite_count=nonfinite)
        if size > 1:
            result['magnitude'] = {'min': norm_min, 'max': norm_max}
        if size == 3:
            result['directions'] = {'count': direction_count, 'precision_decimals': 6, **directions.summary()}
    return result


def validate_selectors(selectors):
    if selectors is None:
        return
    if not isinstance(selectors, list) or len(selectors) > 32:
        raise ValueError('statistics must be a list of at most 32 attribute selectors')
    for selector in selectors:
        if not isinstance(selector, str) or not selector or selector.count(':') > 1:
            raise ValueError('Use attribute names or class:name selectors for statistics')
        if ':' in selector:
            kind, name = selector.split(':')
            if kind not in ('point', 'vertex', 'primitive', 'detail') or not name:
                raise ValueError('Unknown attribute class or empty attribute name: ' + selector)


def attribute_statistics(geometry, selectors):
    validate_selectors(selectors)
    rows, missing = [], []
    classes = [('point', 'point', geometry.findPointAttrib), ('vertex', 'vertex', geometry.findVertexAttrib),
               ('primitive', 'prim', geometry.findPrimAttrib), ('detail', 'global', geometry.findGlobalAttrib)]
    seen = set()
    for selector in selectors:
        selected_class, name = selector.split(':') if ':' in selector else (None, selector)
        found = False
        for kind, prefix, find in classes:
            if selected_class and selected_class != kind:
                continue
            attribute = find(name)
            if attribute is None:
                continue
            found = True
            if (kind, name) in seen:
                continue
            seen.add((kind, name))
            size, data_type = attribute.size(), attribute.dataType().name()
            row = {'class': kind, 'name': name, 'size': size, 'type': data_type}
            if attribute.isArrayType() or data_type not in ('Float', 'Int', 'String'):
                row['unsupported'] = 'Statistics support fixed-size float, integer and string attributes'
            else:
                if kind == 'detail':
                    values = [geometry.attribValue(attribute)]
                else:
                    flat = getattr(geometry, prefix + data_type + 'AttribValues')(name)
                    values = (tuple(flat[i:i + size]) for i in range(0, len(flat), size)) if size > 1 else iter(flat)
                row.update(summarize_values(values, size, data_type != 'String'))
            rows.append(row)
        if not found:
            missing.append(selector)
    return {'attributes': rows, 'missing': missing, 'unique_limit': UNIQUE_LIMIT}
