"""Generated, read-only summary of a rig: controls, what each control drives, structure.

Built from the live scene each time (never hand-edited, never stored in the asset). Control
links come from two sources: parameter references (expressions, channel references) and
ch()/chf()/chi()/chs()/chv()/chramp() reads in wrangle snippets, including sprintf
patterns such as sprintf("../../jet%d", row), which map to the multiparm field jet#.
Nothing cooks.
"""
import json
import re
from collections import Counter
from pathlib import Path

CH_READ = re.compile(r'\bch(?:f|i|s|v|p|u|3|4|ramp|2)?\s*\(\s*(?:sprintf\s*\(\s*)?"([^"]+)"')
CONTROL_LIMIT = 400


def snippet_code(parm):
    """Raw snippet text; a keyframed or expression-driven snippet yields its expression."""
    try:
        return parm.unexpandedString()
    except Exception:
        try:
            return parm.expression()
        except Exception:
            return ''


def snippet_reads(hou, root):
    """{(node_path, control_name): set(reading wrangle paths)} for snippets under root."""
    reads = {}
    for node in [root] + list(root.allSubChildren()):
        parm = node.parm('snippet')
        if parm is None:
            continue
        code = snippet_code(parm)
        if not code:
            continue
        for reference in CH_READ.findall(code):
            reference = re.sub(r'%\d*[ds]', '#', reference)
            location, _, name = reference.rpartition('/')
            target = node.node(location) if location else node
            if target is None or not name:
                continue
            reads.setdefault((target.path(), name), set()).add(node.path())
    return reads


def _relative(path, root):
    prefix = root.rstrip('/') + '/'
    return path[len(prefix):] if path.startswith(prefix) else path


def _value(parm):
    try:
        return {'expression': parm.expression()}
    except Exception:
        pass
    if parm.keyframes():
        return {'keys': len(parm.keyframes())}
    value = parm.eval()
    if isinstance(value, str):
        value = snippet_code(parm)
    elif isinstance(value, float):
        value = float('%.6g' % value)
    elif not isinstance(value, (int, bool)):
        value = str(value)
    return value


def summarize(operations, path, output_file=None):
    hou = operations.hou
    root = operations.node(path)
    reads = snippet_reads(hou, root)
    from .control_check import interface, is_converter_tab, without_converter_tabs
    controls = []
    folders = []

    def walk(templates, folder):
        for template in templates:
            if template.type() == hou.parmTemplateType.Folder:
                if 'Multiparm' in template.folderType().name():
                    count = root.parm(template.name())
                    row = {'folder': '/'.join(folder), 'name': template.name(), 'kind': 'multiparm',
                           'label': template.label(), 'instances': count.eval() if count else None,
                           'fields': [t.name() for t in template.parmTemplates()]}
                    field_drives = {}
                    for field in row['fields']:
                        readers = reads.get((root.path(), field), ())
                        if readers:
                            field_drives[field] = sorted(_relative(w, root.path()) for w in readers)[:8]
                    if field_drives:
                        row['field_drives'] = field_drives
                    controls.append(row)
                else:
                    kind = template.folderType().name()
                    row = {'folder': '/'.join(folder + (template.label(),)), 'name': template.name(),
                           'type': kind.lower()}
                    if kind == 'Collapsible':
                        # What the parameter pane shows: open by default (the saved group_default tag)
                        # and open on this node now (its folder parm; Houdini keeps it per node).
                        row['open_by_default'] = template.tags().get('group_default') == '1'
                        state_parm = root.parm(template.name())
                        if state_parm is not None:
                            row['open_now'] = bool(state_parm.eval())
                    folders.append(row)
                    walk(template.parmTemplates(), folder + (template.label(),))
                continue
            if template.type() in (hou.parmTemplateType.Separator, hou.parmTemplateType.Label):
                continue
            row = {'folder': '/'.join(folder), 'name': template.name(), 'label': template.label(),
                   'kind': template.type().name().lower()}
            if template.isHidden():
                row['hidden'] = True
            parm = root.parm(template.name()) or (root.parmTuple(template.name()) or [None])[0]
            if parm is not None:
                row['value'] = _value(parm)
                drives = {_relative(p.node().path(), root.path()) for p in parm.parmsReferencingThis()
                          if p.node() != root}
                drives |= {_relative(w, root.path()) for w in reads.get((root.path(), template.name()), ())}
            else:
                drives = {_relative(w, root.path()) for w in reads.get((root.path(), template.name()), ())}
            if drives:
                row['drives'] = sorted(drives)[:8] + (['…%d more' % (len(drives) - 8)] if len(drives) > 8 else [])
            controls.append(row)
    entries = interface(hou, root)[0]
    pipeline_tabs = [t.label() for t in entries if is_converter_tab(hou, t)]
    walk(without_converter_tabs(hou, entries), ())

    children = list(root.allSubChildren())
    flagged = []
    for node in root.children():
        for flag, method in (('display', 'isDisplayFlagSet'), ('render', 'isRenderFlagSet')):
            if hasattr(node, method) and getattr(node, method)():
                flagged.append({'flag': flag, 'node': node.name()})
    outputs = [_relative(n.path(), root.path()) for n in children
               if n.type().name() == 'output' or n.name().startswith('OUT')]
    try:
        boxes = [{'label': box.comment() or box.name(), 'nodes': len(box.nodes())} for box in root.networkBoxes()]
    except hou.OperationFailed:
        boxes = []  # not a network
    wrangles = [n for n in children if n.parm('snippet') is not None]
    state = {
        'generated_from': root.path(), 'type': root.type().name(),
        'definition': root.type().definition().libraryFilePath() if root.type().definition() else None,
        'controls': controls[:CONTROL_LIMIT], 'folders': folders, 'pipeline_tabs': pipeline_tabs,
        'controls_truncated': len(controls) > CONTROL_LIMIT,
        'nodes': len(children),
        'node_types': dict(Counter(n.type().name() for n in children).most_common(12)),
        'flags': flagged, 'outputs': outputs[:20], 'network_boxes': boxes,
        'wrangles': {'count': len(wrangles),
                     'lines': sum(snippet_code(n.parm('snippet')).count('\n') + 1 for n in wrangles)},
    }
    if output_file:
        target = Path(output_file).expanduser()
        if not target.is_absolute():
            raise ValueError('Use an absolute output path')
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.suffix == '.md':
            target.write_text(markdown(state))
        else:
            target.write_text(json.dumps(state, indent=1, sort_keys=True))
        state['written'] = str(target)
    return state


def markdown(state):
    lines = ['# Rig state: %s' % state['generated_from'], '',
             'Generated from the live scene; do not edit by hand.', '',
             '| Folder | Control | Label | Value | Drives |', '| --- | --- | --- | --- | --- |']
    for row in state['controls']:
        value = row.get('value', row.get('instances', ''))
        lines.append('| %s | %s | %s | %s | %s |' % (
            row['folder'], row['name'], row.get('label', ''), json.dumps(value) if value != '' else '',
            ', '.join(row.get('drives', []))))
    lines += ['', 'Nodes: %d; wrangles: %d (%d lines).' % (state['nodes'], state['wrangles']['count'],
                                                          state['wrangles']['lines'])]
    if state['network_boxes']:
        lines.append('Network boxes: ' + ', '.join('%s (%d)' % (b['label'], b['nodes']) for b in state['network_boxes']))
    if state['outputs']:
        lines.append('Outputs: ' + ', '.join(state['outputs']))
    return '\n'.join(lines) + '\n'
