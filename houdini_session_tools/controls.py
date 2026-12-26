"""Edit spare controls using visible folder paths, without rebuilding their values."""
import uuid


def folder_path(folder):
    if folder is None:
        return None
    path = [folder] if isinstance(folder, str) else folder
    if not isinstance(path, (list, tuple)) or any(not isinstance(label, str) or not label for label in path):
        raise ValueError('folder must be a label or a list of visible folder labels')
    return tuple(path)


FOLDER_STYLES = {'tabs': 'Tabs', 'simple': 'Simple', 'collapsible': 'Collapsible'}


def folder_type(hou, style):
    if style not in FOLDER_STYLES:
        raise ValueError('folder_style must be one of: ' + ', '.join(FOLDER_STYLES))
    return getattr(hou.folderType, FOLDER_STYLES[style])


def folder_indices(hou, group, path, create=False, style='tabs'):
    """Match direct children at each level; never guess between duplicate labels."""
    parent = ()
    for label in path:
        entries = group.entries() if not parent else group.entryAtIndices(parent).parmTemplates()
        matches = [index for index, template in enumerate(entries)
                   if template.type() == hou.parmTemplateType.Folder and template.label() == label
                   and not template.folderType().name().startswith('Multiparm')]
        if len(matches) > 1:
            raise ValueError('Ambiguous folder label: ' + '/'.join(path))
        if not matches:
            if not create:
                raise ValueError('Folder not found: ' + '/'.join(path))
            template = hou.FolderParmTemplate('session_controls_' + uuid.uuid4().hex[:8], label,
                                              folder_type=folder_type(hou, style))
            if parent:
                group.appendToFolder(parent, template)
            else:
                group.append(template)
            matches = [len(entries)]
        parent += (matches[0],)
    return parent


def append_at(hou, group, template, path, create, style='tabs'):
    indices = folder_indices(hou, group, path, create, style)
    if indices:
        group.appendToFolder(indices, template)
    else:
        group.append(template)


def menu_index(items, default):
    """Menu defaults are given as a token (preferred) or an index."""
    if isinstance(default, str):
        if default not in items:
            raise ValueError('Unknown menu token: ' + default)
        return items.index(default)
    index = int(default or 0)
    if not 0 <= index < len(items):
        raise ValueError('Menu default index out of range')
    return index


