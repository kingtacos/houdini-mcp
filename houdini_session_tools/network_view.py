"""Network graph pictures drawn from data (T54): nodes, wires, boxes, dots and notes, no screen capture.

layout(ops, path) runs inside Houdini (read-only: positions, sizes, colours, flags, wiring; no
cooks). render(data, ...) runs on the Mac with Pillow and writes a PNG: names stay readable at
any zoom, nothing on the artist's screen moves, and only a few kilobytes cross the link. Input 0
wires are blue, other inputs amber; a cyan outline marks the display flag, red marks errors,
yellow fill marks bypass.
"""
import math

MAX_ITEMS = 5000


def layout(ops, path):
    hou = ops.hou
    net = ops.node(path)
    if not net.isNetwork():
        raise ValueError('path must refer to a network')
    children = net.children()
    if len(children) > MAX_ITEMS:
        raise ValueError('%s has %d nodes; view_network draws at most %d' % (path, len(children), MAX_ITEMS))
    # A network editor already showing this network gives Houdini's exact connector positions;
    # nothing is changed on it.
    editor = None
    try:
        editor = next((p for p in hou.ui.paneTabs() if p.type() == hou.paneTabType.NetworkEditor and p.pwd() == net), None)
    except Exception:
        editor = None

    def colour(c):
        return [round(v, 3) for v in c.rgb()]

    def box_name(item):
        box = item.parentNetworkBox()
        return (box.comment() or box.name()) if box else None

    def vec(v):
        return [round(v[0], 4), round(v[1], 4)]

    nodes, wires = [], []
    for n in children:
        p = n.position()
        flags = []
        for flag, method in (('display', 'isDisplayFlagSet'), ('render', 'isRenderFlagSet'),
                             ('bypass', 'isBypassed'), ('template', 'isTemplateFlagSet'), ('lock', 'isHardLocked')):
            try:
                if getattr(n, method)():
                    flags.append(flag)
            except (AttributeError, hou.OperationFailed):
                pass
        try:
            errors = bool(n.errors())
        except hou.OperationFailed:
            errors = False
        try:
            shape = n.userData('nodeshape') or n.type().defaultShape()
        except (AttributeError, hou.OperationFailed):
            shape = 'rect'
        try:
            timedep = bool(n.isTimeDependent())
        except (AttributeError, hou.OperationFailed):
            timedep = False
        row = {'name': n.name(), 'type': n.type().name(), 'label': n.type().description(), 'x': p[0], 'y': p[1],
               'shape': shape, 'color': colour(n.color()), 'flags': flags, 'box': box_name(n), 'errors': errors,
               'timedep': timedep, 'inputs': len(n.inputNames()) if hasattr(n, 'inputNames') else 1,
               'comment': n.comment()[:200] if n.isGenericFlagSet(hou.nodeFlag.DisplayComment) else ''}
        if editor is not None:
            r = editor.itemRect(n)
            row['rect'] = vec(r.min()) + vec(r.max())
        nodes.append(row)
        # Like the editor, a switch's inputs it is not using are drawn dotted; other wires solid
        # (an uncooked node reports no used inputs at all, so only judge switches that use one).
        used = None
        if 'switch' in n.type().name():
            try:
                found = set(a.path() for a in n.inputAncestors(include_ref_inputs=True, only_used_inputs=True))
                direct = [c.inputNode() for c in n.inputConnections() if c.inputNode() is not None]
                if any(d.path() in found for d in direct):
                    used = found
            except (TypeError, hou.OperationFailed):
                used = None
        for c in n.inputConnections():
            source = c.inputItem()
            upstream = c.inputNode()
            wire = {'from': source.name(), 'to': n.name(), 'input': c.inputIndex(), 'inputs': row['inputs'],
                    'used': True if used is None or upstream is None else upstream.path() in used}
            if editor is not None:
                try:
                    wire.update(out_pos=vec(editor.itemOutputPos(source, c.inputItemOutputIndex())),
                                out_dir=vec(editor.itemOutputDir(source, c.inputItemOutputIndex())),
                                in_pos=vec(editor.itemInputPos(n, c.inputIndex())),
                                in_dir=vec(editor.itemInputDir(n, c.inputIndex())))
                except hou.OperationFailed:
                    pass
            wires.append(wire)
    dots = []
    for d in net.networkDots():
        p = d.position()
        dots.append({'name': d.name(), 'x': p[0], 'y': p[1], 'box': box_name(d)})
        if d.inputItem() is not None:
            wire = {'from': d.inputItem().name(), 'to': d.name(), 'input': 0, 'inputs': 1, 'used': True}
            if editor is not None:
                try:
                    wire.update(out_pos=vec(editor.itemOutputPos(d.inputItem(), d.inputItemOutputIndex())),
                                out_dir=vec(editor.itemOutputDir(d.inputItem(), d.inputItemOutputIndex())),
                                in_pos=vec(p), in_dir=[0, 0])
                except hou.OperationFailed:
                    pass
            wires.append(wire)
    boxes = [{'label': b.comment() or b.name(), 'name': b.name(), 'x': b.position()[0], 'y': b.position()[1],
              'w': b.size()[0], 'h': b.size()[1], 'color': colour(b.color()), 'minimized': b.isMinimized()}
             for b in net.networkBoxes()]
    notes = [{'text': s.text()[:500], 'x': s.position()[0], 'y': s.position()[1], 'w': s.size()[0], 'h': s.size()[1]}
             for s in net.stickyNotes()]
    return {'path': net.path(), 'wirestyle': net.userData('wirestyle') or 'straight', 'exact': editor is not None,
            'houdini': hou.applicationVersionString(), 'nodes': nodes, 'wires': wires, 'dots': dots,
            'boxes': boxes, 'notes': notes}


