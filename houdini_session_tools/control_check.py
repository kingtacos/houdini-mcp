"""Static review of a node's parameter interface: problems an artist would see or trip over.

Nothing cooks. Severity: error (broken: conditions naming missing controls, callbacks calling
missing module functions, menu defaults out of range), warning (empty folders, lone tabs,
duplicate or unfinished labels, hidden controls nothing uses, buttons without callbacks),
info (defaults outside the slider range, deep nesting, controls outside every folder).
"""
import re

CONDITION_NAME = re.compile(r'([A-Za-z_][\w#]*)\s*(?:==|!=|<=|>=|=~|<|>)')
MODULE_CALL = re.compile(r'(?:hou\.phm\(\)|hdaModule\(\))\.(\w+)')


def _is_folder(hou, template):
    return template.type() == hou.parmTemplateType.Folder


def _is_multiparm(template):
    return 'Multiparm' in template.folderType().name()


def _template_names(hou, templates):
    names = set()
    for template in templates:
        names.add(template.name())
        if template.type() == hou.parmTemplateType.Folder:
            names |= _template_names(hou, template.parmTemplates())
    return names


def _keep(hou, templates, wanted):
    """Templates whose names satisfy wanted(), inside clones of the folders that hold them.
    Authored empty folders are kept: native folders always hold something."""
    kept = []
    for template in templates:
        is_folder = template.type() == hou.parmTemplateType.Folder
        if is_folder and 'Multiparm' not in template.folderType().name():
            children = _keep(hou, template.parmTemplates(), wanted)
            if children or not template.parmTemplates():
                clone = template.clone()
                clone.setParmTemplates(children)
                kept.append(clone)
        elif wanted(template.name()):
            kept.append(template)
    return tuple(kept)


def interface(hou, node):
    """(templates, kind) for the rig's own interface. kind: 'spare' (a node's spare controls
    with their folders), 'asset' (a non-SideFX asset definition, without the parameters its
    base node type already has) or 'native'."""
    group = node.parmTemplateGroup()
    definition = node.type().definition()
    if definition is not None:
        library = definition.libraryFilePath() or ''
        if library.startswith(hou.text.expandString('$HFS')):
            return group.entries(), 'native'
        # An object-level asset carries the object's own transform/look-at parameters, hidden or
        # not; they are Houdini's, not the rig's. Use the category's subnet as the base type.
        base = node.type().category().nodeTypes().get('subnet')
        native = _template_names(hou, base.parmTemplates()) if base is not None else set()
        if not native:
            return group.entries(), 'asset'
        return _keep(hou, group.entries(), lambda name: name not in native), 'asset'
    spare = {parm.tuple().name() for parm in node.spareParms()}
    vop_network = node.childTypeCategory() == hou.vopNodeTypeCategory() if node.isNetwork() else False
    if not spare or vop_network:
        # VOP networks generate their own spare bindings; treat them like native nodes.
        return group.entries(), 'native'
    return _keep(hou, group.entries(), lambda name: name in spare), 'spare'


def _walk(hou, templates, path, depth, rows):
    for template in templates:
        rows.append((template, path, depth))
        if _is_folder(hou, template):
            _walk(hou, template.parmTemplates(), path + (template.label(),), depth + 1, rows)


def _names(hou, rows):
    names = set()
    for template, _, _ in rows:
        names.add(template.name())
        if template.numComponents() > 1 and not _is_folder(hou, template):
            names.update(template.name() + suffix for suffix in ('x', 'y', 'z', 'w', 'r', 'g', 'b', '1', '2', '3', '4'))
    return names


PIPELINE_TABS = ()
CONVERTER_TABS = ()  # optional pipeline-owned tabs registered by extensions


def _pipeline_tabs():
    from . import extensions
    ext_pipeline, _ = extensions.control_check_tabs()
    return tuple(dict.fromkeys((*PIPELINE_TABS, *ext_pipeline)))


def _converter_tabs():
    from . import extensions
    _, ext_converter = extensions.control_check_tabs()
    return tuple(dict.fromkeys((*CONVERTER_TABS, *ext_converter)))