def control_template(hou, control, existing=None):
    name = control['name']
    kind = control.get('type')
    types = {'float', 'int', 'vector', 'color', 'toggle', 'string', 'menu'}
    if kind is not None and kind not in types:
        raise ValueError('Unsupported control type: ' + str(kind))
    if existing:
        expected = {'float': (hou.parmTemplateType.Float, 1), 'int': (hou.parmTemplateType.Int, 1),
                    'vector': (hou.parmTemplateType.Float, 3), 'color': (hou.parmTemplateType.Float, 3),
                    'toggle': (hou.parmTemplateType.Toggle, 1), 'string': (hou.parmTemplateType.String, 1),
                    'menu': (hou.parmTemplateType.Menu, 1)}
        if kind is not None and (existing.type(), existing.numComponents()) != expected[kind]:
            raise ValueError('Cannot change an existing control type or tuple size: ' + name)
        template = existing.clone()
        if 'label' in control:
            template.setLabel(control['label'])
        if control.get('menu_items') and template.type() == hou.parmTemplateType.Menu:
            items = list(control['menu_items'])
            labels = list(control.get('menu_labels') or items)
            if len(labels) != len(items):
                raise ValueError('menu_labels must match menu_items: ' + name)
            template.setMenuItems(items)
            template.setMenuLabels(labels)
    else:
        if kind is None:
            raise ValueError('New controls require a type: ' + name)
        label, default = control.get('label', name), control.get('default', 0)
        if kind == 'toggle':
            template = hou.ToggleParmTemplate(name, label, default_value=bool(default))
        elif kind == 'menu':
            items = list(control.get('menu_items') or [])
            if not items:
                raise ValueError('Menu controls require menu_items: ' + name)
            labels = list(control.get('menu_labels') or items)
            if len(labels) != len(items):
                raise ValueError('menu_labels must match menu_items: ' + name)
            template = hou.MenuParmTemplate(name, label, items, labels,
                                            default_value=menu_index(items, default))
        elif kind == 'string':
            template = hou.StringParmTemplate(name, label, 1, default_value=(str(default),))
        else:
            count = 3 if kind in ('vector', 'color') else 1
            values = tuple(default) if isinstance(default, (list, tuple)) else (default,) * count
            whole = kind == 'int'          # F88: the schema sends floats; IntParmTemplate takes only ints
            cls = hou.IntParmTemplate if whole else hou.FloatParmTemplate
            template = cls(name, label, count, default_value=tuple(_number(v, whole) for v in values),
                           min=_number(control.get('min', 0), whole), max=_number(control.get('max', 10), whole))
    if kind == 'color':
        # A native colour control: swatch look and r/g/b components (hou.parmLook has no Color;
        # live 2026-10-19 that AttributeError rolled back a whole edit).
        template.setLook(hou.parmLook.ColorSquare)
        if not existing:
            template.setNamingScheme(hou.parmNamingScheme.RGBA)
            if 'max' not in control:
                template.setMaxValue(1.0)
    for key, setter in [('help', template.setHelp), ('hidden', template.hide)]:
        if key in control:
            setter(control[key])
    kind_of = template.type()
    whole = None if kind_of not in (hou.parmTemplateType.Int, hou.parmTemplateType.Float) else \
        kind_of == hou.parmTemplateType.Int
    for key, method in [('min', 'setMinValue'), ('max', 'setMaxValue')]:
        if key in control and hasattr(template, method):
            getattr(template, method)(_number(control[key], whole))
    if existing and 'default' in control:
        default = control['default']
        if template.type() == hou.parmTemplateType.Toggle:
            template.setDefaultValue(bool(default))
        elif template.type() == hou.parmTemplateType.Menu:
            template.setDefaultValue(menu_index(list(template.menuItems()), default))
        else:
            values = tuple(default) if isinstance(default, (list, tuple)) else (default,) * template.numComponents()
            template.setDefaultValue(tuple(_number(v, whole) for v in values))
    return template


def _number(value, whole):
    """A control's value as its template takes it: ints for int templates (F88: the schema sends floats), floats
    for float templates, anything else unchanged (whole is None)."""
    if whole is None:
        return value
    return int(round(value)) if whole else float(value)


def multiparm_block(hou, group, name):
    block = group.find(name)
    if block is None or block.type() != hou.parmTemplateType.Folder \
            or 'Multiparm' not in block.folderType().name():
        raise ValueError('Multiparm block not found: ' + name)
    return block