def _region(data, region, focus):
    items = [(n['x'], n['y'] - 0.1, n['x'] + 1.0, n['y'] + 0.4) for n in data['nodes']]
    items += [(d['x'] - 0.1, d['y'] - 0.1, d['x'] + 0.1, d['y'] + 0.1) for d in data['dots']]
    items += [(b['x'], b['y'], b['x'] + b['w'], b['y'] + b['h'] + BOX_BAND) for b in data['boxes']]
    if region:
        x0, y0, x1, y1 = region
        return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)
    if focus:
        names = [focus] if isinstance(focus, str) else list(focus)
        chosen = [(b['x'], b['y'], b['x'] + b['w'], b['y'] + b['h'] + BOX_BAND) for b in data['boxes']
                  if b['label'] in names or b['name'] in names]
        chosen += [(n['x'], n['y'] - 0.1, n['x'] + 1.0, n['y'] + 0.4) for n in data['nodes'] if n['name'] in names]
        if not chosen:
            raise ValueError('focus matched no box label, box name or node: %s' % ', '.join(names))
        items = chosen
    if not items:
        return -5, -5, 5, 5
    return (min(i[0] for i in items) - 1, min(i[1] for i in items) - 1,
            max(i[2] for i in items) + 6, max(i[3] for i in items) + 1)


THEME = {   # Houdini 21 config/NodeGraphDark.inc
    'background': (48, 48, 48), 'name': (204, 204, 204), 'type': (102, 102, 102), 'comment': (0x6D, 0xB4, 0xBD),
    'box_text': (255, 255, 255), 'wire': (0x5F, 0x91, 0xCC), 'wire_unused': (102, 102, 102),
    'display': (0x30, 0x8D, 0xFF), 'render': (0xA7, 0x79, 0xFF), 'template': (0xDD, 0x7D, 0xD7),
    'bypass': (0xE7, 0xCD, 0x2F), 'lock': (0xFF, 0x33, 0x00), 'error': (0xCE, 0x5E, 0x5E),
    'connector': (179, 179, 179), 'timedep': (0x9B, 0xD8, 0x6E)}
# Sizes in network units, measured on Houdini 21's network editor (a node is 1 unit wide).
CONNECTOR_R, WIRE_W, CORNER_R, STRAIGHT_DX, ROUTE_DY = 0.04, 0.012, 0.2, 0.3, 1.2
NAME_SIZE, TYPE_SIZE, BOX_SIZE, BOX_BAND = 0.21, 0.16, 0.19, 0.3
_SHAPES = {}


def houdini_resources(version=None):
    """The local Houdini install's resources folder ($HFS/houdini), for shapes and fonts; the
    scene's own version when installed."""
    import glob, os
    roots = [os.path.join(os.environ['HFS'], 'houdini')] if os.environ.get('HFS') else []
    found = sorted(glob.glob('/Applications/Houdini/Houdini*/Frameworks/Houdini.framework/Versions/Current/'
                             'Resources/houdini'), reverse=True)
    if version:
        found.sort(key=lambda r: ('Houdini' + version) not in r)
    roots += found + sorted(glob.glob('/opt/hfs*/houdini'), reverse=True)
    return next((r for r in roots if os.path.isdir(os.path.join(r, 'config', 'NodeShapes'))), None)