def is_converter_tab(hou, template):
    return template.type() == hou.parmTemplateType.Folder and template.label().strip().casefold() in _converter_tabs()


def without_converter_tabs(hou, entries):
    return tuple(t for t in entries if not is_converter_tab(hou, t))


def tab_splits(hou, templates, folder=()):
    """Places where consecutive tab folders fall into separate tab strips.

    Houdini starts a new strip after any non-tab template, visible or hidden, and after a
    tab marked endsTabGroup. Yields (left, right, folder, hidden_names, explicit_break)."""
    previous, between = None, []
    for template in templates:
        is_folder = template.type() == hou.parmTemplateType.Folder
        if is_folder and template.folderType() == hou.folderType.Tabs:
            if previous is not None and (between or previous.endsTabGroup()):
                if all(t.isHidden() for t in between):
                    yield previous, template, folder, [t.name() for t in between], previous.endsTabGroup()
            previous, between = template, []
        elif previous is not None:
            between.append(template)
        if is_folder and 'Multiparm' not in template.folderType().name():
            yield from tab_splits(hou, template.parmTemplates(), folder + (template.label(),))


def check(operations, path):
    hou = operations.hou
    node = operations.node(path)
    entries, kind_of_interface = interface(hou, node)
    # Converter-owned pipeline tabs follow the pipeline implementation: only their tab row
    # (checked below on the full interface) is the rig's concern.
    pipeline_tabs = [t.label() for t in entries if is_converter_tab(hou, t)]
    entries = without_converter_tabs(hou, entries)
    own = kind_of_interface != 'native'
    rows = []
    _walk(hou, entries, (), 0, rows)
    names = _names(hou, rows)
    module = None
    try:
        module = node.hdaModule() if node.type().definition() is not None else None
    except Exception:
        module = None
    from .rig_state import snippet_reads
    vex_reads = {name for (target, name) in snippet_reads(hou, node) if target == node.path()}
    issues = []

    def add(severity, kind, template, folder, detail=''):
        issues.append({'severity': severity, 'kind': kind, 'control': template.name(),
                       'label': template.label(), 'folder': '/'.join(folder), 'detail': detail})

    # Sibling-level checks: lone tabs and duplicate labels.
    full_tabs = {}

    def count_tabs(templates):
        tabs = [t for t in templates if _is_folder(hou, t) and t.folderType() == hou.folderType.Tabs]
        for t in tabs:
            full_tabs[t.name()] = len(tabs)
        for t in templates:
            if _is_folder(hou, t):
                count_tabs(t.parmTemplates())
    count_tabs(node.parmTemplateGroup().entries())

    def siblings(templates, folder):
        tabs = [t for t in templates if _is_folder(hou, t) and t.folderType() == hou.folderType.Tabs]
        if len(tabs) == 1 and full_tabs.get(tabs[0].name(), 1) == 1:
            add('warning', 'single tab', tabs[0], folder, 'a lone tab; use a simple or collapsible folder')
        seen = {}
        joined = False
        for template in templates:
            previous_joined, joined = joined, bool(getattr(template, 'joinsWithNext', lambda: False)())
            if template.isHidden() or template.isLabelHidden() or previous_joined or template.conditionals() \
                    or template.type() in (hou.parmTemplateType.Separator, hou.parmTemplateType.Label):
                continue  # toggle+field pairs and hide-when alternatives legitimately share labels
            label = template.label().strip()
            if label and label in seen:
                add('warning', 'duplicate label', template, folder, 'same label as ' + seen[label])
            seen.setdefault(label, template.name())
        for template in templates:
            if _is_folder(hou, template) and not _is_multiparm(template):
                siblings(template.parmTemplates(), folder + (template.label(),))
    siblings(entries, ())

    # Tab strips split by hidden controls or a tab-group break look like a layout bug: the
    # artist sees two rows of tabs with nothing between them.
    for left, right, folder, hidden, explicit in tab_splits(hou, node.parmTemplateGroup().entries()):
        labels = {left.label().strip().casefold(), right.label().strip().casefold()}
        p_tabs = _pipeline_tabs()
        pipeline = bool(p_tabs) and labels <= set(p_tabs)
        if hidden:
            detail = 'separate tab rows: %s | %s, split by hidden %s' % (left.label(), right.label(), ', '.join(hidden[:4]))
        else:
            detail = 'separate tab rows: %s | %s, split by an explicit tab-group break' % (left.label(), right.label())
        if pipeline:
            detail += '; the pipeline expects %s in one row' % ', '.join(p_tabs)
        if hidden or pipeline:
            add('warning', 'tab row split', right, folder, detail)
        elif explicit:
            add('info', 'tab row split', right, folder, detail)

    loose = 0
    has_folders = any(_is_folder(hou, t) for t in entries)
    for template, folder, depth in rows:
        kind = template.type()
        if _is_folder(hou, template):
            if not template.parmTemplates() and not _is_multiparm(template):
                add('warning', 'empty folder', template, folder)
            if depth >= 3:
                add('info', 'deep nesting', template, folder, 'folder %d levels deep' % (depth + 1))
            continue
        if kind in (hou.parmTemplateType.Separator, hou.parmTemplateType.Label):
            continue
        if depth == 0 and has_folders and not template.isHidden():
            loose += 1
        label = template.label().strip()
        if not template.isHidden() and not template.isLabelHidden() and (
                not label or '_' in label or (label == template.name() and label.islower() and len(label) > 3)):
            add('warning', 'unfinished label', template, folder, 'label %r' % label)
        for condition_type, condition in template.conditionals().items():
            for name in CONDITION_NAME.findall(condition):
                if name not in names:
                    add('error', 'condition names a missing control', template, folder,
                        '%s: %s' % (str(condition_type).split('.')[-1], name))
        callback = template.scriptCallback() if hasattr(template, 'scriptCallback') else ''
        if own and kind == hou.parmTemplateType.Button and not callback:
            add('warning', 'button without callback', template, folder)
        for function in MODULE_CALL.findall(callback or ''):
            if module is None or not hasattr(module, function):
                add('error', 'callback calls a missing module function', template, folder, function)
        if kind == hou.parmTemplateType.Menu:
            items = template.menuItems()
            if items and not 0 <= template.defaultValue() < len(items):
                add('error', 'menu default out of range', template, folder)
        if kind in (hou.parmTemplateType.Float, hou.parmTemplateType.Int) and '#' not in template.name():
            low, high = template.minValue(), template.maxValue()
            if any(value < low or value > high for value in template.defaultValue()):
                add('info', 'default outside slider range', template, folder,
                    '%s not in [%s, %s]' % (list(template.defaultValue()), low, high))
        if own and template.isHidden() and '#' not in template.name():
            parm = node.parm(template.name()) or (node.parmTuple(template.name()) or [None])[0]
            if parm is not None and not parm.parmsReferencingThis() and not parm.keyframes() \
                    and template.name() not in vex_reads:
                add('warning', 'hidden and unused', template, folder,
                    'no expression, reference or wrangle ch() read uses it')
    if loose:
        issues.append({'severity': 'info', 'kind': 'controls outside folders', 'control': '', 'label': '',
                       'folder': '', 'detail': '%d visible controls sit outside every folder' % loose})
    order = {'error': 0, 'warning': 1, 'info': 2}
    if not own:
        # A SideFX node's interface is not the rig's to fix; report only what is broken.
        issues = [issue for issue in issues if issue['severity'] == 'error']
    issues.sort(key=lambda issue: order[issue['severity']])
    counts = {level: sum(1 for issue in issues if issue['severity'] == level) for level in order}
    return {'path': node.path(), 'interface': kind_of_interface, 'pipeline_tabs': pipeline_tabs, 'controls': sum(1 for t, _, _ in rows if not _is_folder(hou, t)),
            'counts': counts, 'issues': issues[:80]}