def add_controls(hou, node, controls, folder=None, folder_style='tabs'):
    group, path = node.parmTemplateGroup(), folder_path(folder)
    names = [control['name'] for control in controls]
    if len(names) != len(set(names)):
        raise ValueError('Duplicate control names in one edit')
    folder_type(hou, folder_style)
    # Per-instance fields (F64): {'multiparm': block, 'after': field#} inserts into the block's
    # template, so existing instances keep their values and new fields start at their defaults.
    blocks, plain = {}, []
    for control in controls:
        if control.get('multiparm'):
            if '#' not in control['name']:
                raise ValueError('Multiparm fields need # in the name: ' + control['name'])
            blocks.setdefault(control['multiparm'], []).append(control)
        elif control.get('after'):
            raise ValueError('"after" needs "multiparm": ' + control['name'])
        else:
            plain.append(control)
    # Validate and construct every template before changing the live node.
    block_templates = {}
    for block_name, fields in blocks.items():
        block = multiparm_block(hou, group, block_name)
        require_own_block(node, block_name)
        templates = list(block.parmTemplates())
        for control in fields:
            index = next((i for i, t in enumerate(templates) if t.name() == control['name']), None)
            template = control_template(hou, control, templates[index] if index is not None else None)
            if index is not None:
                templates[index] = template
                continue
            after = control.get('after')
            if after is None:
                templates.append(template)
            else:
                anchor = next((i for i, t in enumerate(templates) if t.name() == after), None)
                if anchor is None:
                    raise ValueError('Field %s not found in multiparm %s' % (after, block_name))
                templates.insert(anchor + 1, template)
        block_templates[block_name] = (block, templates)
    prepared = [(control, control_template(hou, control, group.find(control['name']))) for control in plain]
    for block_name, (block, templates) in block_templates.items():
        block.setParmTemplates(templates)
        group.replace(block_name, block)
    for control, template in prepared:
        existing = group.find(control['name'])
        if existing and path is None:
            group.replace(control['name'], template)
        else:
            if existing:
                require_spare(node, control['name'])
                group.remove(control['name'])
            append_at(hou, group, template, path or (), create=True, style=folder_style)
    node.setParmTemplateGroup(group)
    # F95: Houdini can accept a group and drop part of it; report that instead of a silent success.
    written = node.parmTemplateGroup()
    missing = [name for name in names if written.find(name) is None]
    if missing:
        raise RuntimeError('add_controls: Houdini did not keep %s on %s; nothing was added.'
                           % (', '.join(missing), node.path()))


def require_own_block(node, block_name):
    """F95: an HDA instance only keeps template changes to its spare parms; a multiparm the definition owns
    ignores new fields set on the instance."""
    definition = node.type().definition() if hasattr(node.type(), 'definition') else None
    if definition is None:
        return
    parm = node.parm(block_name)
    if parm is not None and not parm.isSpare():
        raise ValueError('Multiparm %s belongs to the %s definition; an instance cannot add fields to it. '
                         'Localize the asset (localize_hda), add the field there and save_local_hda, '
                         'or add a plain spare control.' % (block_name, node.type().name()))


def require_spare(node, name):
    if name not in {parm.tuple().name() for parm in node.spareParms()}:
        raise ValueError('Only authored spare controls can be moved: ' + name)
    parm = node.parm(name)
    if parm is not None and parm.parentMultiParm() is not None:
        raise ValueError('Move the complete control, not a multiparm instance: ' + name)


def move_controls(hou, node, names, folder, create_folder=False, folder_style='tabs'):
    path = folder_path(folder)
    if path is None or not names or len(names) != len(set(names)):
        raise ValueError('Supply unique control names and an explicit destination folder (or [])')
    group = node.parmTemplateGroup()
    folder_type(hou, folder_style)
    folder_indices(hou, group, path, create_folder, folder_style)
    templates = []
    for name in names:
        require_spare(node, name)
        template = group.find(name)
        if template is None or template.type() == hou.parmTemplateType.Folder:
            raise ValueError('Control template not found: ' + name)
        templates.append(template)
    for name in names:
        group.remove(name)
    for template in templates:
        append_at(hou, group, template, path, create_folder, folder_style)
    node.setParmTemplateGroup(group)


def rename_folder(hou, node, folder, label):
    path = folder_path(folder)
    if not path or not isinstance(label, str) or not label:
        raise ValueError('Supply an existing folder path and a nonempty new label')
    group = node.parmTemplateGroup()
    indices = folder_indices(hou, group, path)
    # Reject sibling collisions, which would make subsequent path edits ambiguous.
    parent = group.entries() if len(indices) == 1 else group.entryAtIndices(indices[:-1]).parmTemplates()
    if any(index != indices[-1] and template.type() == hou.parmTemplateType.Folder
           and template.label() == label for index, template in enumerate(parent)):
        raise ValueError('Sibling folder already has this label: ' + label)
    template = group.entryAtIndices(indices)
    template.setLabel(label)
    group.replace(indices, template)
    node.setParmTemplateGroup(group)