def node_shape(name, version=None):
    """Houdini's node shape (config/NodeShapes/<name>.json): outline, flag regions, connectors."""
    if name in _SHAPES:
        return _SHAPES[name]
    import json, os
    root = houdini_resources(version)
    shape = None
    for candidate in (name, 'rect'):
        path = os.path.join(root, 'config', 'NodeShapes', candidate + '.json') if root and candidate else ''
        if path and os.path.exists(path):
            with open(path) as handle:
                shape = json.load(handle)
            break
    if shape is None:   # no Houdini install here: a plain rounded rectangle
        shape = {'outline': [[0, 0.04], [0, 0.26], [0.04, 0.3], [0.96, 0.3], [1, 0.26], [1, 0.04], [0.96, 0], [0.04, 0]],
                 'flags': {}, 'inputs': [[0.5, 0.385, 90]], 'outputs': [[0.5, -0.085, 270]]}
    _SHAPES[name] = shape
    return shape


def _connector(slots, index, count):
    """Where Houdini puts connector `index` of `count`: along the shape's slot list at
    (index + 0.5) * (slots - 1) / count, interpolated (matches the editor's positions)."""
    if not slots:
        return 0.5, 0.0
    count = max(1, count)
    f = (index + 0.5) * (len(slots) - 1) / float(count)
    a = int(math.floor(f)); b = min(a + 1, len(slots) - 1); t = f - a
    return slots[a][0] + (slots[b][0] - slots[a][0]) * t, slots[a][1] + (slots[b][1] - slots[a][1]) * t


def _wire_path(ox, oy, ix, iy, style):
    """A wire in network units as Houdini draws it. Straight style (the default): a straight
    line when the ends nearly line up, else down from the output, a rounded corner into a
    horizontal run halfway between, another into the input; wires spanning more than about a
    row (ROUTE_DY) stay straight. Rounded style: a smooth curve."""
    dx, dy = ix - ox, oy - iy
    if style == 'rounded':
        bend = max(0.3, abs(dy) * 0.5)
        return [((1 - u) ** 3 * ox + 3 * (1 - u) ** 2 * u * ox + 3 * (1 - u) * u ** 2 * ix + u ** 3 * ix,
                 (1 - u) ** 3 * oy + 3 * (1 - u) ** 2 * u * (oy - bend) + 3 * (1 - u) * u ** 2 * (iy + bend) + u ** 3 * iy)
                for u in (k / 24.0 for k in range(25))]
    if dy <= 0.05 or abs(dx) <= STRAIGHT_DX or dy > ROUTE_DY:
        return [(ox, oy), (ix, iy)]
    r = min(CORNER_R, dy / 2.0, abs(dx) / 2.0)
    ym = (oy + iy) / 2.0
    sg = 1 if dx > 0 else -1
    pts = [(ox, oy), (ox, ym + r)]
    c1 = (ox + sg * r, ym + r)
    a0, a1 = (math.pi, 1.5 * math.pi) if sg > 0 else (0.0, -0.5 * math.pi)
    pts += [(c1[0] + r * math.cos(a0 + (a1 - a0) * k / 8.0), c1[1] + r * math.sin(a0 + (a1 - a0) * k / 8.0)) for k in range(9)]
    c2 = (ix - sg * r, ym - r)
    a0, a1 = (0.5 * math.pi, 0.0) if sg > 0 else (0.5 * math.pi, math.pi)
    pts += [(c2[0] + r * math.cos(a0 + (a1 - a0) * k / 8.0), c2[1] + r * math.sin(a0 + (a1 - a0) * k / 8.0)) for k in range(9)]
    pts.append((ix, iy))
    return pts


def _dashed(draw, points, fill, width, on, off):
    carry, drawing = 0.0, True
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        length = math.hypot(bx - ax, by - ay)
        at = 0.0
        while at < length:
            step = min((on if drawing else off) - carry, length - at)
            if drawing and step > 0:
                t0, t1 = at / length, (at + step) / length
                draw.line([(ax + (bx - ax) * t0, ay + (by - ay) * t0), (ax + (bx - ax) * t1, ay + (by - ay) * t1)],
                          fill=fill, width=width)
            at += step; carry += step
            if carry >= (on if drawing else off) - 1e-9:
                carry, drawing = 0.0, not drawing


def render(data, output, region=None, focus=None, width=2000, font_path=None, simple=False):
    """Draw `data` (from layout) into a PNG at `output` the way Houdini 21's network editor
    does: its node shapes, flag regions, connectors, wire routing, theme colours and font.
    simple=True keeps the wiring identical and draws only what layout work needs: plain node
    boxes with names, box outlines with labels, dots and wires."""
    import os
    from PIL import Image, ImageDraw, ImageFont
    version = (data.get('houdini') or '').rsplit('.', 1)[0] or None
    x0, y0, x1, y1 = _region(data, region, focus)
    width = int(min(max(width, 400), 6000))
    U = width / max(x1 - x0, 1e-6)
    height = int(min(max((y1 - y0) * U, 200), 12000))
    if (y1 - y0) * U > height:
        U = height / (y1 - y0)
        width = int(min(max((x1 - x0) * U, 400), 6000))
    X = lambda x: (x - x0) * U
    Y = lambda y: (y1 - y) * U
    root = houdini_resources(version)

    def load(names, size):
        for candidate in names:
            try:
                return ImageFont.truetype(candidate, max(6, int(size)))
            except (OSError, TypeError):
                continue
        return ImageFont.load_default()
    regular = ([font_path] if font_path else []) + ([os.path.join(root, 'fonts', 'SourceSansPro-Regular.ttf')] if root else []) + \
        ['/System/Library/Fonts/Helvetica.ttc', '/usr/share/fonts/dejavu/DejaVuSans.ttf']
    semibold = ([os.path.join(root, 'fonts', 'SourceSansPro-Semibold.ttf')] if root else []) + regular
    name_font, type_font, box_font = load(regular, NAME_SIZE * U), load(regular, TYPE_SIZE * U), load(semibold, BOX_SIZE * U)
    image = Image.new('RGB', (width, height), THEME['background'])
    draw = ImageDraw.Draw(image, 'RGBA')
    rgb = lambda c, k=1.0, a=255: tuple(int(255 * min(1.0, v * k)) for v in c) + (a,)

    for b in data['boxes']:
        rect = [X(b['x']), Y(b['y'] + b['h']), X(b['x'] + b['w']), Y(b['y'])]
        if simple:
            draw.rectangle(rect, outline=rgb(b['color'], 1.5), width=max(1, int(0.02 * U)))
            draw.text((rect[0] + 0.1 * U, rect[1] - 0.05 * U), b['label'], fill=rgb(b['color'], 1.7), font=box_font, anchor='lb')
            continue
        draw.rectangle(rect, fill=rgb(b['color'], 1.0, 105))
        top = rect[1] - BOX_BAND * U       # the title band sits above the box's rectangle
        draw.rectangle([rect[0], top, rect[2], rect[1]], fill=rgb(b['color'], 0.95, 235))
        draw.text((rect[0] + 0.1 * U, (top + rect[1]) / 2), '— ' + b['label'], fill=THEME['box_text'],
                  font=box_font, anchor='lm')

    nodes = {n['name']: n for n in data['nodes']}
    dots = {d['name']: d for d in data['dots']}
    style = data.get('wirestyle', 'straight')

    def output_point(name):
        if name in dots:
            return dots[name]['x'], dots[name]['y']
        n = nodes[name]
        ox, oy = _connector(node_shape(n['shape'], version).get('outputs'), 0, 1)
        return n['x'] + ox, n['y'] + oy

    def input_point(name, index, count):
        if name in dots:
            return dots[name]['x'], dots[name]['y']
        n = nodes[name]
        ix, iy = _connector(node_shape(n['shape'], version).get('inputs'), index, min(count, 12))
        return n['x'] + ix, n['y'] + iy

    line = max(1, int(round(WIRE_W * U)))
    for w in data['wires']:
        if (w['from'] not in nodes and w['from'] not in dots) or (w['to'] not in nodes and w['to'] not in dots):
            continue
        ox, oy = w['out_pos'] if 'out_pos' in w else output_point(w['from'])
        ix, iy = w['in_pos'] if 'in_pos' in w else input_point(w['to'], w['input'], w['inputs'])
        points = [(X(px), Y(py)) for px, py in _wire_path(ox, oy, ix, iy, style)]
        if w.get('used', True):
            draw.line(points, fill=THEME['wire'] + (255,), width=line, joint='curve')
        else:
            _dashed(draw, points, THEME['wire_unused'] + (255,), line, 0.025 * U, 0.035 * U)

    for d in data['dots']:
        r = CONNECTOR_R * 1.4 * U
        draw.ellipse([X(d['x']) - r, Y(d['y']) - r, X(d['x']) + r, Y(d['y']) + r], fill=THEME['connector'])

    for n in data['nodes']:
        if simple:
            rect = [X(n['x']), Y(n['y'] + 0.3), X(n['x'] + 1.0), Y(n['y'])]
            draw.rectangle(rect, fill=(150, 150, 150), outline=THEME['error'] if n.get('errors') else (90, 90, 90))
            draw.text((X(n['x'] + 1.1), Y(n['y'] + 0.15)), n['name'], fill=THEME['name'], font=name_font, anchor='lm')
            continue
        shape = node_shape(n['shape'], version)
        place = lambda px, py: (X(n['x'] + px), Y(n['y'] + py))
        body = rgb(n['color']) if max(n['color']) > 0 else (136, 136, 136, 255)
        draw.polygon([place(px, py) for px, py in shape['outline']], fill=body, outline=(25, 25, 25, 140))
        on = {'0': 'bypass' in n['flags'], '1': 'lock' in n['flags'], '2': 'template' in n['flags'],
              '3': 'display' in n['flags'] or 'render' in n['flags']}
        colour = {'0': THEME['bypass'], '1': THEME['lock'], '2': THEME['template'],
                  '3': THEME['display'] if 'display' in n['flags'] else THEME['render']}
        for key, region in shape.get('flags', {}).items():
            fill = colour.get(key, THEME['display']) + (255,) if on.get(key) else tuple(int(v * 0.95) for v in body[:3]) + (255,)
            draw.polygon([place(px, py) for px, py in region['outline']], fill=fill)
            if region.get('edge'):
                draw.line([place(px, py) for px, py in region['edge']], fill=(70, 70, 70, 200), width=max(1, line // 2))
        r = CONNECTOR_R * U
        for k in range(min(n.get('inputs', 1), 12)):
            cx, cy = place(*_connector(shape.get('inputs'), k, min(n.get('inputs', 1), 12)))
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=THEME['connector'])
        if shape.get('outputs'):
            cx, cy = place(*_connector(shape.get('outputs'), 0, 1))
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=THEME['connector'])
        right = max(px for px, _ in shape['outline'])
        lx = X(n['x'] + right + 0.1)
        draw.text((lx, Y(n['y'] + 0.15)), n['name'], fill=THEME['name'], font=name_font, anchor='lm')
        draw.text((lx, Y(n['y'] + 0.3)), n.get('label', ''), fill=THEME['type'], font=type_font, anchor='lb')
        badge_y = Y(n['y'] - 0.1)
        if n.get('timedep'):
            br = 0.055 * U
            bx = lx + 0.1 * U
            draw.ellipse([bx - br, badge_y - br, bx + br, badge_y + br], fill=THEME['timedep'], outline=(30, 30, 30))
            draw.line([(bx, badge_y), (bx, badge_y - br * 0.6)], fill=(30, 30, 30), width=max(1, line // 2))
            draw.line([(bx, badge_y), (bx + br * 0.5, badge_y)], fill=(30, 30, 30), width=max(1, line // 2))
        if n.get('errors'):
            br = 0.055 * U
            bx = lx + (0.25 if n.get('timedep') else 0.1) * U
            draw.ellipse([bx - br, badge_y - br, bx + br, badge_y + br], fill=THEME['error'])
        if n.get('comment'):
            draw.text((lx, Y(n['y'] - 0.22)), n['comment'][:80], fill=THEME['comment'], font=type_font, anchor='lt')

    for s in ([] if simple else data['notes']):
        draw.rectangle([X(s['x']), Y(s['y'] + s['h']), X(s['x'] + s['w']), Y(s['y'])], fill=(232, 216, 112, 220))
        draw.text((X(s['x']) + 4, Y(s['y'] + s['h']) + 4), s['text'][:300], fill=(30, 30, 30), font=type_font)
    image.save(output)
    return {'path': str(output), 'width': image.width, 'height': image.height,
            'region': [round(v, 2) for v in (x0, y0, x1, y1)], 'nodes': len(data['nodes']), 'wires': len(data['wires']),
            'boxes': len(data['boxes']), 'dots': len(data['dots']), 'exact_wires': bool(data.get('exact')),
            'shapes_from': root or 'built-in', 'simple': bool(simple)}
